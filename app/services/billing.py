"""
Billing and feature flag service.

Manages Pro subscription status and feature gating.
Feature-flag based implementation (no Stripe integration required for MVP).
"""

from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
import logging

from app.models.user import User, UserTier
from app.models.events import EventLog, EventType
from app.core.config import settings

logger = logging.getLogger(__name__)


class FeatureFlags:
    """
    Feature flag definitions for Free vs Pro tiers.

    All feature checks are centralized here for easy modification.
    """

    # Free tier limits
    FREE_MAX_INTEGRATIONS = 2
    FREE_BRIEFING_ENABLED = True
    FREE_CHAT_ENABLED = True
    FREE_RULES_ENABLED = False
    FREE_LIVE_MODE_ENABLED = False
    FREE_WHATSAPP_ENABLED = False

    # Pro tier limits
    PRO_MAX_INTEGRATIONS = 999  # Effectively unlimited
    PRO_BRIEFING_ENABLED = True
    PRO_CHAT_ENABLED = True
    PRO_RULES_ENABLED = True
    PRO_LIVE_MODE_ENABLED = True
    PRO_WHATSAPP_ENABLED = True

    @classmethod
    def get_features(cls, tier: UserTier) -> Dict[str, Any]:
        """Get all feature flags for a tier."""
        if tier == UserTier.PRO:
            return {
                "max_integrations": cls.PRO_MAX_INTEGRATIONS,
                "briefing": cls.PRO_BRIEFING_ENABLED,
                "chat": cls.PRO_CHAT_ENABLED,
                "rules": cls.PRO_RULES_ENABLED,
                "live_mode": cls.PRO_LIVE_MODE_ENABLED,
                "whatsapp": cls.PRO_WHATSAPP_ENABLED,
                "tier": "pro",
                "price": settings.PRO_PRICE_MONTHLY,
            }
        else:
            return {
                "max_integrations": cls.FREE_MAX_INTEGRATIONS,
                "briefing": cls.FREE_BRIEFING_ENABLED,
                "chat": cls.FREE_CHAT_ENABLED,
                "rules": cls.FREE_RULES_ENABLED,
                "live_mode": cls.FREE_LIVE_MODE_ENABLED,
                "whatsapp": cls.FREE_WHATSAPP_ENABLED,
                "tier": "free",
                "price": 0,
            }

    @classmethod
    def can_use_feature(cls, user: User, feature: str) -> bool:
        """Check if user can use a specific feature."""
        if user.is_pro():
            features = cls.get_features(UserTier.PRO)
        else:
            features = cls.get_features(UserTier.FREE)

        return features.get(feature, False)


