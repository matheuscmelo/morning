"""
Telegram webhook and bot command handlers.
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import Dict, Any
from datetime import datetime, timezone
import logging

from app.core.database import get_db
from app.core.redis import redis_service
from app.core.config import settings
from app.models.user import User, UserTier, DeliveryChannel
from app.models.integration import Integration
from app.models.events import EventLog, EventType
from app.models.snapshot import DailySnapshot
from app.services.messaging.telegram import telegram_bot, TelegramBot
from app.services.scheduler.briefing import BriefingService
from app.services.ai.agent import ai_agent
from app.services.ai.schemas import ChatInput
from app.workers.rule_manager import RuleManager

router = APIRouter(prefix="/telegram", tags=["telegram"])
logger = logging.getLogger(__name__)


@router.post("/webhook")
async def telegram_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    """
    Handle incoming Telegram webhook updates.

    Processes commands and chat messages.
    """
    try:
        update = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    message = update.get("message", {})
    callback_query = update.get("callback_query")

    # Handle callback queries (inline keyboard)
    if callback_query:
        await _handle_callback_query(callback_query, db)
        return {"ok": True}

    # Handle messages
    if message:
        chat_id = str(message.get("chat", {}).get("id", ""))
        text = message.get("text", "")
        username = message.get("from", {}).get("username")

        if text.startswith("/"):
            await _handle_command(chat_id, username, text, db)
        else:
            await _handle_chat_message(chat_id, username, text, db)

    return {"ok": True}


async def _handle_command(chat_id: str, username: str, text: str, db: AsyncSession):
    """Route and handle bot commands."""
    parts = text.split(maxsplit=1)
    command = parts[0].lower().split("@")[0]  # Remove @botname
    args = parts[1] if len(parts) > 1 else ""

    handlers = {
        "/start": _cmd_start,
        "/briefing": _cmd_briefing,
        "/settings": _cmd_settings,
        "/connect": _cmd_connect,
        "/rules": _cmd_rules,
        "/live": _cmd_live,
        "/help": _cmd_help,
        "/status": _cmd_status,
    }

    handler = handlers.get(command)
    if handler:
        await handler(chat_id, username, args, db)
    else:
        await telegram_bot.send_message(chat_id, "Unknown command. Try /help for available commands.")


async def _cmd_start(chat_id: str, username: str, args: str, db: AsyncSession):
    """Handle /start - Begin onboarding."""
    # Check if user exists
    result = await db.execute(
        select(User).where(User.telegram_chat_id == chat_id)
    )
    user = result.scalar_one_or_none()

    if user:
        await telegram_bot.send_message(
            chat_id,
            f"Welcome back! 👋\n\n"
            f"Use /briefing to get your daily update\n"
            f"Use /help to see all commands"
        )
        return

    # Create new user
    user = User(
        telegram_chat_id=chat_id,
        telegram_username=username,
        tier=UserTier.FREE,
        delivery_channel=DeliveryChannel.TELEGRAM,
    )
    db.add(user)

    # Log event
    event = EventLog(
        user_id=None,  # Will update after commit
        event_type=EventType.ONBOARDING_STARTED,
        source="telegram",
        data={"chat_id": chat_id, "username": username},
    )
    db.add(event)

    await db.commit()
    await db.refresh(user)

    # Update event with user_id
    event.user_id = user.id
    await db.commit()

    welcome_message = """
*Welcome to Morning Tea!* ☕

I'm your AI-powered productivity assistant. I'll help you start each day with a clear briefing of what matters.

*Let's get you set up:*

1️⃣ Connect your work tools:
   /connect google - Calendar & Email
   /connect slack - Slack messages
   /connect jira - Jira issues

2️⃣ Set your briefing time:
   /settings time 7:00

3️⃣ That's it! I'll send your first briefing tomorrow.

