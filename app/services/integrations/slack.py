from typing import List, Optional
from datetime import datetime, timedelta, timezone
import httpx

from app.services.integrations.base import BaseIntegration
from app.models.snapshot import ItemSource, ItemPriority


class SlackIntegration(BaseIntegration):
    """Slack integration."""

    source_type = ItemSource.SLACK
    BASE_URL = "https://slack.com/api"

    def __init__(self, access_token: str, refresh_token: Optional[str] = None, user_id: Optional[str] = None):
        super().__init__(access_token, refresh_token)
        self.slack_user_id = user_id  # The authenticated user's Slack ID

    async def fetch_items(
        self,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None
    ) -> List[dict]:
        """Fetch messages from Slack channels."""
        if since is None:
            since = datetime.now(timezone.utc) - timedelta(hours=24)

        messages = []
        async with httpx.AsyncClient() as client:
            # Get user info if not set
            if not self.slack_user_id:
                auth_response = await client.get(
                    f"{self.BASE_URL}/auth.test",
                    headers={"Authorization": f"Bearer {self.access_token}"},
                )
                if auth_response.status_code == 200:
                    auth_data = auth_response.json()
                    if auth_data.get("ok"):
                        self.slack_user_id = auth_data.get("user_id")

            # Get list of channels
            channels_response = await client.get(
                f"{self.BASE_URL}/conversations.list",
                headers={"Authorization": f"Bearer {self.access_token}"},
                params={"types": "public_channel,private_channel,mpim,im", "limit": 100},
            )
            if channels_response.status_code != 200:
                return messages

            channels_data = channels_response.json()
            if not channels_data.get("ok"):
                return messages

            channels = channels_data.get("channels", [])

            # Fetch recent messages from each channel
            for channel in channels:
                channel_id = channel["id"]
                channel_name = channel.get("name", channel.get("user", "DM"))

                history_response = await client.get(
                    f"{self.BASE_URL}/conversations.history",
                    headers={"Authorization": f"Bearer {self.access_token}"},
                    params={
                        "channel": channel_id,
                        "oldest": str(since.timestamp()),
                        "limit": 20,
                    },
                )
                if history_response.status_code == 200:
                    history_data = history_response.json()
                    if history_data.get("ok"):
                        for msg in history_data.get("messages", []):
                            msg["_channel_id"] = channel_id
                            msg["_channel_name"] = channel_name
                            msg["_is_dm"] = channel.get("is_im", False)
                            messages.append(msg)

        return messages

    def normalize_item(self, raw_item: dict) -> dict:
        """Convert Slack message to normalized format."""
        # Parse timestamp
        ts = raw_item.get("ts", "")
        timestamp = None
        if ts:
            try:
                timestamp = datetime.fromtimestamp(float(ts), tz=timezone.utc)
            except (ValueError, TypeError):
                pass

        # Check if user is mentioned
        text = raw_item.get("text", "")
        is_mentioned = self.slack_user_id and f"<@{self.slack_user_id}>" in text

        # Check for DM
        is_dm = raw_item.get("_is_dm", False)

        # Determine priority
        priority = ItemPriority.LOW
        if is_mentioned:
            priority = ItemPriority.HIGH
        elif is_dm:
            priority = ItemPriority.MEDIUM
        elif raw_item.get("subtype") in ["channel_join", "channel_leave", "bot_message"]:
            priority = ItemPriority.INFORMATIONAL

        # Clean up text (remove user IDs, channel IDs, etc.)
        clean_text = text
        # Could add more text cleaning here

        return {
            "source": ItemSource.SLACK,
            "source_id": raw_item.get("client_msg_id", raw_item.get("ts", "")),
            "title": f"Message in #{raw_item.get('_channel_name', 'channel')}",
            "summary": clean_text[:500] if clean_text else None,
            "body": clean_text,
            "sender": raw_item.get("user"),
            "recipients": [],
            "channel": raw_item.get("_channel_name"),
            "timestamp": timestamp,
            "priority": priority,
            "is_actionable": is_mentioned or is_dm,
            "action_type": "respond" if is_mentioned or is_dm else None,
            "url": None,  # Would need workspace URL to construct
            "metadata": {
                "channel_id": raw_item.get("_channel_id"),
                "thread_ts": raw_item.get("thread_ts"),
                "is_thread_reply": raw_item.get("thread_ts") is not None and raw_item.get("thread_ts") != raw_item.get("ts"),
                "mentioned": is_mentioned,
                "is_dm": is_dm,
                "reactions": raw_item.get("reactions", []),
                "subtype": raw_item.get("subtype"),
            },
        }

    async def test_connection(self) -> bool:
        """Test Slack connection."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{self.BASE_URL}/auth.test",
                    headers={"Authorization": f"Bearer {self.access_token}"},
                )
                if response.status_code == 200:
                    data = response.json()
                    return data.get("ok", False)
                return False
        except Exception:
            return False

    def compute_base_score(self, item: dict) -> float:
        """Slack-specific scoring."""
        score = super().compute_base_score(item)

        # Boost DMs
        if item.get("metadata", {}).get("is_dm"):
            score += 15

        # Boost mentions significantly
        if item.get("metadata", {}).get("mentioned"):
            score += 25

        # Reduce score for thread replies (unless mentioned)
        if item.get("metadata", {}).get("is_thread_reply") and not item.get("metadata", {}).get("mentioned"):
            score -= 10

        # Reduce score for bot messages
        if item.get("metadata", {}).get("subtype") == "bot_message":
            score -= 20

        return min(max(score, 0), 100)