class BillingService:
    """
    Billing service for managing subscriptions.

    MVP implementation uses feature flags without payment integration.
    Can be extended to integrate with Stripe/Paddle/etc.
    """

    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_user_tier(self, user: User) -> Dict[str, Any]:
        """Get user's current tier and features."""
        is_pro = user.is_pro()

        return {
            "tier": "pro" if is_pro else "free",
            "features": FeatureFlags.get_features(UserTier.PRO if is_pro else UserTier.FREE),
            "expires_at": user.tier_expires_at.isoformat() if user.tier_expires_at else None,
        }

    async def upgrade_to_pro(
        self,
        user: User,
        duration_days: int = 30,
        payment_reference: Optional[str] = None
    ) -> bool:
        """
        Upgrade user to Pro tier.

        In production, this would be called after successful payment.
        """
        user.tier = UserTier.PRO
        user.tier_expires_at = datetime.now(timezone.utc) + timedelta(days=duration_days)

        # Log event
        event = EventLog(
            user_id=user.id,
            event_type=EventType.SUBSCRIPTION_UPGRADED,
            source="billing",
            data={
                "duration_days": duration_days,
                "payment_reference": payment_reference,
                "expires_at": user.tier_expires_at.isoformat(),
            },
        )
        self.db.add(event)

        await self.db.commit()
        logger.info(f"User {user.id} upgraded to Pro")
        return True

    async def downgrade_to_free(self, user: User, reason: str = "manual") -> bool:
        """Downgrade user to Free tier."""
        old_tier = user.tier
        user.tier = UserTier.FREE
        user.tier_expires_at = None
        user.live_mode_enabled = False  # Disable Pro features

        # Log event
        event = EventLog(
            user_id=user.id,
            event_type=EventType.SUBSCRIPTION_DOWNGRADED,
            source="billing",
            data={"reason": reason, "previous_tier": old_tier.value},
        )
        self.db.add(event)

        await self.db.commit()
        logger.info(f"User {user.id} downgraded to Free")
        return True

    async def check_expired_subscriptions(self) -> int:
        """
        Check and expire subscriptions that have passed their expiration date.

        Returns the number of expired subscriptions processed.
        """
        now = datetime.now(timezone.utc)

        result = await self.db.execute(
            select(User).where(
                User.tier == UserTier.PRO,
                User.tier_expires_at < now
            )
        )
        expired_users = result.scalars().all()

        for user in expired_users:
            await self.downgrade_to_free(user, reason="expired")

            # Log expiration event
            event = EventLog(
                user_id=user.id,
                event_type=EventType.SUBSCRIPTION_EXPIRED,
                source="billing",
            )
            self.db.add(event)

        await self.db.commit()
        return len(expired_users)

    async def extend_subscription(self, user: User, additional_days: int = 30) -> bool:
        """Extend an existing Pro subscription."""
        if user.tier != UserTier.PRO:
            return False

        if user.tier_expires_at:
            # Extend from current expiration
            user.tier_expires_at += timedelta(days=additional_days)
        else:
            # Set new expiration
            user.tier_expires_at = datetime.now(timezone.utc) + timedelta(days=additional_days)

        await self.db.commit()
        return True

    def check_integration_limit(self, user: User, current_count: int) -> bool:
        """Check if user can add another integration."""
        features = FeatureFlags.get_features(
            UserTier.PRO if user.is_pro() else UserTier.FREE
        )
        return current_count < features["max_integrations"]

    def get_upgrade_message(self, feature: str) -> str:
        """Get upgrade prompt message for a specific feature."""
        messages = {
            "rules": (
                "✨ *Rule customization is a Pro feature*\n\n"
                "Teach me your preferences to get a smarter briefing!\n\n"
                "Pro features include:\n"
                "• Custom rules and preferences\n"
                "• Live mode alerts\n"
                "• WhatsApp delivery\n"
                "• Unlimited integrations\n\n"
                f"Only ${settings.PRO_PRICE_MONTHLY}/month"
            ),
            "live_mode": (
                "✨ *Live Mode is a Pro feature*\n\n"
                "Get intelligent reminders throughout your day:\n"
                "• Upcoming meeting alerts\n"
                "• Deadline reminders\n"
                "• High-priority notifications\n\n"
                f"Only ${settings.PRO_PRICE_MONTHLY}/month"
            ),
            "whatsapp": (
                "✨ *WhatsApp delivery is a Pro feature*\n\n"
                "Get your briefings on WhatsApp!\n\n"
                f"Only ${settings.PRO_PRICE_MONTHLY}/month"
            ),
            "integrations": (
                "✨ *You've reached the free integration limit*\n\n"
                f"Free accounts can connect up to {FeatureFlags.FREE_MAX_INTEGRATIONS} integrations.\n\n"
                "Upgrade to Pro for unlimited integrations!\n\n"
                f"Only ${settings.PRO_PRICE_MONTHLY}/month"
            ),
        }
        return messages.get(feature, "Upgrade to Pro to unlock this feature!")


# Feature check decorators (can be used in endpoints)
def require_pro(feature: str = "generic"):
    """Decorator to require Pro subscription for a feature."""
    def decorator(func):
        async def wrapper(user: User, *args, **kwargs):
            if not user.is_pro():
                billing = BillingService(None)  # Message-only
                raise FeatureNotAvailableError(
                    billing.get_upgrade_message(feature)
                )
            return await func(user, *args, **kwargs)
        return wrapper
    return decorator


class FeatureNotAvailableError(Exception):
    """Raised when user tries to access a feature they don't have access to."""
    pass
