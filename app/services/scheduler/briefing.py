"""
Briefing generation service.

Fetches data from integrations, applies rules, and generates briefings.
"""

from datetime import datetime, date, timedelta, timezone
from typing import List, Dict, Any, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
import logging

from app.models.user import User
from app.models.integration import Integration, IntegrationType, IntegrationStatus
from app.models.snapshot import DailySnapshot, NormalizedItem, ItemSource, ItemPriority
from app.models.rules import Rule, RuleType
from app.models.preferences import Preference, DEFAULT_PREFERENCES
from app.models.events import EventLog, EventType
from app.services.integrations.oauth import oauth_service
from app.services.integrations.google import GoogleIntegration
from app.services.integrations.slack import SlackIntegration
from app.services.integrations.jira import JiraIntegration
from app.services.ai.agent import ai_agent
from app.services.ai.schemas import BriefingInput, BriefingOutput

logger = logging.getLogger(__name__)


class BriefingService:
    """Service for generating daily briefings."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def generate_briefing(self, user: User) -> Optional[BriefingOutput]:
        """
        Generate a complete daily briefing for a user.

        Steps:
        1. Fetch data from all active integrations
        2. Normalize items to unified schema
        3. Apply user rules for scoring
        4. Send to AI Agent for summarization
        5. Store snapshot and return briefing
        """
        today = date.today()

        # Check if we already have a briefing for today
        existing = await self.db.execute(
            select(DailySnapshot).where(
                DailySnapshot.user_id == user.id,
                DailySnapshot.snapshot_date == today
            )
        )
        existing_snapshot = existing.scalar_one_or_none()
        if existing_snapshot and existing_snapshot.briefing_json:
            # Return cached briefing
            return BriefingOutput(**existing_snapshot.briefing_json)

        try:
            # Fetch all items from integrations
            all_items = await self._fetch_all_items(user)

            if not all_items:
                logger.info(f"No items found for user {user.id}")

            # Apply rules and scoring
            scored_items = await self._apply_rules_and_score(user, all_items)

            # Filter out items marked for removal
            filtered_items = [
                item for item in scored_items
                if not item.get("_filtered", False)
            ]

            # Sort by score
            filtered_items.sort(key=lambda x: x.get("score", 0), reverse=True)

            # Get user preferences
            preferences = await self._get_preferences(user)

            # Generate briefing via AI
            briefing_input = BriefingInput(
                user_name=user.telegram_username,
                timezone=user.timezone,
                date=today.isoformat(),
                items=filtered_items,
                rules=[],  # Already applied
                preferences=preferences,
            )

            briefing = await ai_agent.generate_briefing(briefing_input)

            # Store snapshot
            await self._store_snapshot(user, today, all_items, briefing)

            # Log event
            event = EventLog(
                user_id=user.id,
                event_type=EventType.BRIEFING_GENERATED,
                source="briefing_service",
                data={
                    "item_count": len(filtered_items),
                    "date": today.isoformat(),
                },
            )
            self.db.add(event)
            await self.db.commit()

            return briefing

        except Exception as e:
            logger.error(f"Failed to generate briefing for user {user.id}: {e}")
            # Log error
            event = EventLog(
                user_id=user.id,
                event_type=EventType.BRIEFING_FAILED,
                source="briefing_service",
                error_message=str(e),
            )
            self.db.add(event)
            await self.db.commit()
            raise

    async def _fetch_all_items(self, user: User) -> List[Dict[str, Any]]:
        """Fetch items from all active integrations."""
        all_items = []

        # Get active integrations
        result = await self.db.execute(
            select(Integration).where(
                Integration.user_id == user.id,
                Integration.status == IntegrationStatus.ACTIVE
            )
        )
        integrations = result.scalars().all()

        # Time range for fetching
        now = datetime.now(timezone.utc)
        since = now - timedelta(hours=24)
        until = now + timedelta(hours=24)  # Include upcoming events

        for integration in integrations:
            try:
                items = await self._fetch_from_integration(user, integration, since, until)
                all_items.extend(items)
            except Exception as e:
                logger.error(f"Failed to fetch from {integration.type}: {e}")
                # Update integration status
                integration.last_error = str(e)
                await self.db.commit()

        return all_items

    async def _fetch_from_integration(
        self,
        user: User,
        integration: Integration,
        since: datetime,
        until: datetime
    ) -> List[Dict[str, Any]]:
        """Fetch and normalize items from a single integration."""
        # Get valid token
        provider_map = {
            IntegrationType.GOOGLE: "google",
            IntegrationType.SLACK: "slack",
            IntegrationType.JIRA: "jira",
        }
        provider = provider_map.get(integration.type)
        if not provider:
            return []

        access_token = await oauth_service.get_valid_token(self.db, user.id, provider)
        if not access_token:
            integration.status = IntegrationStatus.EXPIRED
            await self.db.commit()
            return []

        # Create integration instance and fetch
        items = []
        if integration.type == IntegrationType.GOOGLE:
            # Unified Google integration (Calendar + Gmail + Drive)
            client = GoogleIntegration(access_token)
            items = await client.fetch_all_items(since, until)
            # Add base scores
            for item in items:
                item["score"] = self._compute_base_score(item)
        elif integration.type == IntegrationType.SLACK:
            client = SlackIntegration(
                access_token,
                user_id=integration.config.get("user_id")
            )
            items = await client.get_normalized_items(since, until)
            for item in items:
                item["score"] = client.compute_base_score(item)
        elif integration.type == IntegrationType.JIRA:
            client = JiraIntegration(
                access_token,
                cloud_id=integration.config.get("cloud_id")
            )
            items = await client.get_normalized_items(since, until)
            for item in items:
                item["score"] = client.compute_base_score(item)

        # Update last sync
        integration.last_sync_at = datetime.now(timezone.utc)
        await self.db.commit()

        return items

    def _compute_base_score(self, item: Dict[str, Any]) -> float:
        """Compute base importance score for an item."""
        score = 50.0

        # Priority-based scoring
        priority = item.get("priority")
        if hasattr(priority, "value"):
            priority = priority.value
        priority_scores = {
            "critical": 40,
            "high": 25,
            "medium": 10,
            "low": 0,
            "informational": -10,
        }
        score += priority_scores.get(priority, 0)

        # Actionable items get boost
        if item.get("is_actionable"):
            score += 10

        # Time-sensitive items
        due_date = item.get("due_date")
        if due_date:
            if isinstance(due_date, datetime):
                hours_until = (due_date - datetime.now(timezone.utc)).total_seconds() / 3600
                if hours_until < 0:
                    score += 30  # Overdue
                elif hours_until < 4:
                    score += 20
                elif hours_until < 24:
                    score += 10

        return min(max(score, 0), 100)

    async def _apply_rules_and_score(
        self,
        user: User,
        items: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Apply user rules to items and update scores."""
        # Get active rules
        result = await self.db.execute(
            select(Rule).where(
                Rule.user_id == user.id,
                Rule.is_active == True
            ).order_by(Rule.priority.desc())
        )
        rules = result.scalars().all()

        for item in items:
            item["rules_applied"] = []

            for rule in rules:
                if rule.matches(item):
                    item, item["score"] = rule.apply(item, item.get("score", 50))
                    item["rules_applied"].append(rule.id)

                    # Update rule stats
                    rule.times_applied += 1
                    rule.last_applied_at = datetime.now(timezone.utc)

        await self.db.commit()
        return items

    async def _get_preferences(self, user: User) -> Dict[str, Any]:
        """Get user preferences with defaults."""
        preferences = dict(DEFAULT_PREFERENCES)

        result = await self.db.execute(
            select(Preference).where(Preference.user_id == user.id)
        )
        user_prefs = result.scalars().all()

        for pref in user_prefs:
            preferences[pref.key] = pref.value

        return preferences

    async def _store_snapshot(
        self,
        user: User,
        snapshot_date: date,
        items: List[Dict[str, Any]],
        briefing: BriefingOutput
    ):
        """Store the daily snapshot."""
        # Count items by priority
        critical = sum(1 for i in items if i.get("priority") == ItemPriority.CRITICAL)
        high = sum(1 for i in items if i.get("priority") == ItemPriority.HIGH)

        snapshot = DailySnapshot(
            user_id=user.id,
            snapshot_date=snapshot_date,
            raw_data={"items": items},
            briefing_text=self._format_briefing_text(briefing),
            briefing_json=briefing.model_dump(),
            total_items=len(items),
            critical_count=critical,
            high_count=high,
        )
        self.db.add(snapshot)
        await self.db.commit()

    def _format_briefing_text(self, briefing: BriefingOutput) -> str:
        """Format briefing as plain text for messaging."""
        lines = []
        lines.append(briefing.greeting)
        lines.append("")
        lines.append(f"📋 {briefing.summary}")
        lines.append("")

        for section in briefing.sections:
            lines.append(f"{section.emoji} **{section.title}**")
            for item in section.items[:5]:  # Limit items per section
                priority_emoji = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "🟢"}.get(item.priority, "⚪")
                lines.append(f"  {priority_emoji} {item.title}")
                if item.summary:
                    lines.append(f"      {item.summary[:100]}")
            if section.insights:
                lines.append(f"  💡 {section.insights}")
            lines.append("")

        if briefing.warnings:
            lines.append("⚠️ **Alerts:**")
            for warning in briefing.warnings:
                lines.append(f"  • {warning}")
            lines.append("")

        lines.append(briefing.closing)

        return "\n".join(lines)

    async def get_today_snapshot(self, user: User) -> Optional[DailySnapshot]:
        """Get today's snapshot if it exists."""
        result = await self.db.execute(
            select(DailySnapshot).where(
                DailySnapshot.user_id == user.id,
                DailySnapshot.snapshot_date == date.today()
            )
        )
        return result.scalar_one_or_none()


briefing_service = None  # Initialized with db session when needed
