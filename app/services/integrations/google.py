from typing import List, Optional
from datetime import datetime, timedelta, timezone
import httpx
from email.utils import parsedate_to_datetime
import base64

from app.services.integrations.base import BaseIntegration
from app.models.snapshot import ItemSource, ItemPriority


class GoogleCalendarIntegration(BaseIntegration):
    """Google Calendar integration."""

    source_type = ItemSource.CALENDAR
    BASE_URL = "https://www.googleapis.com/calendar/v3"

    async def fetch_items(
        self,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None
    ) -> List[dict]:
        """Fetch calendar events."""
        if since is None:
            since = datetime.now(timezone.utc)
        if until is None:
            until = since + timedelta(days=1)

        events = []
        async with httpx.AsyncClient() as client:
            # Get list of calendars
            cal_response = await client.get(
                f"{self.BASE_URL}/users/me/calendarList",
                headers={"Authorization": f"Bearer {self.access_token}"},
            )
            cal_response.raise_for_status()
            calendars = cal_response.json().get("items", [])

            # Fetch events from each calendar
            for calendar in calendars:
                cal_id = calendar["id"]
                events_response = await client.get(
                    f"{self.BASE_URL}/calendars/{cal_id}/events",
                    headers={"Authorization": f"Bearer {self.access_token}"},
                    params={
                        "timeMin": since.isoformat(),
                        "timeMax": until.isoformat(),
                        "singleEvents": "true",
                        "orderBy": "startTime",
                        "maxResults": 50,
                    },
                )
                if events_response.status_code == 200:
                    cal_events = events_response.json().get("items", [])
                    for event in cal_events:
                        event["_calendar_name"] = calendar.get("summary", "Calendar")
                    events.extend(cal_events)

        return events

    def normalize_item(self, raw_item: dict) -> dict:
        """Convert Google Calendar event to normalized format."""
        # Parse start/end times
        start = raw_item.get("start", {})
        end = raw_item.get("end", {})

        start_dt = None
        duration = None

        if "dateTime" in start:
            start_dt = datetime.fromisoformat(start["dateTime"].replace("Z", "+00:00"))
            if "dateTime" in end:
                end_dt = datetime.fromisoformat(end["dateTime"].replace("Z", "+00:00"))
                duration = int((end_dt - start_dt).total_seconds() / 60)
        elif "date" in start:
            # All-day event
            start_dt = datetime.strptime(start["date"], "%Y-%m-%d")
            start_dt = start_dt.replace(tzinfo=timezone.utc)

        # Determine priority
        priority = ItemPriority.MEDIUM
        if raw_item.get("status") == "confirmed":
            attendees = raw_item.get("attendees", [])
            if len(attendees) > 5:
                priority = ItemPriority.HIGH
            if any(a.get("organizer") for a in attendees):
                priority = ItemPriority.HIGH

        # Check for conflicts (would need external context)
        return {
            "source": ItemSource.CALENDAR,
            "source_id": raw_item.get("id", ""),
            "title": raw_item.get("summary", "Untitled Event"),
            "summary": raw_item.get("description", "")[:500] if raw_item.get("description") else None,
            "sender": raw_item.get("organizer", {}).get("email"),
            "recipients": [a.get("email") for a in raw_item.get("attendees", []) if a.get("email")],
            "channel": raw_item.get("_calendar_name"),
            "timestamp": start_dt,
            "due_date": start_dt,
            "duration_minutes": duration,
            "priority": priority,
            "is_actionable": True,
            "action_type": "attend",
            "url": raw_item.get("htmlLink"),
            "metadata": {
                "location": raw_item.get("location"),
                "conference_data": raw_item.get("conferenceData"),
                "status": raw_item.get("status"),
                "recurring": raw_item.get("recurringEventId") is not None,
            },
        }

    async def test_connection(self) -> bool:
        """Test calendar connection."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{self.BASE_URL}/users/me/calendarList",
                    headers={"Authorization": f"Bearer {self.access_token}"},
                    params={"maxResults": 1},
                )
                return response.status_code == 200
        except Exception:
            return False


class GoogleMailIntegration(BaseIntegration):
    """Google Gmail integration."""

    source_type = ItemSource.EMAIL
    BASE_URL = "https://gmail.googleapis.com/gmail/v1"

    async def fetch_items(
        self,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None
    ) -> List[dict]:
        """Fetch emails from Gmail."""
        if since is None:
            since = datetime.now(timezone.utc) - timedelta(hours=24)

        messages = []
        async with httpx.AsyncClient() as client:
            # Search for messages
            query = f"after:{int(since.timestamp())}"
            if until:
                query += f" before:{int(until.timestamp())}"

            list_response = await client.get(
                f"{self.BASE_URL}/users/me/messages",
                headers={"Authorization": f"Bearer {self.access_token}"},
                params={
                    "q": query,
                    "maxResults": 50,
                },
            )
            list_response.raise_for_status()
            message_refs = list_response.json().get("messages", [])

            # Fetch full message details
            for msg_ref in message_refs[:50]:  # Limit to 50
                msg_response = await client.get(
                    f"{self.BASE_URL}/users/me/messages/{msg_ref['id']}",
                    headers={"Authorization": f"Bearer {self.access_token}"},
                    params={"format": "metadata", "metadataHeaders": ["From", "To", "Subject", "Date"]},
                )
                if msg_response.status_code == 200:
                    messages.append(msg_response.json())

        return messages

    def normalize_item(self, raw_item: dict) -> dict:
        """Convert Gmail message to normalized format."""
        headers = {h["name"]: h["value"] for h in raw_item.get("payload", {}).get("headers", [])}

        # Parse date
        date_str = headers.get("Date", "")
        timestamp = None
        try:
            timestamp = parsedate_to_datetime(date_str)
        except Exception:
            pass

        # Determine priority based on labels
        labels = raw_item.get("labelIds", [])
        priority = ItemPriority.MEDIUM
        if "IMPORTANT" in labels:
            priority = ItemPriority.HIGH
        if "STARRED" in labels:
            priority = ItemPriority.HIGH
        if "CATEGORY_PROMOTIONS" in labels or "CATEGORY_SOCIAL" in labels:
            priority = ItemPriority.LOW

        # Extract snippet as summary
        snippet = raw_item.get("snippet", "")

        return {
            "source": ItemSource.EMAIL,
            "source_id": raw_item.get("id", ""),
            "title": headers.get("Subject", "No Subject"),
            "summary": snippet[:500] if snippet else None,
            "sender": headers.get("From"),
            "recipients": [headers.get("To")] if headers.get("To") else [],
            "channel": "inbox",
            "timestamp": timestamp,
            "priority": priority,
            "is_actionable": "UNREAD" in labels,
            "action_type": "respond" if "UNREAD" in labels else None,
            "url": f"https://mail.google.com/mail/u/0/#inbox/{raw_item.get('id')}",
            "metadata": {
                "labels": labels,
                "thread_id": raw_item.get("threadId"),
                "is_unread": "UNREAD" in labels,
            },
        }

    async def test_connection(self) -> bool:
        """Test Gmail connection."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{self.BASE_URL}/users/me/profile",
                    headers={"Authorization": f"Bearer {self.access_token}"},
                )
                return response.status_code == 200
        except Exception:
            return False


