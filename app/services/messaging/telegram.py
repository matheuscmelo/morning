"""
Telegram Bot integration.

Handles both sending messages and receiving commands via webhook.
"""

from typing import Optional, Dict, Any, Callable, Awaitable
import httpx
import logging
from datetime import datetime, timezone

from app.core.config import settings
from app.services.ai.schemas import BriefingOutput

logger = logging.getLogger(__name__)


class TelegramBot:
    """Telegram Bot API client."""

    BASE_URL = "https://api.telegram.org/bot"

    def __init__(self):
        self.token = settings.TELEGRAM_BOT_TOKEN
        self.api_url = f"{self.BASE_URL}{self.token}"

    async def send_message(
        self,
        chat_id: str,
        text: str,
        parse_mode: str = "Markdown",
        reply_markup: Optional[Dict] = None
    ) -> bool:
        """Send a text message."""
        try:
            async with httpx.AsyncClient() as client:
                payload = {
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": parse_mode,
                }
                if reply_markup:
                    payload["reply_markup"] = reply_markup

                response = await client.post(
                    f"{self.api_url}/sendMessage",
                    json=payload,
                    timeout=30.0,
                )
                response.raise_for_status()
                return response.json().get("ok", False)
        except Exception as e:
            logger.error(f"Failed to send Telegram message: {e}")
            return False

    async def send_briefing(self, chat_id: str, briefing: BriefingOutput) -> bool:
        """Send a formatted briefing message."""
        # Format briefing for Telegram (Markdown)
        lines = []

        # Greeting and summary
        lines.append(f"*{briefing.greeting}*")
        lines.append("")
        lines.append(f"📋 {briefing.summary}")
        lines.append("")

        # Sections
        for section in briefing.sections:
            lines.append(f"{section.emoji} *{section.title}*")
            for item in section.items[:5]:  # Limit per section
                priority_emoji = {
                    "critical": "🔴",
                    "high": "🟠",
                    "medium": "🟡",
                    "low": "🟢"
                }.get(item.priority, "⚪")

                title = self._escape_markdown(item.title)
                lines.append(f"  {priority_emoji} {title}")

                if item.summary:
                    summary = self._escape_markdown(item.summary[:80])
                    lines.append(f"      _{summary}_")

                if item.due_time:
                    lines.append(f"      ⏰ {item.due_time}")

            if section.insights:
                insights = self._escape_markdown(section.insights)
                lines.append(f"  💡 _{insights}_")
            lines.append("")

        # Warnings
        if briefing.warnings:
            lines.append("⚠️ *Alerts:*")
            for warning in briefing.warnings:
                warning_text = self._escape_markdown(warning)
                lines.append(f"  • {warning_text}")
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

        # Telegram has a 4096 character limit
        if len(message) > 4000:
            message = message[:3950] + "\n\n_...truncated_"

        return await self.send_message(chat_id, message)

    def _escape_markdown(self, text: str) -> str:
        """Escape special Markdown characters."""
        special_chars = ['_', '*', '[', ']', '(', ')', '~', '`', '>', '#', '+', '-', '=', '|', '{', '}', '.', '!']
        for char in special_chars:
            text = text.replace(char, f"\\{char}")
        return text

    async def set_webhook(self, url: str) -> bool:
        """Set the webhook URL for receiving updates."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"{self.api_url}/setWebhook",
                    json={"url": url},
                    timeout=30.0,
                )
                response.raise_for_status()
                return response.json().get("ok", False)
        except Exception as e:
            logger.error(f"Failed to set Telegram webhook: {e}")
            return False

    async def delete_webhook(self) -> bool:
        """Delete the webhook."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"{self.api_url}/deleteWebhook",
                    timeout=30.0,
                )
                response.raise_for_status()
                return response.json().get("ok", False)
        except Exception as e:
            logger.error(f"Failed to delete Telegram webhook: {e}")
            return False

    async def get_me(self) -> Optional[Dict]:
        """Get bot information."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{self.api_url}/getMe",
                    timeout=30.0,
                )
                response.raise_for_status()
                data = response.json()
                if data.get("ok"):
                    return data.get("result")
        except Exception as e:
            logger.error(f"Failed to get bot info: {e}")
        return None

    async def send_typing_action(self, chat_id: str) -> bool:
        """Send typing indicator."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"{self.api_url}/sendChatAction",
                    json={"chat_id": chat_id, "action": "typing"},
                    timeout=10.0,
                )
                return response.status_code == 200
        except Exception:
            return False

    async def answer_callback_query(
        self,
        callback_query_id: str,
        text: Optional[str] = None,
        show_alert: bool = False
    ) -> bool:
        """Answer a callback query from an inline keyboard."""
        try:
            async with httpx.AsyncClient() as client:
                payload = {"callback_query_id": callback_query_id}
                if text:
                    payload["text"] = text
                payload["show_alert"] = show_alert

                response = await client.post(
                    f"{self.api_url}/answerCallbackQuery",
                    json=payload,
                    timeout=10.0,
                )
                return response.status_code == 200
        except Exception:
            return False


class TelegramCommandHandler:
    """
    Handler for Telegram commands and messages.

    Commands:
    - /start - Begin onboarding
    - /briefing - Get today's briefing
    - /settings - View/change settings
    - /connect - Connect an integration
    - /rules - View/manage rules (Pro)
    - /live - Toggle live mode (Pro)
    - /help - Get help
    """

    def __init__(self):
        self.bot = TelegramBot()
        self.commands: Dict[str, Callable[..., Awaitable[str]]] = {}

    def register_command(self, command: str, handler: Callable[..., Awaitable[str]]):
        """Register a command handler."""
        self.commands[command] = handler

    async def handle_update(self, update: Dict[str, Any]) -> Optional[str]:
        """
        Handle an incoming Telegram update.

        Returns the response message or None.
        """
        # Extract message info
        message = update.get("message", {})
        callback_query = update.get("callback_query")

        if callback_query:
            return await self._handle_callback(callback_query)

        if not message:
            return None

        chat_id = str(message.get("chat", {}).get("id", ""))
        text = message.get("text", "")
        username = message.get("from", {}).get("username")

        if not chat_id or not text:
            return None

        # Parse command
        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            command = parts[0].lower().replace("@", " ").split()[0]  # Remove @botname
            args = parts[1] if len(parts) > 1 else ""

            handler = self.commands.get(command)
            if handler:
                return await handler(chat_id, username, args)
            else:
                return "Unknown command. Try /help for available commands."

        # Regular message - treat as chat
        return await self._handle_chat_message(chat_id, username, text)

    async def _handle_callback(self, callback_query: Dict[str, Any]) -> Optional[str]:
        """Handle inline keyboard callback."""
        query_id = callback_query.get("id")
        data = callback_query.get("data", "")
        chat_id = str(callback_query.get("message", {}).get("chat", {}).get("id", ""))

        # Acknowledge the callback
        await self.bot.answer_callback_query(query_id)

        # Process callback data
        # Format: action:param1:param2
        parts = data.split(":")
        action = parts[0]

        # Route to appropriate handler
        # This would be expanded based on the inline keyboards used
        return None

    async def _handle_chat_message(self, chat_id: str, username: str, text: str) -> str:
        """Handle a regular chat message."""
        # This would use the AI agent to process the message
        # For now, return a placeholder
        return "I received your message. Let me process that..."


# Singleton instance
telegram_bot = TelegramBot()
