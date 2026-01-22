"""
Scheduler service for managing briefing jobs.

Uses Redis for job queuing and handles per-user scheduling.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_
import logging
import pytz

from app.core.redis import redis_service
from app.models.user import User
from app.models.events import EventLog, EventType
from app.services.scheduler.briefing import BriefingService
from app.services.messaging import MessagingService

logger = logging.getLogger(__name__)


class SchedulerService:
    """Service for scheduling and executing briefings."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def calculate_next_briefing(self, user: User) -> datetime:
        """Calculate the next briefing time for a user."""
        user_tz = pytz.timezone(user.timezone)
        now = datetime.now(user_tz)

        # Create today's briefing time in user's timezone
        briefing_time = now.replace(
            hour=user.briefing_hour,
            minute=user.briefing_minute,
            second=0,
            microsecond=0
        )

        # If we've passed today's briefing time, schedule for tomorrow
        if now >= briefing_time:
            briefing_time += timedelta(days=1)

        # Convert to UTC for storage
        return briefing_time.astimezone(timezone.utc)

    async def update_user_schedule(self, user: User):
        """Update the next briefing time for a user."""
        if user.briefing_enabled and user.is_active:
            user.next_briefing_at = await self.calculate_next_briefing(user)
        else:
            user.next_briefing_at = None
        await self.db.commit()

    async def get_due_briefings(self, limit: int = 100) -> List[User]:
        """Get users whose briefings are due."""
        now = datetime.now(timezone.utc)

        result = await self.db.execute(
            select(User).where(
                and_(
                    User.is_active == True,
                    User.briefing_enabled == True,
                    User.onboarding_completed == True,
                    User.next_briefing_at <= now
                )
            ).limit(limit)
        )
        return result.scalars().all()

    async def process_briefing(self, user: User):
        """Generate and send a briefing for a user."""
        try:
            # Generate briefing
            briefing_svc = BriefingService(self.db)
            briefing = await briefing_svc.generate_briefing(user)

            if not briefing:
                logger.warning(f"No briefing generated for user {user.id}")
                return

            # Send via appropriate channel
            messaging_svc = MessagingService()
            success = await messaging_svc.send_briefing(user, briefing)

            if success:
                # Update snapshot delivery status
                snapshot = await briefing_svc.get_today_snapshot(user)
                if snapshot:
                    snapshot.delivered_at = datetime.now(timezone.utc)
                    snapshot.delivery_channel = user.delivery_channel.value

                # Log event
                event = EventLog(
                    user_id=user.id,
                    event_type=EventType.BRIEFING_DELIVERED,
                    source="scheduler",
                    data={"channel": user.delivery_channel.value},
                )
                self.db.add(event)

            # Schedule next briefing
            await self.update_user_schedule(user)
            await self.db.commit()

        except Exception as e:
            logger.error(f"Failed to process briefing for user {user.id}: {e}")
            # Still schedule next briefing to avoid getting stuck
            await self.update_user_schedule(user)
            await self.db.commit()

    async def run_scheduler_loop(self, interval_seconds: int = 60):
        """
        Main scheduler loop.

        Runs continuously, checking for due briefings every interval.
        """
        logger.info("Starting scheduler loop")

        while True:
            try:
                # Get due briefings
                users = await self.get_due_briefings()

                if users:
                    logger.info(f"Processing {len(users)} due briefings")

                # Process each user (could parallelize for scale)
                for user in users:
                    await self.process_briefing(user)

            except Exception as e:
                logger.error(f"Scheduler loop error: {e}")

            # Wait before next check
            await asyncio.sleep(interval_seconds)

    async def enqueue_briefing(self, user_id: int):
        """Manually enqueue a briefing job."""
        await redis_service.enqueue_briefing(user_id, {
            "user_id": user_id,
            "requested_at": datetime.now(timezone.utc).isoformat(),
            "type": "manual",
        })

    async def process_queue(self):
        """Process queued briefing jobs from Redis."""
        # This would be called by a worker process
        # For simplicity, the scheduler loop handles both scheduled and manual briefings
        pass
