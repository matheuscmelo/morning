"""
Base messaging service that routes to appropriate channel.
"""

from typing import Optional
import logging

from app.models.user import User, DeliveryChannel
from app.services.ai.schemas import BriefingOutput, LiveAlertOutput

logger = logging.getLogger(__name__)


class MessagingService:
    """Unified messaging service that routes to Telegram or WhatsApp."""

    async def send_briefing(self, user: User, briefing: BriefingOutput) -> bool:
        """Send a briefing to the user via their preferred channel."""
        from app.services.messaging.telegram import TelegramBot
        from app.services.messaging.whatsapp import WhatsAppClient

        if user.delivery_channel == DeliveryChannel.TELEGRAM:
            if not user.telegram_chat_id:
                logger.error(f"User {user.id} has no Telegram chat ID")
                return False
            bot = TelegramBot()
            return await bot.send_briefing(user.telegram_chat_id, briefing)

        elif user.delivery_channel == DeliveryChannel.WHATSAPP:
            if not user.whatsapp_phone:
                logger.error(f"User {user.id} has no WhatsApp phone")
                return False
            if not user.is_pro():
                logger.warning(f"User {user.id} using WhatsApp without Pro subscription")
                return False
            client = WhatsAppClient()
            return await client.send_briefing(user.whatsapp_phone, briefing)

        return False

    async def send_message(self, user: User, message: str) -> bool:
        """Send a simple message to the user."""
        from app.services.messaging.telegram import TelegramBot
        from app.services.messaging.whatsapp import WhatsAppClient

        if user.delivery_channel == DeliveryChannel.TELEGRAM:
            if not user.telegram_chat_id:
                return False
            bot = TelegramBot()
            return await bot.send_message(user.telegram_chat_id, message)

        elif user.delivery_channel == DeliveryChannel.WHATSAPP:
            if not user.whatsapp_phone or not user.is_pro():
                return False
            client = WhatsAppClient()
            return await client.send_message(user.whatsapp_phone, message)

        return False

    async def send_live_alert(self, user: User, alert: LiveAlertOutput) -> bool:
        """Send a live mode alert to the user."""
        if not alert.should_alert:
            return True  # No alert needed

        # Format alert message
        urgency_emoji = {"low": "ℹ️", "normal": "📣", "high": "🚨"}.get(alert.urgency, "📣")
        message = f"{urgency_emoji} {alert.message}"
        if alert.action_suggestion:
            message += f"\n\n💡 {alert.action_suggestion}"

        return await self.send_message(user, message)
