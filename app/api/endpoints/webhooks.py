"""
Webhook endpoints for external services.

Security Model:
- WhatsApp chat is Pro-only (same as Telegram)
- Free users can ONLY receive daily briefings
- Pro gate is enforced BEFORE agent invocation
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
import logging

from app.core.database import get_db
from app.core.config import settings
from app.core.redis import redis_service
from app.models.user import User, UserTier
from app.models.events import EventLog, EventType
from app.services.messaging.whatsapp import whatsapp_client
from app.services.ai.agent import ai_agent
from app.workers.live_mode import LiveModeWorker

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
logger = logging.getLogger(__name__)


@router.get("/whatsapp")
async def whatsapp_verify(
    hub_mode: str = Query(None, alias="hub.mode"),
    hub_token: str = Query(None, alias="hub.verify_token"),
    hub_challenge: str = Query(None, alias="hub.challenge"),
):
    """Verify WhatsApp webhook subscription."""
    result = await whatsapp_client.verify_webhook(hub_mode, hub_token, hub_challenge)
    if result:
        return int(result)
    raise HTTPException(status_code=403, detail="Verification failed")


@router.post("/whatsapp")
async def whatsapp_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    """
    Handle incoming WhatsApp messages.

    CRITICAL: Pro-only feature enforcement.
    Free users can ONLY receive the daily briefing - no chat.
    """
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    parsed = whatsapp_client.parse_webhook_message(data)
    if not parsed:
        return {"status": "ok"}

    sender = parsed.get("sender")
    text = parsed.get("text")

    if not sender or not text:
        return {"status": "ok"}

    # Find user by phone
    result = await db.execute(
        select(User).where(User.whatsapp_phone == sender)
    )
    user = result.scalar_one_or_none()

    if not user:
        # Unknown user - send onboarding prompt
        await whatsapp_client.send_message(
            sender,
            "Welcome! Please set up your account via Telegram first at @MorningTeaBot"
        )
        return {"status": "ok"}

    # ==========================================================================
    # PRO GATE - ENFORCED BEFORE AGENT INVOCATION
    # ==========================================================================
    # WhatsApp itself is Pro-only, but double-check for chat
    if not user.is_pro():
        upgrade_message = (
            "✨ *Chat is a Pro feature*\n\n"
            "As a Free user, you receive:\n"
            "• Daily morning briefing\n\n"
            "Upgrade to Pro ($6.99/mo) to unlock:\n"
            "• 💬 Chat with your AI assistant\n"
            "• 🎯 Custom rules and filters\n"
            "• 🔔 Live mode alerts\n"
            "• 📱 WhatsApp delivery"
        )
        await whatsapp_client.send_message(sender, upgrade_message)

        # Log blocked attempt
        event = EventLog(
            user_id=user.id,
            event_type=EventType.FEATURE_BLOCKED,
            source="whatsapp",
            data={"feature": "chat", "user_tier": "free"},
        )
        db.add(event)
        await db.commit()
        return {"status": "ok"}
    # ==========================================================================

    # Create execution context for tool calls
    from app.services.ai.tools import ExecutionContext

    execution_context = ExecutionContext(
        user_id=user.id,
        user_tier=user.tier,
        timezone=user.timezone,
        db=db,
    )

    # Get conversation history from Redis
    session_key = f"wa_session:{sender}"
    session = await redis_service.get_json(session_key) or {}
    history = session.get("history", [])

    try:
        # Process with AI agent using tools
        response_text = await ai_agent.chat_with_tools(
            user_message=text,
            conversation_history=history,
            execution_context=execution_context,
        )

        # Update history
        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": response_text})
        history = history[-20:]  # Keep last 20 messages

        await redis_service.set_json(session_key, {"history": history}, ttl_seconds=3600)

        # Send response
        await whatsapp_client.send_message(sender, response_text)

        # Log successful chat
        event = EventLog(
            user_id=user.id,
            event_type=EventType.CHAT_MESSAGE,
            source="whatsapp",
            data={"message_length": len(text)},
        )
        db.add(event)
        await db.commit()

    except Exception as e:
        logger.error(f"WhatsApp chat error for user {user.id}: {e}")
        await whatsapp_client.send_message(
            sender,
            "Sorry, I encountered an error processing your request. Please try again."
        )

    return {"status": "ok"}


@router.post("/google/calendar")
async def google_calendar_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    """Handle Google Calendar push notifications."""
    # Google sends push notifications when calendar changes
    # Headers contain resource state info

    channel_id = request.headers.get("X-Goog-Channel-ID")
    resource_state = request.headers.get("X-Goog-Resource-State")
    resource_id = request.headers.get("X-Goog-Resource-ID")

    if resource_state == "sync":
        # Initial sync confirmation
        return {"status": "ok"}

    if resource_state == "exists":
        # Calendar was updated
        logger.info(f"Calendar update: channel={channel_id}, resource={resource_id}")

        # Would need to look up user by channel_id and trigger live mode check
        # LiveModeWorker would handle this

    return {"status": "ok"}


@router.post("/slack/events")
async def slack_events_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    """Handle Slack Events API."""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    # URL verification challenge
    if data.get("type") == "url_verification":
        return {"challenge": data.get("challenge")}

    # Event callback
    if data.get("type") == "event_callback":
        event = data.get("event", {})
        event_type = event.get("type")

        if event_type == "message":
            # New message - check if user is mentioned
            text = event.get("text", "")
            user_id = event.get("user")
            channel = event.get("channel")

            # Would need to find our user and potentially trigger alert
            logger.info(f"Slack message in {channel} from {user_id}")

        elif event_type == "app_mention":
            # Bot was mentioned
            logger.info("Slack app mention received")

    return {"status": "ok"}


@router.post("/jira")
async def jira_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    """Handle Jira webhooks."""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    webhook_event = data.get("webhookEvent")
    issue = data.get("issue", {})
    user = data.get("user", {})

    logger.info(f"Jira webhook: {webhook_event}")

    if webhook_event in ["jira:issue_updated", "jira:issue_created"]:
        # Check if this is assigned to one of our users
        assignee = issue.get("fields", {}).get("assignee", {})
        assignee_email = assignee.get("emailAddress") if assignee else None

        if assignee_email:
            # Would look up user and potentially trigger live mode alert
            pass

    return {"status": "ok"}
