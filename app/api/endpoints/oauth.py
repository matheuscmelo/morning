"""
OAuth callback endpoints for integrations.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from datetime import datetime, timedelta, timezone
import secrets

from app.core.database import get_db
from app.core.redis import redis_service
from app.models.user import User
from app.models.integration import Integration, IntegrationType, IntegrationStatus, OAuthToken
from app.models.events import EventLog, EventType
from app.services.integrations.oauth import oauth_service, OAuthService

router = APIRouter(prefix="/oauth", tags=["oauth"])


# State storage for OAuth flows (use Redis in production)
oauth_states = {}


@router.get("/google/authorize")
async def google_authorize(
    user_id: int,
    db: AsyncSession = Depends(get_db)
):
    """
    Initiate Google OAuth flow.

    Single connection grants access to Calendar, Gmail, and Drive.
    """
    # Verify user exists
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Generate state
    state = secrets.token_urlsafe(32)

    # Store state -> user mapping
    await redis_service.set_json(
        f"oauth_state:{state}",
        {"user_id": user_id},
        ttl_seconds=600
    )

    # Generate auth URL with all Google scopes
    auth_url = oauth_service.get_google_auth_url(oauth_service.GOOGLE_SCOPES, state)
    return RedirectResponse(url=auth_url)


@router.get("/google/callback")
async def google_callback(
    code: str = Query(...),
    state: str = Query(...),
    db: AsyncSession = Depends(get_db)
):
    """Handle Google OAuth callback."""
    # Verify state
    state_data = await redis_service.get_json(f"oauth_state:{state}")
    if not state_data:
        return HTMLResponse(content="<h1>Invalid or expired OAuth state</h1>", status_code=400)

    user_id = state_data["user_id"]

    try:
        # Exchange code for tokens
        tokens = await oauth_service.exchange_google_code(code)

        # Store tokens
        expires_at = None
        if "expires_in" in tokens:
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=tokens["expires_in"])

        # Check for existing token
        result = await db.execute(
            select(OAuthToken).where(
                OAuthToken.user_id == user_id,
                OAuthToken.provider == "google"
            )
        )
        token = result.scalar_one_or_none()

        if token:
            token.access_token = tokens["access_token"]
            token.refresh_token = tokens.get("refresh_token", token.refresh_token)
            token.expires_at = expires_at
            token.scope = tokens.get("scope")
        else:
            token = OAuthToken(
                user_id=user_id,
                provider="google",
                access_token=tokens["access_token"],
                refresh_token=tokens.get("refresh_token"),
                expires_at=expires_at,
                scope=tokens.get("scope"),
            )
            db.add(token)

        # Create single Google integration (Calendar + Gmail + Drive)
        await _create_or_update_integration(
            db, user_id, IntegrationType.GOOGLE, "Google (Calendar, Gmail, Drive)"
        )

        # Log event
        event = EventLog(
            user_id=user_id,
            event_type=EventType.INTEGRATION_CONNECTED,
            source="oauth",
            data={"provider": "google", "services": ["calendar", "gmail", "drive"]},
        )
        db.add(event)

        await db.commit()

        return HTMLResponse(content="""
            <h1>Google Connected!</h1>
            <p>Calendar, Gmail, and Drive are now linked.</p>
            <p>You can close this window and return to Telegram.</p>
            <script>window.close();</script>
        """)

    except Exception as e:
        return HTMLResponse(content=f"<h1>OAuth Error</h1><p>{str(e)}</p>", status_code=400)


@router.get("/slack/authorize")
async def slack_authorize(user_id: int, db: AsyncSession = Depends(get_db)):
    """Initiate Slack OAuth flow."""
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    state = secrets.token_urlsafe(32)
    await redis_service.set_json(
        f"oauth_state:{state}",
        {"user_id": user_id},
        ttl_seconds=600
    )

    auth_url = oauth_service.get_slack_auth_url(state)
    return RedirectResponse(url=auth_url)


@router.get("/slack/callback")
async def slack_callback(
    code: str = Query(...),
    state: str = Query(...),
    db: AsyncSession = Depends(get_db)
):
    """Handle Slack OAuth callback."""
    state_data = await redis_service.get_json(f"oauth_state:{state}")
    if not state_data:
        return HTMLResponse(content="<h1>Invalid or expired OAuth state</h1>", status_code=400)

    user_id = state_data["user_id"]

    try:
        tokens = await oauth_service.exchange_slack_code(code)

        if not tokens.get("ok"):
            raise Exception(tokens.get("error", "Unknown error"))

        # Slack returns authed_user with token
        authed_user = tokens.get("authed_user", {})
        access_token = authed_user.get("access_token")
        slack_user_id = authed_user.get("id")
        team = tokens.get("team", {})

        # Store token
        result = await db.execute(
            select(OAuthToken).where(
                OAuthToken.user_id == user_id,
                OAuthToken.provider == "slack"
            )
        )
        token = result.scalar_one_or_none()

        if token:
            token.access_token = access_token
            token.scope = authed_user.get("scope")
        else:
            token = OAuthToken(
                user_id=user_id,
                provider="slack",
                access_token=access_token,
                scope=authed_user.get("scope"),
            )
            db.add(token)

        # Create integration
        await _create_or_update_integration(
            db, user_id, IntegrationType.SLACK, team.get("name", "Slack"),
            external_id=team.get("id"),
            config={"user_id": slack_user_id, "team_id": team.get("id")}
        )

        event = EventLog(
            user_id=user_id,
            event_type=EventType.INTEGRATION_CONNECTED,
            source="oauth",
            data={"provider": "slack", "team": team.get("name")},
        )
        db.add(event)

        await db.commit()

        return HTMLResponse(content="""
            <h1>Slack Connected!</h1>
            <p>You can close this window and return to the app.</p>
        """)

    except Exception as e:
        return HTMLResponse(content=f"<h1>OAuth Error</h1><p>{str(e)}</p>", status_code=400)


@router.get("/jira/authorize")
async def jira_authorize(user_id: int, db: AsyncSession = Depends(get_db)):
    """Initiate Jira OAuth flow."""
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    state = secrets.token_urlsafe(32)
    await redis_service.set_json(
        f"oauth_state:{state}",
        {"user_id": user_id},
        ttl_seconds=600
    )

    auth_url = oauth_service.get_jira_auth_url(state)
    return RedirectResponse(url=auth_url)


@router.get("/jira/callback")
async def jira_callback(
    code: str = Query(...),
    state: str = Query(...),
    db: AsyncSession = Depends(get_db)
):
    """Handle Jira OAuth callback."""
    state_data = await redis_service.get_json(f"oauth_state:{state}")
    if not state_data:
        return HTMLResponse(content="<h1>Invalid or expired OAuth state</h1>", status_code=400)

    user_id = state_data["user_id"]

    try:
        tokens = await oauth_service.exchange_jira_code(code)

        expires_at = None
        if "expires_in" in tokens:
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=tokens["expires_in"])

        # Store token
        result = await db.execute(
            select(OAuthToken).where(
                OAuthToken.user_id == user_id,
                OAuthToken.provider == "jira"
            )
        )
        token = result.scalar_one_or_none()

        if token:
            token.access_token = tokens["access_token"]
            token.refresh_token = tokens.get("refresh_token", token.refresh_token)
            token.expires_at = expires_at
        else:
            token = OAuthToken(
                user_id=user_id,
                provider="jira",
                access_token=tokens["access_token"],
                refresh_token=tokens.get("refresh_token"),
                expires_at=expires_at,
            )
            db.add(token)

        # Get cloud ID
        import httpx
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                "https://api.atlassian.com/oauth/token/accessible-resources",
                headers={"Authorization": f"Bearer {tokens['access_token']}"},
            )
            resources = resp.json()
            if resources:
                cloud_id = resources[0]["id"]
                cloud_name = resources[0].get("name", "Jira")

                await _create_or_update_integration(
                    db, user_id, IntegrationType.JIRA, cloud_name,
                    external_id=cloud_id,
                    config={"cloud_id": cloud_id}
                )

        event = EventLog(
            user_id=user_id,
            event_type=EventType.INTEGRATION_CONNECTED,
            source="oauth",
            data={"provider": "jira"},
        )
        db.add(event)

        await db.commit()

        return HTMLResponse(content="""
            <h1>Jira Connected!</h1>
            <p>You can close this window and return to the app.</p>
        """)

    except Exception as e:
        return HTMLResponse(content=f"<h1>OAuth Error</h1><p>{str(e)}</p>", status_code=400)


async def _create_or_update_integration(
    db: AsyncSession,
    user_id: int,
    int_type: IntegrationType,
    name: str,
    external_id: str = None,
    config: dict = None
):
    """Create or update an integration."""
    result = await db.execute(
        select(Integration).where(
            Integration.user_id == user_id,
            Integration.type == int_type
        )
    )
    integration = result.scalar_one_or_none()

    if integration:
        integration.status = IntegrationStatus.ACTIVE
        integration.external_name = name
        if external_id:
            integration.external_id = external_id
        if config:
            integration.config = config
        integration.last_error = None
    else:
        integration = Integration(
            user_id=user_id,
            type=int_type,
            status=IntegrationStatus.ACTIVE,
            external_name=name,
            external_id=external_id,
            config=config or {},
        )
        db.add(integration)
