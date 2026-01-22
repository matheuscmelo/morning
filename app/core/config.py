from pydantic_settings import BaseSettings
from typing import Optional
from functools import lru_cache


class Settings(BaseSettings):
    # App
    APP_NAME: str = "Morning Tea"
    DEBUG: bool = False
    SECRET_KEY: str = "change-me-in-production"

    # Database
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/morning_tea"

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"

    # OAuth - Google
    GOOGLE_CLIENT_ID: Optional[str] = None
    GOOGLE_CLIENT_SECRET: Optional[str] = None
    GOOGLE_REDIRECT_URI: str = "http://localhost:8000/api/v1/oauth/google/callback"

    # OAuth - Slack
    SLACK_CLIENT_ID: Optional[str] = None
    SLACK_CLIENT_SECRET: Optional[str] = None
    SLACK_REDIRECT_URI: str = "http://localhost:8000/api/v1/oauth/slack/callback"

    # OAuth - Jira
    JIRA_CLIENT_ID: Optional[str] = None
    JIRA_CLIENT_SECRET: Optional[str] = None
    JIRA_REDIRECT_URI: str = "http://localhost:8000/api/v1/oauth/jira/callback"

    # Telegram
    TELEGRAM_BOT_TOKEN: Optional[str] = None
    TELEGRAM_WEBHOOK_URL: Optional[str] = None

    # WhatsApp Business API
    WHATSAPP_API_URL: str = "https://graph.facebook.com/v18.0"
    WHATSAPP_PHONE_NUMBER_ID: Optional[str] = None
    WHATSAPP_ACCESS_TOKEN: Optional[str] = None

    # LLM Provider (provider-agnostic)
    LLM_PROVIDER: str = "openai"  # openai, anthropic, etc.
    LLM_API_KEY: Optional[str] = None
    LLM_MODEL: str = "gpt-4.1-nano"

    # Scheduling
    DEFAULT_BRIEFING_HOUR: int = 7
    DEFAULT_BRIEFING_MINUTE: int = 0
    DEFAULT_TIMEZONE: str = "UTC"

    # Limits
    FREE_MAX_INTEGRATIONS: int = 2
    PRO_PRICE_MONTHLY: float = 6.99

    # Live Mode
    LIVE_MODE_COOLDOWN_SECONDS: int = 1800  # 30 minutes
    QUIET_HOURS_START: int = 22  # 10 PM
    QUIET_HOURS_END: int = 7    # 7 AM

    class Config:
        env_file = ".env"
        case_sensitive = True


@lru_cache()
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