Need help? Try /help
"""
    await telegram_bot.send_message(chat_id, welcome_message)


async def _cmd_briefing(chat_id: str, username: str, args: str, db: AsyncSession):
    """Handle /briefing - Get today's briefing."""
    user = await _get_user_by_chat(chat_id, db)
    if not user:
        await telegram_bot.send_message(chat_id, "Please use /start first to set up your account.")
        return

    await telegram_bot.send_typing_action(chat_id)

    briefing_svc = BriefingService(db)

    try:
        briefing = await briefing_svc.generate_briefing(user)
        if briefing:
            await telegram_bot.send_briefing(chat_id, briefing)
        else:
            await telegram_bot.send_message(
                chat_id,
                "No data to show. Make sure you've connected at least one integration with /connect"
            )
    except Exception as e:
        logger.error(f"Briefing error: {e}")
        await telegram_bot.send_message(chat_id, "Sorry, I couldn't generate your briefing. Please try again later.")


async def _cmd_settings(chat_id: str, username: str, args: str, db: AsyncSession):
    """Handle /settings - View or change settings."""
    user = await _get_user_by_chat(chat_id, db)
    if not user:
        await telegram_bot.send_message(chat_id, "Please use /start first.")
        return

    if not args:
        # Show current settings
        integrations = await db.execute(
            select(Integration).where(Integration.user_id == user.id)
        )
        int_list = integrations.scalars().all()

        settings_text = f"""
*Your Settings* ⚙️

*Account*
• Tier: {user.tier.value.title()} {'✨' if user.is_pro() else ''}
• Delivery: {user.delivery_channel.value.title()}

*Briefing Schedule*
• Time: {user.briefing_hour:02d}:{user.briefing_minute:02d} ({user.timezone})
• Enabled: {'✅' if user.briefing_enabled else '❌'}

*Integrations* ({len(int_list)})
"""
        for i in int_list:
            status = "✅" if i.status.value == "active" else "❌"
            settings_text += f"  {status} {i.external_name or i.type.value}\n"

        settings_text += """
*Commands:*
• `/settings time HH:MM` - Set briefing time
• `/settings timezone ZONE` - Set timezone
• `/settings toggle` - Enable/disable briefing
"""
        await telegram_bot.send_message(chat_id, settings_text)
        return

    # Parse settings command
    parts = args.split(maxsplit=1)
    setting = parts[0].lower()
    value = parts[1] if len(parts) > 1 else ""

    if setting == "time" and value:
        try:
            hour, minute = map(int, value.replace(":", " ").split())
            user.briefing_hour = hour
            user.briefing_minute = minute
            await db.commit()
            await telegram_bot.send_message(chat_id, f"✅ Briefing time set to {hour:02d}:{minute:02d}")
        except ValueError:
            await telegram_bot.send_message(chat_id, "Invalid time format. Use HH:MM (e.g., 7:00)")

    elif setting == "timezone" and value:
        import pytz
        try:
            pytz.timezone(value)
            user.timezone = value
            await db.commit()
            await telegram_bot.send_message(chat_id, f"✅ Timezone set to {value}")
        except Exception:
            await telegram_bot.send_message(chat_id, "Invalid timezone. Example: America/New_York")

    elif setting == "toggle":
        user.briefing_enabled = not user.briefing_enabled
        await db.commit()
        status = "enabled" if user.briefing_enabled else "disabled"
        await telegram_bot.send_message(chat_id, f"✅ Daily briefing {status}")


