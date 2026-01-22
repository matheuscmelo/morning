from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, Enum as SQLEnum,
    Index
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from datetime import datetime
import enum

from app.core.database import Base


class UserTier(str, enum.Enum):
    FREE = "free"
    PRO = "pro"


class DeliveryChannel(str, enum.Enum):
    TELEGRAM = "telegram"
    WHATSAPP = "whatsapp"


class User(Base):
    """
    User model - core entity for all user data.

    Indexes:
    - telegram_chat_id: Fast lookup for incoming Telegram messages
    - whatsapp_phone: Fast lookup for incoming WhatsApp messages
    - next_briefing_at: Efficient scheduling queries
    """
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    # Identification
    telegram_chat_id = Column(String(64), unique=True, nullable=True, index=True)
    telegram_username = Column(String(128), nullable=True)
    whatsapp_phone = Column(String(32), unique=True, nullable=True, index=True)

    # Subscription
    tier = Column(SQLEnum(UserTier), default=UserTier.FREE, nullable=False)
    tier_expires_at = Column(DateTime(timezone=True), nullable=True)

    # Delivery preferences
    delivery_channel = Column(SQLEnum(DeliveryChannel), default=DeliveryChannel.TELEGRAM, nullable=False)

    # Briefing schedule
    briefing_enabled = Column(Boolean, default=True, nullable=False)
    briefing_hour = Column(Integer, default=7, nullable=False)  # 0-23
    briefing_minute = Column(Integer, default=0, nullable=False)  # 0-59
    timezone = Column(String(64), default="UTC", nullable=False)
    next_briefing_at = Column(DateTime(timezone=True), nullable=True, index=True)

    # Live Mode (Pro feature)
    live_mode_enabled = Column(Boolean, default=False, nullable=False)
    quiet_hours_start = Column(Integer, default=22, nullable=False)  # 10 PM
    quiet_hours_end = Column(Integer, default=7, nullable=False)     # 7 AM

    # Status
    is_active = Column(Boolean, default=True, nullable=False)
    onboarding_completed = Column(Boolean, default=False, nullable=False)

    # Relationships
    integrations = relationship("Integration", back_populates="user", cascade="all, delete-orphan")
    oauth_tokens = relationship("OAuthToken", back_populates="user", cascade="all, delete-orphan")
    snapshots = relationship("DailySnapshot", back_populates="user", cascade="all, delete-orphan")
    rules = relationship("Rule", back_populates="user", cascade="all, delete-orphan")
    preferences = relationship("Preference", back_populates="user", cascade="all, delete-orphan")
    event_logs = relationship("EventLog", back_populates="user", cascade="all, delete-orphan")

    __table_args__ = (
        Index("ix_users_next_briefing", "next_briefing_at", "briefing_enabled", "is_active"),
    )

    def is_pro(self) -> bool:
        """Check if user has active Pro subscription."""
        if self.tier != UserTier.PRO:
            return False
        if self.tier_expires_at and self.tier_expires_at < datetime.utcnow():
            return False
        return True

    def can_add_integration(self, current_count: int) -> bool:
        """Check if user can add another integration."""
        from app.core.config import settings
        if self.is_pro():
            return True
        return current_count < settings.FREE_MAX_INTEGRATIONS
