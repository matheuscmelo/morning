from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, ForeignKey,
    Enum as SQLEnum, Text, Index, JSON
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
import enum

from app.core.database import Base


class IntegrationType(str, enum.Enum):
    GOOGLE = "google"  # Calendar + Gmail + Drive (single connection)
    SLACK = "slack"
    JIRA = "jira"


class IntegrationStatus(str, enum.Enum):
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"
    ERROR = "error"


class Integration(Base):
    """
    User integration with external services.

    Tracks which services are connected and their status.
    """
    __tablename__ = "integrations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    # Integration type
    type = Column(SQLEnum(IntegrationType), nullable=False)
    status = Column(SQLEnum(IntegrationStatus), default=IntegrationStatus.ACTIVE, nullable=False)

    # External identifiers
    external_id = Column(String(256), nullable=True)  # e.g., Slack workspace ID
    external_name = Column(String(256), nullable=True)  # e.g., "My Workspace"

    # Configuration (service-specific settings)
    config = Column(JSON, default=dict, nullable=False)

    # Webhook support
    webhook_url = Column(String(512), nullable=True)
    webhook_secret = Column(String(128), nullable=True)

    # Last sync info
    last_sync_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)

    # Relationships
    user = relationship("User", back_populates="integrations")

    __table_args__ = (
        Index("ix_integrations_user_type", "user_id", "type"),
        Index("ix_integrations_status", "status"),
    )


class OAuthToken(Base):
    """
    OAuth tokens for external services.

    Stored separately from Integration for security.
    Tokens are encrypted at rest (handled at application level).
    """
    __tablename__ = "oauth_tokens"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    # Token identification
    provider = Column(String(64), nullable=False)  # google, slack, jira
    scope = Column(Text, nullable=True)  # Granted scopes

    # Token data (should be encrypted in production)
    access_token = Column(Text, nullable=False)
    refresh_token = Column(Text, nullable=True)
    token_type = Column(String(32), default="Bearer", nullable=False)

    # Expiration
    expires_at = Column(DateTime(timezone=True), nullable=True)

    # Relationships
    user = relationship("User", back_populates="oauth_tokens")

    __table_args__ = (
        Index("ix_oauth_tokens_user_provider", "user_id", "provider", unique=True),
    )

    def is_expired(self) -> bool:
        """Check if token is expired."""
        from datetime import datetime, timezone
        if not self.expires_at:
            return False
        return self.expires_at < datetime.now(timezone.utc)