async def _cmd_connect(chat_id: str, username: str, args: str, db: AsyncSession):
    """Handle /connect - Connect an integration."""
    user = await _get_user_by_chat(chat_id, db)
    if not user:
        await telegram_bot.send_message(chat_id, "Please use /start first.")
        return

    if not args:
        connect_text = """
*Connect Your Work Tools* 🔗

Choose a service to connect:

• `/connect google` - Google (Calendar, Gmail, Drive)
• `/connect slack` - Slack workspace
• `/connect jira` - Jira Cloud

_You can connect multiple services to get a comprehensive briefing._
"""
        await telegram_bot.send_message(chat_id, connect_text)
        return

    service = args.lower().strip()
    base_url = "http://localhost:8000/api/v1/oauth"  # Update in production

    if service == "google":
        url = f"{base_url}/google/authorize?user_id={user.id}"
        await telegram_bot.send_message(
            chat_id,
            f"🔗 Click here to connect Google:\n{url}\n\n_This will link your Calendar, Gmail, and Drive with a single login._"
        )
    elif service == "slack":
        url = f"{base_url}/slack/authorize?user_id={user.id}"
        await telegram_bot.send_message(
            chat_id,
            f"🔗 Click here to connect Slack:\n{url}"
        )
    elif service == "jira":
        url = f"{base_url}/jira/authorize?user_id={user.id}"
        await telegram_bot.send_message(
            chat_id,
            f"🔗 Click here to connect Jira:\n{url}"
        )
    else:
        await telegram_bot.send_message(chat_id, "Unknown service. Try: google, slack, or jira")


async def _cmd_rules(chat_id: str, username: str, args: str, db: AsyncSession):
    """Handle /rules - View or manage rules (Pro)."""
    user = await _get_user_by_chat(chat_id, db)
    if not user:
        await telegram_bot.send_message(chat_id, "Please use /start first.")
        return

    if not user.is_pro():
        await telegram_bot.send_message(
            chat_id,
            "✨ *Rule customization is a Pro feature*\n\n"
            "Upgrade to Pro to teach me your preferences!\n\n"
            "Example rules you can create:\n"
            "• _\"Emails from my manager are always important\"_\n"
            "• _\"Ignore Slack unless I'm mentioned\"_"
        )
        return

    rule_manager = RuleManager(db)
    rules = await rule_manager.get_user_rules(user)

    rules_text = rule_manager.format_rules_for_display(rules)
    rules_text += "\n*To add a rule, just tell me your preference!*\n"
    rules_text += "_Example: \"Always show emails from HR\"_"

    await telegram_bot.send_message(chat_id, rules_text)


async def _cmd_live(chat_id: str, username: str, args: str, db: AsyncSession):
    """Handle /live - Toggle live mode (Pro)."""
    user = await _get_user_by_chat(chat_id, db)
    if not user:
        await telegram_bot.send_message(chat_id, "Please use /start first.")
        return

    if not user.is_pro():
        await telegram_bot.send_message(
            chat_id,
            "✨ *Live Mode is a Pro feature*\n\n"
            "Get intelligent reminders throughout the day:\n"
            "• Upcoming meeting alerts\n"
            "• Deadline reminders\n"
            "• High-priority notifications"
        )
        return

    user.live_mode_enabled = not user.live_mode_enabled
    await db.commit()

    if user.live_mode_enabled:
        await telegram_bot.send_message(
            chat_id,
            "🔔 *Live Mode enabled!*\n\n"
            "I'll send you smart alerts during the day.\n"
            f"Quiet hours: {user.quiet_hours_start}:00 - {user.quiet_hours_end}:00\n\n"
            "Use `/settings` to adjust quiet hours."
        )
    else:
        await telegram_bot.send_message(chat_id, "🔕 Live Mode disabled.")


async def _cmd_help(chat_id: str, username: str, args: str, db: AsyncSession):
    """Handle /help - Show help."""
    help_text = """
*Morning Tea Commands* ☕

*Basic*
/start - Set up your account
/briefing - Get your daily briefing
/settings - View/change settings
/connect - Connect work tools
/status - Check connection status
/help - Show this help

*Pro Features* ✨
/rules - Manage custom rules
/live - Toggle live mode alerts

*Chat*
You can also just chat with me!
• _"Summarize my emails"_
• _"What should I do first?"_
• _"Details on my 2pm meeting"_

*Need support?*
Contact @morningteasupport
"""
    await telegram_bot.send_message(chat_id, help_text)


