"""Health and readiness endpoints reporting honest service connectivity status."""

from typing import Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel

from app.core.config import get_settings
from app.core.redis import RedisStatus, redis_manager
from app.db.session import DatabaseStatus, database_manager

router = APIRouter()
public_health_router = APIRouter()


class BasicHealthResponse(BaseModel):
    """Minimal liveness payload for GET /api/health."""

    status: Literal["ok"]


class ReadinessResponse(BaseModel):
    """Readiness payload reflecting live database connectivity without leaking details."""

    status: Literal["ready", "not_ready"]
    database: DatabaseStatus
    redis: RedisStatus


class HealthResponse(BaseModel):
    """Response payload for GET /api/v1/health."""

    status: Literal["ok"]
    service: str
    environment: str
    database: DatabaseStatus
    redis: RedisStatus


def _resolve_database_status() -> DatabaseStatus:
    settings = get_settings()
    if not settings.is_database_configured:
        return "not_configured"
    if database_manager.status == "not_configured":
        return "configured_unverified"
    return database_manager.status


def _resolve_redis_status() -> RedisStatus:
    settings = get_settings()
    if not settings.is_redis_configured:
        return "not_configured"
    if redis_manager.status == "not_configured":
        return "configured_unverified"
    return redis_manager.status


@public_health_router.get("/health", response_model=BasicHealthResponse)
def basic_health_check() -> BasicHealthResponse:
    """Return lightweight API liveness response."""
    return BasicHealthResponse(status="ok")


@public_health_router.get("/health/ready", response_model=ReadinessResponse)
def readiness_check(response: Response) -> ReadinessResponse:
    """Verify PostgreSQL connectivity for service readiness without exposing secrets."""
    settings = get_settings()
    if settings.is_database_configured:
        if database_manager.engine is None:
            database_manager.initialize(settings)
        else:
            database_manager.ping()

    db_status = _resolve_database_status()
    redis_status = _resolve_redis_status()
    if db_status == "connected":
        return ReadinessResponse(status="ready", database=db_status, redis=redis_status)

    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(status="not_ready", database=db_status, redis=redis_status)


@router.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """Return API liveness metadata without claiming unverified connectivity."""
    settings = get_settings()
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        environment=settings.app_env,
        database=_resolve_database_status(),
        redis=_resolve_redis_status(),
    )
