import redis.asyncio as redis
from typing import Optional
import json
from datetime import timedelta
from app.core.config import settings


class RedisService:
    """
    Redis service for queuing, rate limiting, and deduplication.

    Key patterns:
    - queue:briefing:{user_id}         - Daily briefing job queue
    - queue:live:{user_id}             - Live mode event queue
    - rate:{user_id}:{action}          - Rate limiting counter
    - dedup:{user_id}:{event_hash}     - Deduplication keys
    - cooldown:{user_id}:{event_type}  - Cooldown timers
    - session:{telegram_chat_id}       - Chat session state
    """

    def __init__(self):
        self.client: Optional[redis.Redis] = None

    async def connect(self):
        self.client = redis.from_url(
            settings.REDIS_URL,
            encoding="utf-8",
            decode_responses=True
        )

    async def disconnect(self):
        if self.client:
            await self.client.close()

    # Queue operations
    async def enqueue_briefing(self, user_id: int, data: dict):
        """Add briefing job to queue."""
        key = f"queue:briefing:{user_id}"
        await self.client.lpush(key, json.dumps(data))

    async def dequeue_briefing(self, user_id: int) -> Optional[dict]:
        """Get next briefing job from queue."""
        key = f"queue:briefing:{user_id}"
        result = await self.client.rpop(key)
        return json.loads(result) if result else None

    async def enqueue_live_event(self, user_id: int, event: dict):
        """Add live mode event to queue."""
        key = f"queue:live:{user_id}"
        await self.client.lpush(key, json.dumps(event))
        await self.client.expire(key, 86400)  # 24h TTL

    async def dequeue_live_event(self, user_id: int) -> Optional[dict]:
        """Get next live event from queue."""
        key = f"queue:live:{user_id}"
        result = await self.client.rpop(key)
        return json.loads(result) if result else None

    async def get_pending_live_events(self, user_id: int) -> int:
        """Get count of pending live events."""
        key = f"queue:live:{user_id}"
        return await self.client.llen(key)

    # Rate limiting
    async def check_rate_limit(
        self,
        user_id: int,
        action: str,
        max_requests: int = 10,
        window_seconds: int = 60
    ) -> bool:
        """
        Check if action is within rate limit.
        Returns True if allowed, False if rate limited.
        """
        key = f"rate:{user_id}:{action}"
        current = await self.client.get(key)

        if current is None:
            await self.client.setex(key, window_seconds, 1)
            return True

        if int(current) >= max_requests:
            return False

        await self.client.incr(key)
        return True

    # Deduplication
    async def is_duplicate(self, user_id: int, event_hash: str, ttl_seconds: int = 3600) -> bool:
        """
        Check if event is duplicate.
        Returns True if duplicate (already processed), False if new.
        """
        key = f"dedup:{user_id}:{event_hash}"
        result = await self.client.set(key, "1", ex=ttl_seconds, nx=True)
        return result is None  # Returns None if key already exists

    # Cooldown
    async def check_cooldown(self, user_id: int, event_type: str) -> bool:
        """
        Check if cooldown period has passed.
        Returns True if cooldown active (should skip), False if can send.
        """
        key = f"cooldown:{user_id}:{event_type}"
        return await self.client.exists(key) > 0

    async def set_cooldown(self, user_id: int, event_type: str, seconds: int = None):
        """Set cooldown for event type."""
        if seconds is None:
            seconds = settings.LIVE_MODE_COOLDOWN_SECONDS
        key = f"cooldown:{user_id}:{event_type}"
        await self.client.setex(key, seconds, "1")

    # Session state (for chat context)
    async def get_session(self, chat_id: str) -> Optional[dict]:
        """Get chat session state."""
        key = f"session:{chat_id}"
        result = await self.client.get(key)
        return json.loads(result) if result else None

    async def set_session(self, chat_id: str, data: dict, ttl_seconds: int = 3600):
        """Set chat session state."""
        key = f"session:{chat_id}"
        await self.client.setex(key, ttl_seconds, json.dumps(data))

    async def delete_session(self, chat_id: str):
        """Delete chat session."""
        key = f"session:{chat_id}"
        await self.client.delete(key)

    # General operations
    async def set_json(self, key: str, data: dict, ttl_seconds: int = None):
        """Set JSON data with optional TTL."""
        if ttl_seconds:
            await self.client.setex(key, ttl_seconds, json.dumps(data))
        else:
            await self.client.set(key, json.dumps(data))

    async def get_json(self, key: str) -> Optional[dict]:
        """Get JSON data."""
        result = await self.client.get(key)
        return json.loads(result) if result else None


redis_service = RedisService()
