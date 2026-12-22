"""Health check endpoint reporting honest service connectivity status."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.config import get_settings
from app.core.redis import RedisStatus, redis_manager

router = APIRouter()


class HealthResponse(BaseModel):
    """Response payload for service health checks."""

    status: Literal["ok"]
    service: str
    environment: str
    database: Literal["not_configured", "configured_unverified"]
    redis: RedisStatus


@router.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """Return API liveness metadata without claiming unverified connectivity."""
    settings = get_settings()
    database_state: Literal["not_configured", "configured_unverified"] = (
        "configured_unverified" if settings.is_database_configured else "not_configured"
    )
    if not settings.is_redis_configured:
        redis_state: RedisStatus = "not_configured"
    elif redis_manager.status == "not_configured":
        redis_state = "configured_unverified"
    else:
        redis_state = redis_manager.status

    return HealthResponse(
        status="ok",
        service=settings.app_name,
        environment=settings.app_env,
        database=database_state,
        redis=redis_state,
    )
