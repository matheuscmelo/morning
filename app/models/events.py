from sqlalchemy import (
    Column, Integer, String, DateTime, ForeignKey,
    Enum as SQLEnum, Text, Index, JSON
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
import enum

from app.core.database import Base


class EventType(str, enum.Enum):
    """Types of events logged."""
    # User actions
    ONBOARDING_STARTED = "onboarding_started"
    ONBOARDING_COMPLETED = "onboarding_completed"
    INTEGRATION_CONNECTED = "integration_connected"
    INTEGRATION_DISCONNECTED = "integration_disconnected"

    # Briefing events
    BRIEFING_GENERATED = "briefing_generated"
    BRIEFING_DELIVERED = "briefing_delivered"
    BRIEFING_FAILED = "briefing_failed"

    # Chat events
    CHAT_MESSAGE = "chat_message"
    CHAT_MESSAGE_RECEIVED = "chat_message_received"
    CHAT_RESPONSE_SENT = "chat_response_sent"

    # Access control
    FEATURE_BLOCKED = "feature_blocked"

    # Live mode events
    LIVE_ALERT_TRIGGERED = "live_alert_triggered"
    LIVE_ALERT_SENT = "live_alert_sent"
    LIVE_ALERT_SUPPRESSED = "live_alert_suppressed"

    # Rule events
    RULE_CREATED = "rule_created"
    RULE_DELETED = "rule_deleted"
    RULE_APPLIED = "rule_applied"

    # Subscription events
    SUBSCRIPTION_UPGRADED = "subscription_upgraded"
    SUBSCRIPTION_DOWNGRADED = "subscription_downgraded"
    SUBSCRIPTION_EXPIRED = "subscription_expired"

    # Errors
    OAUTH_ERROR = "oauth_error"
    API_ERROR = "api_error"
    DELIVERY_ERROR = "delivery_error"


class EventLog(Base):
    """
    Event log for auditing and debugging.

    Lightweight logging of significant events.
    """
    __tablename__ = "event_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Event details
    event_type = Column(SQLEnum(EventType), nullable=False)
    source = Column(String(64), nullable=True)  # Component that generated the event

    # Event data
    data = Column(JSON, default=dict, nullable=False)
    error_message = Column(Text, nullable=True)

    # Relationships
    user = relationship("User", back_populates="event_logs")

    __table_args__ = (
        Index("ix_events_user_type", "user_id", "event_type"),
        Index("ix_events_created", "created_at"),
        Index("ix_events_type_created", "event_type", "created_at"),
    )
