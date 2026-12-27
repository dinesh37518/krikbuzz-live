"""Top-level API routers aggregating public and versioned route modules."""

from fastapi import APIRouter

from app.api.auth import router as auth_router
from app.api.engagement import router as engagement_router
from app.api.global_cricket import router as global_cricket_router
from app.api.health import public_health_router, router as health_router
from app.api.matches import router as matches_router
from app.api.platform import router as platform_router

public_api_router = APIRouter()
public_api_router.include_router(public_health_router, tags=["health"])
public_api_router.include_router(auth_router)
public_api_router.include_router(matches_router, tags=["matches"])
public_api_router.include_router(engagement_router)
public_api_router.include_router(global_cricket_router)
public_api_router.include_router(platform_router)

api_router = APIRouter()
api_router.include_router(health_router, tags=["health"])