class GoogleDriveIntegration(BaseIntegration):
    """Google Drive integration."""

    source_type = ItemSource.DRIVE
    BASE_URL = "https://www.googleapis.com/drive/v3"

    async def fetch_items(
        self,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None
    ) -> List[dict]:
        """Fetch recent/shared/modified files from Google Drive."""
        if since is None:
            since = datetime.now(timezone.utc) - timedelta(hours=24)

        files = []
        async with httpx.AsyncClient() as client:
            # Fetch recently modified files
            query = f"modifiedTime > '{since.isoformat()}'"

            response = await client.get(
                f"{self.BASE_URL}/files",
                headers={"Authorization": f"Bearer {self.access_token}"},
                params={
                    "q": query,
                    "orderBy": "modifiedTime desc",
                    "pageSize": 50,
                    "fields": "files(id,name,mimeType,modifiedTime,owners,shared,webViewLink,sharingUser,lastModifyingUser)",
                },
            )
            response.raise_for_status()
            files = response.json().get("files", [])

        return files

    def normalize_item(self, raw_item: dict) -> dict:
        """Convert Drive file to normalized format."""
        # Parse modified time
        modified_time = None
        if raw_item.get("modifiedTime"):
            modified_time = datetime.fromisoformat(
                raw_item["modifiedTime"].replace("Z", "+00:00")
            )

        # Determine priority - shared files or recently commented are higher priority
        priority = ItemPriority.LOW
        if raw_item.get("shared"):
            priority = ItemPriority.MEDIUM
        if raw_item.get("sharingUser"):
            priority = ItemPriority.HIGH  # Someone shared with you

        # Get last modifier
        last_modifier = raw_item.get("lastModifyingUser", {})
        modifier_name = last_modifier.get("displayName") or last_modifier.get("emailAddress")

        # Owners
        owners = raw_item.get("owners", [])
        owner_emails = [o.get("emailAddress") for o in owners if o.get("emailAddress")]

        # Determine action type based on mime type
        mime_type = raw_item.get("mimeType", "")
        action_type = "review"
        if "document" in mime_type or "spreadsheet" in mime_type or "presentation" in mime_type:
            action_type = "review"

        return {
            "source": ItemSource.DRIVE,
            "source_id": raw_item.get("id", ""),
            "title": raw_item.get("name", "Untitled"),
            "summary": f"Modified by {modifier_name}" if modifier_name else "File updated",
            "sender": modifier_name,
            "recipients": owner_emails,
            "channel": "Google Drive",
            "timestamp": modified_time,
            "priority": priority,
            "is_actionable": raw_item.get("shared", False),
            "action_type": action_type,
            "url": raw_item.get("webViewLink"),
            "metadata": {
                "mime_type": mime_type,
                "shared": raw_item.get("shared"),
                "sharing_user": raw_item.get("sharingUser"),
            },
        }

    async def test_connection(self) -> bool:
        """Test Drive connection."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{self.BASE_URL}/about",
                    headers={"Authorization": f"Bearer {self.access_token}"},
                    params={"fields": "user"},
                )
                return response.status_code == 200
        except Exception:
            return False


class GoogleIntegration:
    """
    Unified Google integration that combines Calendar, Gmail, and Drive.

    Uses a single OAuth token for all three services.
    """

    def __init__(self, access_token: str):
        self.access_token = access_token
        self.calendar = GoogleCalendarIntegration(access_token)
        self.mail = GoogleMailIntegration(access_token)
        self.drive = GoogleDriveIntegration(access_token)

    async def fetch_all_items(
        self,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None
    ) -> List[dict]:
        """Fetch items from all Google services."""
        items = []

        # Fetch from each service
        calendar_items = await self.calendar.fetch_items(since, until)
        for item in calendar_items:
            items.append(self.calendar.normalize_item(item))

        mail_items = await self.mail.fetch_items(since, until)
        for item in mail_items:
            items.append(self.mail.normalize_item(item))

        drive_items = await self.drive.fetch_items(since, until)
        for item in drive_items:
            items.append(self.drive.normalize_item(item))

        return items

    async def test_connection(self) -> dict:
        """Test connection to all Google services."""
        return {
            "calendar": await self.calendar.test_connection(),
            "mail": await self.mail.test_connection(),
            "drive": await self.drive.test_connection(),
        }
