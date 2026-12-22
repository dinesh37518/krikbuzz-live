"""FastAPI application entry point for Krikbuzz Live."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.router import api_router, public_api_router
from app.core.config import get_settings
from app.core.redis import redis_manager
from app.db.session import DatabaseUnavailableError, database_manager
from app.websocket.hub import live_event_hub
from app.websocket.ws import router as ws_router
from app.workers.commentary import commentary_worker
from app.workers.simulator import demo_simulator_worker

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize optional DB/Redis/WS hub/AI commentary/simulator and close cleanly."""
    settings = get_settings()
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
    try:
        yield
    finally:
        await demo_simulator_worker.stop()
        await commentary_worker.stop()
        await live_event_hub.stop()
        await redis_manager.close()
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
