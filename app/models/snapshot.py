from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, ForeignKey,
    Enum as SQLEnum, Text, Index, JSON, Float, Date
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
import enum
from datetime import date

from app.core.database import Base


class ItemSource(str, enum.Enum):
    EMAIL = "email"
    CALENDAR = "calendar"
    DRIVE = "drive"
    SLACK = "slack"
    JIRA = "jira"


class ItemPriority(str, enum.Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFORMATIONAL = "informational"


class DailySnapshot(Base):
    """
    Daily snapshot of user's data for briefing.

    Each snapshot represents the state of all integrations
    at the time of briefing generation.
    """
    __tablename__ = "daily_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Snapshot date (one per day per user)
    snapshot_date = Column(Date, nullable=False)

    # Raw data from integrations (for debugging/replay)
    raw_data = Column(JSON, default=dict, nullable=False)

    # Generated briefing
    briefing_text = Column(Text, nullable=True)
    briefing_json = Column(JSON, nullable=True)

    # Stats
    total_items = Column(Integer, default=0, nullable=False)
    critical_count = Column(Integer, default=0, nullable=False)
    high_count = Column(Integer, default=0, nullable=False)

    # Delivery status
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    delivery_channel = Column(String(32), nullable=True)

    # Relationships
    user = relationship("User", back_populates="snapshots")
    items = relationship("NormalizedItem", back_populates="snapshot", cascade="all, delete-orphan")

    __table_args__ = (
        Index("ix_snapshots_user_date", "user_id", "snapshot_date", unique=True),
        Index("ix_snapshots_date", "snapshot_date"),
    )


class NormalizedItem(Base):
    """
    Normalized item from any integration source.

    All data from different sources is normalized to this schema
    for consistent processing and display.
    """
    __tablename__ = "normalized_items"

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_id = Column(Integer, ForeignKey("daily_snapshots.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Source identification
    source = Column(SQLEnum(ItemSource), nullable=False)
    source_id = Column(String(512), nullable=False)  # External ID for deduplication

    # Content
    title = Column(String(512), nullable=False)
    summary = Column(Text, nullable=True)
    body = Column(Text, nullable=True)  # Full content if needed

    # Metadata
    sender = Column(String(256), nullable=True)  # Email sender, Slack user, etc.
    recipients = Column(JSON, default=list, nullable=False)  # List of recipients
    channel = Column(String(256), nullable=True)  # Slack channel, Jira project, etc.

    # Timing
    timestamp = Column(DateTime(timezone=True), nullable=True)  # Original timestamp
    due_date = Column(DateTime(timezone=True), nullable=True)  # For tasks/events
    duration_minutes = Column(Integer, nullable=True)  # For calendar events

    # Priority and scoring
    priority = Column(SQLEnum(ItemPriority), default=ItemPriority.MEDIUM, nullable=False)
    score = Column(Float, default=0.0, nullable=False)  # Computed importance score
    score_breakdown = Column(JSON, default=dict, nullable=False)  # Explanation of score

    # Rule application
    rules_applied = Column(JSON, default=list, nullable=False)  # IDs of rules that affected this item

    # Status
    is_actionable = Column(Boolean, default=True, nullable=False)
    action_type = Column(String(64), nullable=True)  # respond, attend, review, etc.

    # Additional data
    url = Column(String(1024), nullable=True)  # Link to original item
    extra_data = Column(JSON, default=dict, nullable=False)  # Source-specific data

    # Relationships
    snapshot = relationship("DailySnapshot", back_populates="items")

    __table_args__ = (
        Index("ix_items_snapshot_priority", "snapshot_id", "priority"),
        Index("ix_items_source", "source", "source_id"),
    )
