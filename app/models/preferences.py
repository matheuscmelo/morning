from sqlalchemy import (
    Column, Integer, String, DateTime, ForeignKey, Text, Index, JSON
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.core.database import Base


class Preference(Base):
    """
    User preferences for briefing customization.

    Stores general preferences that don't fit the rule model,
    such as formatting preferences, summary length, etc.
    """
    __tablename__ = "preferences"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    # Preference key-value
    key = Column(String(128), nullable=False)
    value = Column(JSON, nullable=False)

    # Source of preference (user-set, inferred, default)
    source = Column(String(32), default="user", nullable=False)

    # Relationships
    user = relationship("User", back_populates="preferences")

    __table_args__ = (
        Index("ix_preferences_user_key", "user_id", "key", unique=True),
    )


# Default preferences
DEFAULT_PREFERENCES = {
    "briefing_format": "detailed",  # brief, detailed, bullet_points
    "max_items": 10,
    "group_by_source": True,
    "include_low_priority": False,
    "email_summary_length": 100,  # characters
    "show_calendar_conflicts": True,
    "jira_status_filter": ["To Do", "In Progress"],
    "slack_include_threads": False,
    "language": "en",
}
