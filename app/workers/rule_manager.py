"""
Rule management service.

Handles extraction, validation, and management of user-defined rules.
"""

from typing import List, Optional, Dict, Any
from datetime import datetime, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
import logging

from app.models.user import User
from app.models.rules import Rule, RuleType, RuleConditionType
from app.models.integration import Integration, IntegrationType
from app.services.ai.agent import ai_agent
from app.services.ai.schemas import RuleExtractionInput, RuleExtractionOutput, ExtractedRule

logger = logging.getLogger(__name__)


class RuleManager:
    """
    Manages user rules for briefing customization.

    Rules are extracted from natural language via LLM,
    validated, and stored as structured data for deterministic application.
    """

    # Valid condition types and their expected value types
    VALID_CONDITIONS = {
        RuleConditionType.SENDER_EQUALS: str,
        RuleConditionType.SENDER_CONTAINS: str,
        RuleConditionType.SENDER_DOMAIN: str,
        RuleConditionType.CHANNEL_EQUALS: str,
        RuleConditionType.SUBJECT_CONTAINS: str,
        RuleConditionType.BODY_CONTAINS: str,
        RuleConditionType.SOURCE_TYPE: str,
        RuleConditionType.MEETING_COUNT_GT: int,
        RuleConditionType.MENTIONED: bool,
        RuleConditionType.IS_THREAD_REPLY: bool,
        RuleConditionType.PRIORITY_EQUALS: str,
    }

    # Valid rule types and their expected action value structure
    VALID_RULE_TYPES = {
        RuleType.PRIORITY_BOOST: {"modifier": float},
        RuleType.PRIORITY_REDUCE: {"modifier": float},
        RuleType.FILTER_OUT: None,
        RuleType.ALWAYS_INCLUDE: None,
        RuleType.ALERT_THRESHOLD: {"threshold": str},
        RuleType.TAG: {"tag": str},
    }

    def __init__(self, db: AsyncSession):
        self.db = db

    async def extract_rules_from_message(
        self,
        user: User,
        message: str
    ) -> RuleExtractionOutput:
        """
        Extract rules from a natural language message.

        Returns the extraction result with potential rules and confirmation.
        """
        if not user.is_pro():
            return RuleExtractionOutput(
                understood=False,
                rules=[],
                clarification_needed=None,
                confirmation_message="Rule customization is a Pro feature. Upgrade to unlock this feature!",
            )

        # Get existing rules for context
        existing_rules = await self.get_user_rules(user)
        existing_rules_data = [
            {"name": r.name, "description": r.description}
            for r in existing_rules
        ]

        # Get available integrations
        result = await self.db.execute(
            select(Integration.type).where(Integration.user_id == user.id)
        )
        integration_types = [t.value for t in result.scalars().all()]

        # Extract rules via AI
        input_data = RuleExtractionInput(
            user_message=message,
            existing_rules=existing_rules_data,
            available_integrations=integration_types,
        )

        return await ai_agent.extract_rules(input_data)

    async def create_rule_from_extraction(
        self,
        user: User,
        extracted_rule: ExtractedRule
    ) -> Optional[Rule]:
        """
        Create a rule from an extracted rule if valid.

        Returns the created rule or None if validation fails.
        """
        # Validate the extracted rule
        if not self._validate_extracted_rule(extracted_rule):
            logger.warning(f"Invalid extracted rule: {extracted_rule}")
            return None

        # Convert to Rule model
        rule = Rule(
            user_id=user.id,
            name=extracted_rule.name,
            description=extracted_rule.description,
            is_active=True,
            conditions=[c.model_dump() for c in extracted_rule.conditions],
            rule_type=RuleType(extracted_rule.rule_type),
            action_value=extracted_rule.action_value,
            priority=0,  # Default priority
        )

        self.db.add(rule)
        await self.db.commit()
        await self.db.refresh(rule)

        return rule

    def _validate_extracted_rule(self, rule: ExtractedRule) -> bool:
        """Validate an extracted rule."""
        # Check confidence threshold
        if rule.confidence < 0.5:
            return False

        # Validate rule type
        try:
            RuleType(rule.rule_type)
        except ValueError:
            return False

        # Validate conditions
        for condition in rule.conditions:
            try:
                cond_type = RuleConditionType(condition.type)
            except ValueError:
                return False

            # Check value type (basic validation)
            expected_type = self.VALID_CONDITIONS.get(cond_type)
            if expected_type and not isinstance(condition.value, (str, int, float, bool)):
                return False

        return True

    async def get_user_rules(self, user: User) -> List[Rule]:
        """Get all rules for a user."""
        result = await self.db.execute(
            select(Rule).where(Rule.user_id == user.id).order_by(Rule.priority.desc())
        )
        return result.scalars().all()

    async def get_active_rules(self, user: User) -> List[Rule]:
        """Get active rules for a user."""
        result = await self.db.execute(
            select(Rule).where(
                Rule.user_id == user.id,
                Rule.is_active == True
            ).order_by(Rule.priority.desc())
        )
        return result.scalars().all()

    async def toggle_rule(self, rule_id: int, user: User) -> Optional[Rule]:
        """Toggle a rule's active status."""
        result = await self.db.execute(
            select(Rule).where(Rule.id == rule_id, Rule.user_id == user.id)
        )
        rule = result.scalar_one_or_none()

        if rule:
            rule.is_active = not rule.is_active
            await self.db.commit()
            await self.db.refresh(rule)

        return rule

    async def delete_rule(self, rule_id: int, user: User) -> bool:
        """Delete a rule."""
        result = await self.db.execute(
            select(Rule).where(Rule.id == rule_id, Rule.user_id == user.id)
        )
        rule = result.scalar_one_or_none()

        if rule:
            await self.db.delete(rule)
            await self.db.commit()
            return True

        return False

    async def update_rule_priority(self, rule_id: int, user: User, priority: int) -> Optional[Rule]:
        """Update a rule's priority."""
        result = await self.db.execute(
            select(Rule).where(Rule.id == rule_id, Rule.user_id == user.id)
        )
        rule = result.scalar_one_or_none()

        if rule:
            rule.priority = priority
            await self.db.commit()
            await self.db.refresh(rule)

        return rule

    def format_rules_for_display(self, rules: List[Rule]) -> str:
        """Format rules for display in chat."""
        if not rules:
            return "You don't have any rules set up yet."

        lines = ["*Your Rules:*", ""]

        for i, rule in enumerate(rules, 1):
            status = "✅" if rule.is_active else "⏸️"
            lines.append(f"{status} *{i}. {rule.name}*")
            lines.append(f"   _{rule.description}_")
            lines.append(f"   Applied {rule.times_applied} times")
            lines.append("")

        return "\n".join(lines)


