"""
Morning Tea - AI-powered daily briefing assistant.

Main FastAPI application.
"""

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import logging

from app.core.config import settings
from app.core.database import init_db
from app.core.redis import redis_service
from app.api.endpoints import oauth, telegram, webhooks, health

# Configure logging
logging.basicConfig(
    level=logging.DEBUG if settings.DEBUG else logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager."""
    # Startup
    logger.info("Starting Morning Tea...")

    # Initialize database
    await init_db()
    logger.info("Database initialized")

    # Connect to Redis
    await redis_service.connect()
    logger.info("Redis connected")

    yield

    # Shutdown
    logger.info("Shutting down...")
    await redis_service.disconnect()


# Create FastAPI app
app = FastAPI(
    title=settings.APP_NAME,
    description="AI-powered daily briefing assistant that connects to your work tools",
    version="0.1.0",
    lifespan=lifespan,
)

# CORS middleware (minimal for webhook endpoints)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Restrict in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(health.router)
app.include_router(oauth.router, prefix="/api/v1")
app.include_router(telegram.router, prefix="/api/v1")
app.include_router(webhooks.router, prefix="/api/v1")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        reload=settings.DEBUG,
    )
