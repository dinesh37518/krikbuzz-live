"""FastAPI application entry point for Krikbuzz Live."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError

from app.api.router import api_router, public_api_router
from app.core.config import get_settings
from app.core.redis import redis_manager
from app.db.session import DatabaseUnavailableError, database_manager
from app.services.cricket_data import cricket_data_sync_service
from app.websocket.hub import live_event_hub
from app.websocket.ws import router as ws_router
from app.workers.commentary import commentary_worker
from app.workers.simulator import demo_simulator_worker

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize optional DB/Redis/WS hub/AI commentary/simulator and close cleanly."""
    settings = get_settings()
    settings.validate_production_redis()
    live_event_hub.configure(
        max_connections=settings.ws_max_connections,
        client_queue_size=settings.ws_client_queue_size,
    )
    db_ready = database_manager.initialize(settings)
    await redis_manager.connect(settings)
    await live_event_hub.start()
    if settings.commentary_enabled and db_ready:
        await commentary_worker.start(settings)
    if settings.simulator_enabled and db_ready:
        await demo_simulator_worker.start(settings)
    elif settings.simulator_enabled:
        logger.warning("Database unavailable at startup; demo simulator was not started.")
    if db_ready:
        try:
            await asyncio.to_thread(cricket_data_sync_service.restore_from_database, settings)
        except (DatabaseUnavailableError, SQLAlchemyError, OSError) as exc:
            cricket_data_sync_service.mark_database_unavailable(
                settings,
                reason=type(exc).__name__,
            )
    elif settings.is_database_configured:
        cricket_data_sync_service.mark_database_unavailable(settings)
    await cricket_data_sync_service.start(settings)
    try:
        yield
    finally:
        for step_name, coro in (
            ("cricket_data_sync_service", cricket_data_sync_service.stop()),
            ("demo_simulator_worker", demo_simulator_worker.stop()),
            ("commentary_worker", commentary_worker.stop()),
            ("live_event_hub", live_event_hub.stop()),
            ("redis_manager", redis_manager.close()),
        ):
            try:
                await coro
            except Exception as exc:
                logger.warning("Shutdown error in %s: %s", step_name, type(exc).__name__)
        database_manager.dispose()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    settings = get_settings()
    origins = settings.cors_origins_list
    allow_credentials = "*" not in origins

    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="Real-time cricket match centre API with planned AI-powered features.",
        lifespan=lifespan,
    )

    @application.exception_handler(DatabaseUnavailableError)
    async def handle_database_unavailable(
        _request: Request,
        _exc: DatabaseUnavailableError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Database is unavailable."},
        )

    @application.exception_handler(SQLAlchemyError)
    async def handle_sqlalchemy_error(
        _request: Request,
        exc: SQLAlchemyError,
    ) -> JSONResponse:
        if isinstance(exc, (OperationalError, InterfaceError)) or bool(
            getattr(exc, "connection_invalidated", False)
        ):
            database_manager.mark_disconnected(reason=type(exc).__name__)
        logger.warning("Database operation failed: %s", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Database is unavailable."},
        )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.include_router(public_api_router, prefix="/api")
    application.include_router(api_router, prefix=settings.api_v1_prefix)
    application.include_router(ws_router)

    @application.get("/", tags=["meta"])
    def root() -> dict[str, str]:
        return {
            "service": settings.app_name,
            "status": "ok",
            "docs": "/docs",
            "health": f"{settings.api_v1_prefix}/health",
        }

    return application


app = create_app()
