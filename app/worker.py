"""
Background worker for scheduled tasks.

Run modes:
    # Combined (both scheduler and live mode)
    python -m app.worker

    # Scheduler only
    python -c "import asyncio; from app.worker import run_scheduler; asyncio.run(run_scheduler())"

    # Live mode only
    python -c "import asyncio; from app.worker import run_live_mode; asyncio.run(run_live_mode())"
"""

import asyncio
import logging
import signal
import sys

from app.core.config import settings
from app.core.database import AsyncSessionLocal, init_db
from app.core.redis import redis_service
from app.services.scheduler.scheduler import SchedulerService
from app.workers.live_mode import LiveModeWorker

logging.basicConfig(
    level=logging.DEBUG if settings.DEBUG else logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

# Graceful shutdown flag
shutdown_event = asyncio.Event()


def handle_shutdown(sig, frame):
    """Handle shutdown signals."""
    logger.info(f"Received signal {sig}, initiating graceful shutdown...")
    shutdown_event.set()


async def init_services():
    """Initialize database and Redis connections."""
    await init_db()
    logger.info("Database initialized")
    await redis_service.connect()
    logger.info("Redis connected")


async def cleanup_services():
    """Cleanup connections on shutdown."""
    await redis_service.disconnect()
    logger.info("Services disconnected")


async def run_scheduler():
    """
    Run the briefing scheduler worker.

    Checks for due briefings every 60 seconds and processes them.
    """
    logger.info("Starting scheduler worker...")

    await init_services()

    try:
        while not shutdown_event.is_set():
            try:
                async with AsyncSessionLocal() as db:
                    scheduler = SchedulerService(db)

                    # Get and process due briefings
                    users = await scheduler.get_due_briefings()
                    if users:
                        logger.info(f"Processing {len(users)} due briefings")
                        for user in users:
                            if shutdown_event.is_set():
                                break
                            await scheduler.process_briefing(user)

            except Exception as e:
                logger.error(f"Scheduler error: {e}")

            # Wait for next interval or shutdown
            try:
                await asyncio.wait_for(shutdown_event.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass  # Normal timeout, continue loop

    finally:
        await cleanup_services()
        logger.info("Scheduler worker stopped")


async def run_live_mode():
    """
    Run the live mode worker.

    Polls for events every 5 minutes and processes live mode alerts.
    """
    logger.info("Starting live mode worker...")

    await init_services()

    try:
        while not shutdown_event.is_set():
            try:
                async with AsyncSessionLocal() as db:
                    worker = LiveModeWorker(db)

                    # Run one iteration of the polling loop
                    from sqlalchemy import select, and_
                    from app.models.user import User

                    result = await db.execute(
                        select(User).where(
                            and_(
                                User.is_active == True,
                                User.live_mode_enabled == True,
                            )
                        )
                    )
                    users = result.scalars().all()

                    for user in users:
                        if shutdown_event.is_set():
                            break
                        if not user.is_pro():
                            continue
                        if worker._is_quiet_hours(user):
                            continue

                        await worker.check_upcoming_meetings(user)
                        await worker.check_deadlines(user)
                        await worker.process_user_events(user)

            except Exception as e:
                logger.error(f"Live mode error: {e}")

            # Wait for next interval or shutdown (5 minutes)
            try:
                await asyncio.wait_for(shutdown_event.wait(), timeout=300)
            except asyncio.TimeoutError:
                pass

    finally:
        await cleanup_services()
        logger.info("Live mode worker stopped")


async def main():
    """
    Main worker entry point - runs both scheduler and live mode.
    """
    logger.info("Starting Morning Tea combined worker...")

    # Set up signal handlers
    signal.signal(signal.SIGINT, handle_shutdown)
    signal.signal(signal.SIGTERM, handle_shutdown)

    await init_services()

    try:
        # Run both loops concurrently
        await asyncio.gather(
            run_scheduler_loop(),
            run_live_mode_loop(),
        )
    except asyncio.CancelledError:
        logger.info("Worker cancelled")
    finally:
        await cleanup_services()
        logger.info("Combined worker stopped")


async def run_scheduler_loop():
    """Internal scheduler loop for combined mode."""
    while not shutdown_event.is_set():
        try:
            async with AsyncSessionLocal() as db:
                scheduler = SchedulerService(db)
                users = await scheduler.get_due_briefings()
                if users:
                    logger.info(f"Processing {len(users)} due briefings")
                    for user in users:
                        if shutdown_event.is_set():
                            break
                        await scheduler.process_briefing(user)
        except Exception as e:
            logger.error(f"Scheduler loop error: {e}")

        try:
            await asyncio.wait_for(shutdown_event.wait(), timeout=60)
        except asyncio.TimeoutError:
            pass


async def run_live_mode_loop():
    """Internal live mode loop for combined mode."""
    while not shutdown_event.is_set():
        try:
            async with AsyncSessionLocal() as db:
                worker = LiveModeWorker(db)
                from sqlalchemy import select, and_
                from app.models.user import User

                result = await db.execute(
                    select(User).where(
                        and_(
                            User.is_active == True,
                            User.live_mode_enabled == True,
                        )
                    )
                )
                users = result.scalars().all()

                for user in users:
                    if shutdown_event.is_set():
                        break
                    if not user.is_pro():
                        continue
                    if worker._is_quiet_hours(user):
                        continue

                    await worker.check_upcoming_meetings(user)
                    await worker.check_deadlines(user)
                    await worker.process_user_events(user)

        except Exception as e:
            logger.error(f"Live mode loop error: {e}")

        try:
            await asyncio.wait_for(shutdown_event.wait(), timeout=300)
        except asyncio.TimeoutError:
            pass


if __name__ == "__main__":
    asyncio.run(main())
