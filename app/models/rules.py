from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, ForeignKey,
    Enum as SQLEnum, Text, Index, JSON
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
import enum

from app.core.database import Base


class RuleType(str, enum.Enum):
    """Types of rules that can be applied."""
    PRIORITY_BOOST = "priority_boost"      # Increase priority for matching items
    PRIORITY_REDUCE = "priority_reduce"    # Decrease priority for matching items
    FILTER_OUT = "filter_out"              # Exclude from briefing entirely
    ALWAYS_INCLUDE = "always_include"      # Always include in briefing
    ALERT_THRESHOLD = "alert_threshold"    # Trigger live mode alert
    TAG = "tag"                            # Add custom tag to item


class RuleConditionType(str, enum.Enum):
    """Types of conditions for rule matching."""
    SENDER_EQUALS = "sender_equals"
    SENDER_CONTAINS = "sender_contains"
    SENDER_DOMAIN = "sender_domain"
    CHANNEL_EQUALS = "channel_equals"
    SUBJECT_CONTAINS = "subject_contains"
    BODY_CONTAINS = "body_contains"
    SOURCE_TYPE = "source_type"
    MEETING_COUNT_GT = "meeting_count_gt"
    MENTIONED = "mentioned"
    IS_THREAD_REPLY = "is_thread_reply"
    PRIORITY_EQUALS = "priority_equals"


class Rule(Base):
    """
    User-defined rules for customizing briefings.

    Rules are extracted from natural language via LLM
    and stored as structured data for deterministic application.

    Example rules:
    - "Emails from my manager are always important"
      -> condition: sender_equals, value: "manager@company.com", action: priority_boost, modifier: 2.0

    - "Ignore Slack unless I'm mentioned"
      -> condition: source_type=slack AND NOT mentioned, action: filter_out
    """
    __tablename__ = "rules"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    # Rule metadata
    name = Column(String(256), nullable=False)  # Human-readable name
    description = Column(Text, nullable=True)   # Original natural language
    is_active = Column(Boolean, default=True, nullable=False)

    # Conditions (all must match - AND logic)
    # Each condition: {"type": "sender_equals", "value": "boss@company.com", "negate": false}
    conditions = Column(JSON, nullable=False)

    # Action
    rule_type = Column(SQLEnum(RuleType), nullable=False)
    action_value = Column(JSON, nullable=True)  # Modifier, tag name, threshold, etc.

    # Priority (higher = applied first)
    priority = Column(Integer, default=0, nullable=False)

    # Stats
    times_applied = Column(Integer, default=0, nullable=False)
    last_applied_at = Column(DateTime(timezone=True), nullable=True)

    # Relationships
    user = relationship("User", back_populates="rules")

    __table_args__ = (
        Index("ix_rules_user_active", "user_id", "is_active"),
    )

    def matches(self, item: dict) -> bool:
        """
        Check if this rule matches a normalized item.

        Args:
            item: Dict representation of NormalizedItem

        Returns:
            True if all conditions match
        """
        for condition in self.conditions:
            cond_type = condition.get("type")
            value = condition.get("value")
            negate = condition.get("negate", False)

            result = self._check_condition(cond_type, value, item)

            if negate:
                result = not result

            if not result:
                return False

        return True

    def _check_condition(self, cond_type: str, value, item: dict) -> bool:
        """Check a single condition against an item."""
        if cond_type == "sender_equals":
            return item.get("sender", "").lower() == value.lower()

        elif cond_type == "sender_contains":
            return value.lower() in item.get("sender", "").lower()

        elif cond_type == "sender_domain":
            sender = item.get("sender", "")
            if "@" in sender:
                domain = sender.split("@")[-1].lower()
                return domain == value.lower()
            return False

        elif cond_type == "channel_equals":
            return item.get("channel", "").lower() == value.lower()

        elif cond_type == "subject_contains":
            return value.lower() in item.get("title", "").lower()

        elif cond_type == "body_contains":
            body = item.get("body") or item.get("summary") or ""
            return value.lower() in body.lower()

        elif cond_type == "source_type":
            return item.get("source") == value

        elif cond_type == "mentioned":
            return item.get("metadata", {}).get("mentioned", False)

        elif cond_type == "is_thread_reply":
            return item.get("metadata", {}).get("is_thread_reply", False)

        elif cond_type == "priority_equals":
            return item.get("priority") == value

        return False

    def apply(self, item: dict, score: float) -> tuple[dict, float]:
        """
        Apply this rule's action to an item.

        Returns:
            Updated (item, score) tuple
        """
        if self.rule_type == RuleType.PRIORITY_BOOST:
            modifier = self.action_value.get("modifier", 1.5) if self.action_value else 1.5
            score *= modifier

        elif self.rule_type == RuleType.PRIORITY_REDUCE:
            modifier = self.action_value.get("modifier", 0.5) if self.action_value else 0.5
            score *= modifier

        elif self.rule_type == RuleType.FILTER_OUT:
            item["_filtered"] = True

        elif self.rule_type == RuleType.ALWAYS_INCLUDE:
            item["_always_include"] = True
            score = max(score, 100)  # Ensure high score

        elif self.rule_type == RuleType.TAG:
            tags = item.get("_tags", [])
            tag_name = self.action_value.get("tag") if self.action_value else "custom"
            tags.append(tag_name)
            item["_tags"] = tags

        return item, score
