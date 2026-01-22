from abc import ABC, abstractmethod
from typing import List, Optional
from datetime import datetime, timedelta
from app.models.snapshot import NormalizedItem, ItemSource, ItemPriority


class BaseIntegration(ABC):
    """Base class for all external service integrations."""

    source_type: ItemSource

    def __init__(self, access_token: str, refresh_token: Optional[str] = None):
        self.access_token = access_token
        self.refresh_token = refresh_token

    @abstractmethod
    async def fetch_items(
        self,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None
    ) -> List[dict]:
        """
        Fetch items from the external service.

        Args:
            since: Start of time range (default: 24h ago)
            until: End of time range (default: now)

        Returns:
            List of raw items from the service
        """
        pass

    @abstractmethod
    def normalize_item(self, raw_item: dict) -> dict:
        """
        Convert a raw item to the normalized schema.

        Returns:
            Dict matching NormalizedItem fields
        """
        pass

    async def get_normalized_items(
        self,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None
    ) -> List[dict]:
        """Fetch and normalize all items."""
        raw_items = await self.fetch_items(since, until)
        return [self.normalize_item(item) for item in raw_items]

    @abstractmethod
    async def test_connection(self) -> bool:
        """Test if the integration connection is valid."""
        pass

    def compute_base_score(self, item: dict) -> float:
        """
        Compute base importance score for an item.
        Can be overridden by subclasses for source-specific scoring.

        Score range: 0-100
        """
        score = 50.0  # Base score

        # Priority-based scoring
        priority = item.get("priority", ItemPriority.MEDIUM)
        priority_scores = {
            ItemPriority.CRITICAL: 40,
            ItemPriority.HIGH: 25,
            ItemPriority.MEDIUM: 10,
            ItemPriority.LOW: 0,
            ItemPriority.INFORMATIONAL: -10,
        }
        score += priority_scores.get(priority, 0)

        # Recency scoring (more recent = higher score)
        timestamp = item.get("timestamp")
        if timestamp:
            age_hours = (datetime.utcnow() - timestamp).total_seconds() / 3600
            if age_hours < 1:
                score += 15
            elif age_hours < 4:
                score += 10
            elif age_hours < 12:
                score += 5

        # Due date scoring
        due_date = item.get("due_date")
        if due_date:
            hours_until_due = (due_date - datetime.utcnow()).total_seconds() / 3600
            if hours_until_due < 0:
                score += 30  # Overdue
            elif hours_until_due < 2:
                score += 25
            elif hours_until_due < 8:
                score += 15
            elif hours_until_due < 24:
                score += 10

        return min(max(score, 0), 100)  # Clamp to 0-100
