"""
Live Mode worker for event-driven alerts.

Processes events and sends intelligent reminders during the day.
"""

import asyncio
import hashlib
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_
import logging
import pytz

from app.core.redis import redis_service
from app.core.config import settings
from app.models.user import User
from app.models.integration import Integration, IntegrationType
from app.models.events import EventLog, EventType
from app.services.integrations.oauth import oauth_service
from app.services.integrations.google import GoogleCalendarIntegration
from app.services.integrations.jira import JiraIntegration
from app.services.ai.agent import ai_agent
from app.services.ai.schemas import LiveAlertInput, LiveAlertOutput
from app.services.messaging.base import MessagingService

logger = logging.getLogger(__name__)


class LiveModeWorker:
    """
    Worker for processing Live Mode events.

    Live Mode sends intelligent reminders during the day for:
    - Upcoming meetings
    - Deadlines approaching
    - High-priority emails/messages
    - Jira status changes
    - Calendar conflicts

    Features:
    - Event-driven (webhooks + polling)
    - Uses Redis queue for processing
    - Applies user rules
    - Respects quiet hours
    - Deduplication to avoid spam
    - Cooldown windows between alerts
    """

    # Event types that trigger alerts
    EVENT_TYPES = [
        "meeting_soon",       # Meeting starting in X minutes
        "deadline_approaching",  # Task/event deadline
        "high_priority_item", # New high-priority item
        "calendar_conflict",  # Overlapping events
        "jira_status_change", # Assigned issue changed status
        "urgent_email",       # Urgent/important email received
    ]

    def __init__(self, db: AsyncSession):
        self.db = db
        self.messaging = MessagingService()

    async def process_user_events(self, user: User):
        """Process all pending events for a user."""
        if not user.is_pro() or not user.live_mode_enabled:
            return

        # Check quiet hours
        if self._is_quiet_hours(user):
            return

        # Process events from queue
        while True:
            event = await redis_service.dequeue_live_event(user.id)
            if not event:
                break

            await self._process_event(user, event)

    async def _process_event(self, user: User, event: Dict[str, Any]):
        """Process a single event."""
        event_type = event.get("type")
        item = event.get("item", {})
        event_hash = self._compute_event_hash(event)

        # Check for duplicate
        if await redis_service.is_duplicate(user.id, event_hash):
            logger.debug(f"Skipping duplicate event for user {user.id}")
            return

        # Check cooldown
        if await redis_service.check_cooldown(user.id, event_type):
            logger.debug(f"Cooldown active for {event_type}, user {user.id}")
            return

        # Check rate limit
        if not await redis_service.check_rate_limit(user.id, "live_alert", max_requests=10, window_seconds=3600):
            logger.warning(f"Rate limit reached for user {user.id}")
            return

        # Generate alert via AI
        alert_input = LiveAlertInput(
            event_type=event_type,
            item=item,
            user_context={
                "current_time": datetime.now(timezone.utc).isoformat(),
                "recent_alerts": await redis_service.get_pending_live_events(user.id),
                "rules": [],  # Could load user rules here
            },
        )

        alert = await ai_agent.generate_live_alert(alert_input)

        if alert.should_alert:
            # Send alert
            success = await self.messaging.send_live_alert(user, alert)

            if success:
                # Set cooldown
                await redis_service.set_cooldown(user.id, event_type)

                # Log event
                log = EventLog(
                    user_id=user.id,
                    event_type=EventType.LIVE_ALERT_SENT,
                    source="live_mode",
                    data={
                        "event_type": event_type,
                        "urgency": alert.urgency,
                    },
                )
                self.db.add(log)
                await self.db.commit()
        else:
            # Log suppressed alert
            log = EventLog(
                user_id=user.id,
                event_type=EventType.LIVE_ALERT_SUPPRESSED,
                source="live_mode",
                data={"event_type": event_type, "reason": "ai_filtered"},
            )
            self.db.add(log)
            await self.db.commit()

    def _compute_event_hash(self, event: Dict[str, Any]) -> str:
        """Compute a hash for deduplication."""
        # Hash based on event type and key identifiers
        event_type = event.get("type", "")
        item_id = event.get("item", {}).get("source_id", "")
        key = f"{event_type}:{item_id}"
        return hashlib.sha256(key.encode()).hexdigest()[:16]

    def _is_quiet_hours(self, user: User) -> bool:
        """Check if current time is within quiet hours."""
        try:
            user_tz = pytz.timezone(user.timezone)
            now = datetime.now(user_tz)
            current_hour = now.hour

            # Handle overnight quiet hours (e.g., 22:00 to 07:00)
            if user.quiet_hours_start > user.quiet_hours_end:
                # Quiet hours span midnight
                return current_hour >= user.quiet_hours_start or current_hour < user.quiet_hours_end
            else:
                return user.quiet_hours_start <= current_hour < user.quiet_hours_end
        except Exception:
            return False

    async def check_upcoming_meetings(self, user: User):
        """Check for upcoming meetings and enqueue alerts."""
        # Get Google Calendar token
        access_token = await oauth_service.get_valid_token(self.db, user.id, "google")
        if not access_token:
            return

        # Fetch upcoming events (next 30 minutes)
        now = datetime.now(timezone.utc)
        soon = now + timedelta(minutes=30)

        calendar = GoogleCalendarIntegration(access_token)
        items = await calendar.get_normalized_items(now, soon)

        for item in items:
            # Check if meeting starts in 10-15 minutes
            meeting_time = item.get("due_date")
            if meeting_time:
                minutes_until = (meeting_time - now).total_seconds() / 60
                if 10 <= minutes_until <= 15:
                    await redis_service.enqueue_live_event(user.id, {
                        "type": "meeting_soon",
                        "item": item,
                        "minutes_until": int(minutes_until),
                    })

    async def check_deadlines(self, user: User):
        """Check for approaching deadlines."""
        # Get Jira token
        access_token = await oauth_service.get_valid_token(self.db, user.id, "jira")
        if not access_token:
            return

        # Get integration config for cloud_id
        result = await self.db.execute(
            select(Integration).where(
                Integration.user_id == user.id,
                Integration.type == IntegrationType.JIRA
            )
        )
        integration = result.scalar_one_or_none()
        if not integration:
            return

        jira = JiraIntegration(access_token, cloud_id=integration.config.get("cloud_id"))
        items = await jira.get_normalized_items()

        now = datetime.now(timezone.utc)

        for item in items:
            due_date = item.get("due_date")
            if due_date:
                hours_until = (due_date - now).total_seconds() / 3600
                if 0 < hours_until <= 24:
                    await redis_service.enqueue_live_event(user.id, {
                        "type": "deadline_approaching",
                        "item": item,
                        "hours_until": int(hours_until),
                    })

    async def run_polling_loop(self, interval_seconds: int = 300):
        """
        Main polling loop for Live Mode.

        Runs every 5 minutes to check for events that need alerts.
        """
        logger.info("Starting Live Mode polling loop")

        while True:
            try:
                # Get users with live mode enabled
                result = await self.db.execute(
                    select(User).where(
                        and_(
                            User.is_active == True,
                            User.live_mode_enabled == True,
                        )
                    )
                )
                users = result.scalars().all()

                for user in users:
                    if not user.is_pro():
                        continue

                    if self._is_quiet_hours(user):
                        continue

                    # Check various event sources
                    await self.check_upcoming_meetings(user)
                    await self.check_deadlines(user)

                    # Process any queued events
                    await self.process_user_events(user)

            except Exception as e:
                logger.error(f"Live mode polling error: {e}")

            await asyncio.sleep(interval_seconds)

    async def handle_webhook_event(self, provider: str, data: Dict[str, Any]):
        """
        Handle incoming webhook event.

        Called by webhook endpoints for real-time event processing.
        """
        # Parse webhook based on provider
        if provider == "google":
            await self._handle_google_webhook(data)
        elif provider == "slack":
            await self._handle_slack_webhook(data)
        elif provider == "jira":
            await self._handle_jira_webhook(data)

    async def _handle_google_webhook(self, data: Dict[str, Any]):
        """Process Google Calendar webhook."""
        # Google sends push notifications for calendar changes
        # Would need to identify user and event, then enqueue
        pass

    async def _handle_slack_webhook(self, data: Dict[str, Any]):
        """Process Slack webhook."""
        # Slack events API for mentions, DMs, etc.
        pass

    async def _handle_jira_webhook(self, data: Dict[str, Any]):
        """Process Jira webhook."""
        # Jira webhooks for issue updates
        pass


# Redis key patterns used by Live Mode:
# - queue:live:{user_id}           - Event queue
# - dedup:{user_id}:{event_hash}   - Deduplication (1h TTL)
# - cooldown:{user_id}:{event_type} - Cooldown timers (30m default)
# - rate:{user_id}:live_alert      - Rate limiting (10/hour)