async def _cmd_status(chat_id: str, username: str, args: str, db: AsyncSession):
    """Handle /status - Check integration status."""
    user = await _get_user_by_chat(chat_id, db)
    if not user:
        await telegram_bot.send_message(chat_id, "Please use /start first.")
        return

    result = await db.execute(
        select(Integration).where(Integration.user_id == user.id)
    )
    integrations = result.scalars().all()

    if not integrations:
        await telegram_bot.send_message(
            chat_id,
            "No integrations connected.\n\nUse /connect to add your first integration!"
        )
        return

    status_text = "*Integration Status*\n\n"
    for i in integrations:
        emoji = "✅" if i.status.value == "active" else "❌"
        last_sync = i.last_sync_at.strftime("%Y-%m-%d %H:%M") if i.last_sync_at else "Never"
        status_text += f"{emoji} *{i.external_name or i.type.value}*\n"
        status_text += f"   Status: {i.status.value}\n"
        status_text += f"   Last sync: {last_sync}\n"
        if i.last_error:
            status_text += f"   Error: _{i.last_error[:50]}_\n"
        status_text += "\n"

    await telegram_bot.send_message(chat_id, status_text)


async def _handle_chat_message(chat_id: str, username: str, text: str, db: AsyncSession):
    """
    Handle regular chat messages.

    CRITICAL: Pro-only feature enforcement.
    Free users can ONLY receive the daily briefing - no chat.
    """
    user = await _get_user_by_chat(chat_id, db)
    if not user:
        await telegram_bot.send_message(chat_id, "Please use /start first to set up your account.")
        return

    # ==========================================================================
    # PRO GATE - ENFORCED BEFORE AGENT INVOCATION
    # ==========================================================================
    if not user.is_pro():
        upgrade_message = """
✨ *Chat is a Pro feature*

As a Free user, you receive:
• Daily morning briefing

Upgrade to Pro ($6.99/mo) to unlock:
• 💬 Chat with your AI assistant
• 🎯 Custom rules and filters
• 🔔 Live mode alerts
• 📁 Google Drive integration

_Type /briefing to get your daily update!_
"""
        await telegram_bot.send_message(chat_id, upgrade_message)

        # Log blocked attempt
        event = EventLog(
            user_id=user.id,
            event_type=EventType.FEATURE_BLOCKED,
            source="telegram",
            data={"feature": "chat", "user_tier": "free"},
        )
        db.add(event)
        await db.commit()
        return
    # ==========================================================================

    await telegram_bot.send_typing_action(chat_id)

    # Create execution context for tool calls (user identity injected here)
    from app.services.ai.tools import ExecutionContext

    execution_context = ExecutionContext(
        user_id=user.id,
        user_tier=user.tier,
        timezone=user.timezone,
        db=db,
    )

    # Get conversation history from Redis
    session = await redis_service.get_session(chat_id) or {}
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

        await redis_service.set_session(chat_id, {"history": history})

        # Send response
        await telegram_bot.send_message(chat_id, response_text)

        # Log successful chat
        event = EventLog(
            user_id=user.id,
            event_type=EventType.CHAT_MESSAGE,
            source="telegram",
            data={"message_length": len(text)},
        )
        db.add(event)
        await db.commit()

    except Exception as e:
        logger.error(f"Chat error for user {user.id}: {e}")
        await telegram_bot.send_message(
            chat_id,
            "Sorry, I encountered an error processing your request. Please try again."
        )


async def _handle_callback_query(callback_query: Dict[str, Any], db: AsyncSession):
    """Handle inline keyboard callbacks."""
    query_id = callback_query.get("id")
    data = callback_query.get("data", "")
    chat_id = str(callback_query.get("message", {}).get("chat", {}).get("id", ""))

    await telegram_bot.answer_callback_query(query_id)

    # Parse callback data
    parts = data.split(":")
    action = parts[0] if parts else ""

    # Route to handlers
    # Add callback handlers as needed


async def _get_user_by_chat(chat_id: str, db: AsyncSession) -> User | None:
    """Get user by Telegram chat ID."""
    result = await db.execute(
        select(User).where(User.telegram_chat_id == chat_id)
    )
    return result.scalar_one_or_none()
