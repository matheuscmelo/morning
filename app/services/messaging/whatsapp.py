"""
WhatsApp Business API integration.

Pro feature for sending briefings and alerts via WhatsApp.
"""

from typing import Optional, Dict, Any, List
import httpx
import logging

from app.core.config import settings
from app.services.ai.schemas import BriefingOutput

logger = logging.getLogger(__name__)


class WhatsAppClient:
    """WhatsApp Business API client."""

    def __init__(self):
        self.api_url = settings.WHATSAPP_API_URL
        self.phone_number_id = settings.WHATSAPP_PHONE_NUMBER_ID
        self.access_token = settings.WHATSAPP_ACCESS_TOKEN

    async def send_message(self, to_phone: str, text: str) -> bool:
        """Send a text message via WhatsApp."""
        if not self.phone_number_id or not self.access_token:
            logger.error("WhatsApp API not configured")
            return False

        try:
            # Clean phone number (remove non-digits, ensure country code)
            clean_phone = "".join(filter(str.isdigit, to_phone))
            if not clean_phone.startswith("1") and len(clean_phone) == 10:
                clean_phone = "1" + clean_phone  # Assume US if no country code

            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"{self.api_url}/{self.phone_number_id}/messages",
                    headers={
                        "Authorization": f"Bearer {self.access_token}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "messaging_product": "whatsapp",
                        "recipient_type": "individual",
                        "to": clean_phone,
                        "type": "text",
                        "text": {"body": text},
                    },
                    timeout=30.0,
                )
                response.raise_for_status()
                return True
        except Exception as e:
            logger.error(f"Failed to send WhatsApp message: {e}")
            return False

    async def send_briefing(self, to_phone: str, briefing: BriefingOutput) -> bool:
        """Send a formatted briefing via WhatsApp."""
        # WhatsApp has a 4096 character limit for text messages
        # Format briefing as plain text (WhatsApp supports limited formatting)

        lines = []

        # Greeting and summary
        lines.append(f"*{briefing.greeting}*")
        lines.append("")
        lines.append(f"📋 {briefing.summary}")
        lines.append("")

        # Sections
        for section in briefing.sections:
            lines.append(f"{section.emoji} *{section.title}*")

            for item in section.items[:5]:
                priority_emoji = {
                    "critical": "🔴",
                    "high": "🟠",
                    "medium": "🟡",
                    "low": "🟢"
                }.get(item.priority, "⚪")

                lines.append(f"  {priority_emoji} {item.title}")
                if item.summary:
                    lines.append(f"      _{item.summary[:80]}_")
                if item.due_time:
                    lines.append(f"      ⏰ {item.due_time}")

            if section.insights:
                lines.append(f"  💡 _{section.insights}_")
            lines.append("")

        # Warnings
        if briefing.warnings:
            lines.append("⚠️ *Alerts:*")
            for warning in briefing.warnings:
                lines.append(f"  • {warning}")
            lines.append("")

        # Stats
        if briefing.meeting_count > 0 or briefing.action_items_count > 0:
            stats = []
            if briefing.meeting_count > 0:
                stats.append(f"📅 {briefing.meeting_count} meetings")
            if briefing.action_items_count > 0:
                stats.append(f"✅ {briefing.action_items_count} action items")
            lines.append(" | ".join(stats))
            lines.append("")

        # Closing
        lines.append(f"_{briefing.closing}_")

        message = "\n".join(lines)

        # Truncate if too long
        if len(message) > 4000:
            message = message[:3950] + "\n\n...truncated"

        return await self.send_message(to_phone, message)

    async def send_template(
        self,
        to_phone: str,
        template_name: str,
        language_code: str = "en",
        components: Optional[List[Dict]] = None
    ) -> bool:
        """
        Send a template message via WhatsApp.

        Template messages can be sent without a 24-hour window.
        Useful for re-engagement.
        """
        if not self.phone_number_id or not self.access_token:
            logger.error("WhatsApp API not configured")
            return False

        try:
            clean_phone = "".join(filter(str.isdigit, to_phone))
            if not clean_phone.startswith("1") and len(clean_phone) == 10:
                clean_phone = "1" + clean_phone

            payload = {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": clean_phone,
                "type": "template",
                "template": {
                    "name": template_name,
                    "language": {"code": language_code},
                },
            }

            if components:
                payload["template"]["components"] = components

            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"{self.api_url}/{self.phone_number_id}/messages",
                    headers={
                        "Authorization": f"Bearer {self.access_token}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=30.0,
                )
                response.raise_for_status()
                return True
        except Exception as e:
            logger.error(f"Failed to send WhatsApp template: {e}")
            return False

    async def verify_webhook(self, mode: str, token: str, challenge: str) -> Optional[str]:
        """
        Verify webhook subscription from WhatsApp.

        Returns the challenge string if valid, None otherwise.
        """
        # The verify token should be set in your Meta developer dashboard
        expected_token = settings.SECRET_KEY  # Or a dedicated webhook verify token

        if mode == "subscribe" and token == expected_token:
            return challenge
        return None

    def parse_webhook_message(self, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Parse an incoming webhook message.

        Returns a dict with sender, message_type, text, etc.
        """
        try:
            entry = data.get("entry", [{}])[0]
            changes = entry.get("changes", [{}])[0]
            value = changes.get("value", {})
            messages = value.get("messages", [])

            if not messages:
                return None

            message = messages[0]
            sender = message.get("from")
            message_type = message.get("type")

            result = {
                "sender": sender,
                "message_type": message_type,
                "timestamp": message.get("timestamp"),
            }

            if message_type == "text":
                result["text"] = message.get("text", {}).get("body")
            elif message_type == "button":
                result["text"] = message.get("button", {}).get("text")
                result["payload"] = message.get("button", {}).get("payload")
            elif message_type == "interactive":
                interactive = message.get("interactive", {})
                if interactive.get("type") == "button_reply":
                    result["text"] = interactive.get("button_reply", {}).get("title")
                    result["payload"] = interactive.get("button_reply", {}).get("id")
                elif interactive.get("type") == "list_reply":
                    result["text"] = interactive.get("list_reply", {}).get("title")
                    result["payload"] = interactive.get("list_reply", {}).get("id")

            return result

        except Exception as e:
            logger.error(f"Failed to parse WhatsApp webhook: {e}")
            return None


# Singleton instance
whatsapp_client = WhatsAppClient()
