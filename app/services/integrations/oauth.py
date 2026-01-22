from typing import Optional, Tuple
from datetime import datetime, timedelta, timezone
import httpx
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.core.config import settings
from app.models.integration import OAuthToken


class OAuthService:
    """Service for handling OAuth flows with external providers."""

    # OAuth endpoints
    GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
    GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

    SLACK_AUTH_URL = "https://slack.com/oauth/v2/authorize"
    SLACK_TOKEN_URL = "https://slack.com/api/oauth.v2.access"

    JIRA_AUTH_URL = "https://auth.atlassian.com/authorize"
    JIRA_TOKEN_URL = "https://auth.atlassian.com/oauth/token"

    # Scopes - Single Google connection for all services
    GOOGLE_SCOPES = [
        # Calendar
        "https://www.googleapis.com/auth/calendar.readonly",
        "https://www.googleapis.com/auth/calendar.events.readonly",
        # Gmail
        "https://www.googleapis.com/auth/gmail.readonly",
        # Drive
        "https://www.googleapis.com/auth/drive.readonly",
        "https://www.googleapis.com/auth/drive.metadata.readonly",
    ]
    SLACK_SCOPES = [
        "channels:history",
        "channels:read",
        "groups:history",
        "groups:read",
        "im:history",
        "mpim:history",
        "users:read",
    ]
    JIRA_SCOPES = [
        "read:jira-work",
        "read:jira-user",
    ]

    def get_google_auth_url(self, scopes: list, state: str) -> str:
        """Generate Google OAuth authorization URL."""
        scope_str = " ".join(scopes)
        params = {
            "client_id": settings.GOOGLE_CLIENT_ID,
            "redirect_uri": settings.GOOGLE_REDIRECT_URI,
            "response_type": "code",
            "scope": scope_str,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
        query = "&".join(f"{k}={v}" for k, v in params.items())
        return f"{self.GOOGLE_AUTH_URL}?{query}"

    def get_slack_auth_url(self, state: str) -> str:
        """Generate Slack OAuth authorization URL."""
        scope_str = ",".join(self.SLACK_SCOPES)
        params = {
            "client_id": settings.SLACK_CLIENT_ID,
            "redirect_uri": settings.SLACK_REDIRECT_URI,
            "scope": scope_str,
            "state": state,
        }
        query = "&".join(f"{k}={v}" for k, v in params.items())
        return f"{self.SLACK_AUTH_URL}?{query}"

    def get_jira_auth_url(self, state: str) -> str:
        """Generate Jira OAuth authorization URL."""
        scope_str = " ".join(self.JIRA_SCOPES)
        params = {
            "audience": "api.atlassian.com",
            "client_id": settings.JIRA_CLIENT_ID,
            "redirect_uri": settings.JIRA_REDIRECT_URI,
            "response_type": "code",
            "scope": scope_str,
            "state": state,
            "prompt": "consent",
        }
        query = "&".join(f"{k}={v}" for k, v in params.items())
        return f"{self.JIRA_AUTH_URL}?{query}"

    async def exchange_google_code(self, code: str) -> dict:
        """Exchange Google authorization code for tokens."""
        async with httpx.AsyncClient() as client:
            response = await client.post(
                self.GOOGLE_TOKEN_URL,
                data={
                    "client_id": settings.GOOGLE_CLIENT_ID,
                    "client_secret": settings.GOOGLE_CLIENT_SECRET,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": settings.GOOGLE_REDIRECT_URI,
                },
            )
            response.raise_for_status()
            return response.json()

    async def exchange_slack_code(self, code: str) -> dict:
        """Exchange Slack authorization code for tokens."""
        async with httpx.AsyncClient() as client:
            response = await client.post(
                self.SLACK_TOKEN_URL,
                data={
                    "client_id": settings.SLACK_CLIENT_ID,
                    "client_secret": settings.SLACK_CLIENT_SECRET,
                    "code": code,
                    "redirect_uri": settings.SLACK_REDIRECT_URI,
                },
            )
            response.raise_for_status()
            return response.json()

    async def exchange_jira_code(self, code: str) -> dict:
        """Exchange Jira authorization code for tokens."""
        async with httpx.AsyncClient() as client:
            response = await client.post(
                self.JIRA_TOKEN_URL,
                json={
                    "grant_type": "authorization_code",
                    "client_id": settings.JIRA_CLIENT_ID,
                    "client_secret": settings.JIRA_CLIENT_SECRET,
                    "code": code,
                    "redirect_uri": settings.JIRA_REDIRECT_URI,
                },
                headers={"Content-Type": "application/json"},
            )
            response.raise_for_status()
            return response.json()

    async def refresh_google_token(self, refresh_token: str) -> dict:
        """Refresh Google access token."""
        async with httpx.AsyncClient() as client:
            response = await client.post(
                self.GOOGLE_TOKEN_URL,
                data={
                    "client_id": settings.GOOGLE_CLIENT_ID,
                    "client_secret": settings.GOOGLE_CLIENT_SECRET,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            response.raise_for_status()
            return response.json()

    async def refresh_jira_token(self, refresh_token: str) -> dict:
        """Refresh Jira access token."""
        async with httpx.AsyncClient() as client:
            response = await client.post(
                self.JIRA_TOKEN_URL,
                json={
                    "grant_type": "refresh_token",
                    "client_id": settings.JIRA_CLIENT_ID,
                    "client_secret": settings.JIRA_CLIENT_SECRET,
                    "refresh_token": refresh_token,
                },
                headers={"Content-Type": "application/json"},
            )
            response.raise_for_status()
            return response.json()

    async def get_valid_token(
        self,
        db: AsyncSession,
        user_id: int,
        provider: str
    ) -> Optional[str]:
        """
        Get a valid access token, refreshing if necessary.

        Returns None if no token exists or refresh fails.
        """
        result = await db.execute(
            select(OAuthToken).where(
                OAuthToken.user_id == user_id,
                OAuthToken.provider == provider
            )
        )
        token = result.scalar_one_or_none()

        if not token:
            return None

        # Check if token needs refresh
        if token.is_expired():
            if not token.refresh_token:
                return None

            try:
                if provider == "google":
                    new_tokens = await self.refresh_google_token(token.refresh_token)
                elif provider == "jira":
                    new_tokens = await self.refresh_jira_token(token.refresh_token)
                else:
                    # Slack tokens don't expire in the same way
                    return token.access_token

                # Update token in database
                token.access_token = new_tokens["access_token"]
                if "refresh_token" in new_tokens:
                    token.refresh_token = new_tokens["refresh_token"]
                if "expires_in" in new_tokens:
                    token.expires_at = datetime.now(timezone.utc) + timedelta(
                        seconds=new_tokens["expires_in"]
                    )
                await db.commit()

            except Exception:
                return None

        return token.access_token


oauth_service = OAuthService()