# Example rules that users might create:
EXAMPLE_RULES = [
    {
        "natural_language": "Emails from my manager are always important",
        "extracted": {
            "name": "Manager emails high priority",
            "description": "Emails from my manager are always important",
            "conditions": [
                {"type": "sender_contains", "value": "manager@company.com", "negate": False}
            ],
            "rule_type": "priority_boost",
            "action_value": {"modifier": 2.0},
            "confidence": 0.95,
        },
    },
    {
        "natural_language": "Ignore Slack unless I'm mentioned",
        "extracted": {
            "name": "Filter unmentioned Slack",
            "description": "Ignore Slack unless I'm mentioned",
            "conditions": [
                {"type": "source_type", "value": "slack", "negate": False},
                {"type": "mentioned", "value": True, "negate": True},
            ],
            "rule_type": "filter_out",
            "action_value": None,
            "confidence": 0.9,
        },
    },
    {
        "natural_language": "Warn me if I have more than 3 meetings",
        "extracted": {
            "name": "Meeting overload warning",
            "description": "Warn me if I have more than 3 meetings",
            "conditions": [
                {"type": "meeting_count_gt", "value": 3, "negate": False}
            ],
            "rule_type": "alert_threshold",
            "action_value": {"threshold": "meeting_count"},
            "confidence": 0.85,
        },
    },
]
