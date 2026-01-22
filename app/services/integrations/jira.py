from typing import List, Optional
from datetime import datetime, timedelta, timezone
import httpx

from app.services.integrations.base import BaseIntegration
from app.models.snapshot import ItemSource, ItemPriority


class JiraIntegration(BaseIntegration):
    """Jira integration."""

    source_type = ItemSource.JIRA

    def __init__(self, access_token: str, refresh_token: Optional[str] = None, cloud_id: Optional[str] = None):
        super().__init__(access_token, refresh_token)
        self.cloud_id = cloud_id
        self.base_url = f"https://api.atlassian.com/ex/jira/{cloud_id}/rest/api/3" if cloud_id else None

    async def _get_cloud_id(self) -> Optional[str]:
        """Get the Jira Cloud ID."""
        if self.cloud_id:
            return self.cloud_id

        async with httpx.AsyncClient() as client:
            response = await client.get(
                "https://api.atlassian.com/oauth/token/accessible-resources",
                headers={"Authorization": f"Bearer {self.access_token}"},
            )
            if response.status_code == 200:
                resources = response.json()
                if resources:
                    self.cloud_id = resources[0]["id"]
                    self.base_url = f"https://api.atlassian.com/ex/jira/{self.cloud_id}/rest/api/3"
                    return self.cloud_id
        return None

    async def fetch_items(
        self,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None
    ) -> List[dict]:
        """Fetch Jira issues assigned to or watching by user."""
        if not await self._get_cloud_id():
            return []

        if since is None:
            since = datetime.now(timezone.utc) - timedelta(days=7)

        issues = []
        async with httpx.AsyncClient() as client:
            # JQL to find relevant issues
            jql = f"(assignee = currentUser() OR watcher = currentUser()) AND updated >= -{7}d ORDER BY updated DESC"

            response = await client.get(
                f"{self.base_url}/search",
                headers={
                    "Authorization": f"Bearer {self.access_token}",
                    "Accept": "application/json",
                },
                params={
                    "jql": jql,
                    "maxResults": 50,
                    "fields": "summary,status,priority,assignee,reporter,duedate,updated,created,project,issuetype,description",
                },
            )
            if response.status_code == 200:
                data = response.json()
                issues = data.get("issues", [])

        return issues

    def normalize_item(self, raw_item: dict) -> dict:
        """Convert Jira issue to normalized format."""
        fields = raw_item.get("fields", {})

        # Parse dates
        due_date = None
        if fields.get("duedate"):
            try:
                due_date = datetime.strptime(fields["duedate"], "%Y-%m-%d")
                due_date = due_date.replace(tzinfo=timezone.utc)
            except (ValueError, TypeError):
                pass

        updated = None
        if fields.get("updated"):
            try:
                updated = datetime.fromisoformat(fields["updated"].replace("Z", "+00:00"))
            except (ValueError, TypeError):
                pass

        # Map Jira priority to our priority
        jira_priority = fields.get("priority", {}).get("name", "").lower()
        priority_map = {
            "highest": ItemPriority.CRITICAL,
            "high": ItemPriority.HIGH,
            "medium": ItemPriority.MEDIUM,
            "low": ItemPriority.LOW,
            "lowest": ItemPriority.INFORMATIONAL,
        }
        priority = priority_map.get(jira_priority, ItemPriority.MEDIUM)

        # Boost priority if overdue
        if due_date and due_date < datetime.now(timezone.utc):
            if priority == ItemPriority.MEDIUM:
                priority = ItemPriority.HIGH
            elif priority == ItemPriority.LOW:
                priority = ItemPriority.MEDIUM

        # Get status
        status = fields.get("status", {}).get("name", "Unknown")
        status_category = fields.get("status", {}).get("statusCategory", {}).get("key", "")

        # Determine if actionable
        is_actionable = status_category not in ["done"]

        # Description summary
        description = fields.get("description")
        summary_text = None
        if description and isinstance(description, dict):
            # Jira uses Atlassian Document Format
            content = description.get("content", [])
            text_parts = []
            for block in content[:3]:  # First 3 blocks
                if block.get("type") == "paragraph":
                    for item in block.get("content", []):
                        if item.get("type") == "text":
                            text_parts.append(item.get("text", ""))
            summary_text = " ".join(text_parts)[:500]

        return {
            "source": ItemSource.JIRA,
            "source_id": raw_item.get("key", raw_item.get("id", "")),
            "title": f"[{raw_item.get('key')}] {fields.get('summary', 'Untitled')}",
            "summary": summary_text,
            "sender": fields.get("reporter", {}).get("displayName"),
            "recipients": [fields.get("assignee", {}).get("displayName")] if fields.get("assignee") else [],
            "channel": fields.get("project", {}).get("name"),
            "timestamp": updated,
            "due_date": due_date,
            "priority": priority,
            "is_actionable": is_actionable,
            "action_type": "review" if is_actionable else None,
            "url": f"https://{self.cloud_id}.atlassian.net/browse/{raw_item.get('key')}" if self.cloud_id else None,
            "metadata": {
                "issue_type": fields.get("issuetype", {}).get("name"),
                "status": status,
                "status_category": status_category,
                "project_key": fields.get("project", {}).get("key"),
                "priority_name": fields.get("priority", {}).get("name"),
            },
        }

    async def test_connection(self) -> bool:
        """Test Jira connection."""
        try:
            if not await self._get_cloud_id():
                return False

            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{self.base_url}/myself",
                    headers={"Authorization": f"Bearer {self.access_token}"},
                )
                return response.status_code == 200
        except Exception:
            return False

    def compute_base_score(self, item: dict) -> float:
        """Jira-specific scoring."""
        score = super().compute_base_score(item)

        # Boost based on status
        status_category = item.get("metadata", {}).get("status_category", "")
        if status_category == "indeterminate":  # In Progress
            score += 10
        elif status_category == "new":  # To Do
            score += 5

        return min(max(score, 0), 100)
