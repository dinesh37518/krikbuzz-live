"""SQLAlchemy 2.x PostgreSQL connection manager with safe pooling and logging.

Supabase PostgreSQL is the permanent source of truth for Krikbuzz Live.
Connection strings and credentials are never logged or returned in API payloads.
"""

from collections.abc import Callable, Iterator
import logging
from typing import Literal

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, format_safe_database_endpoint, get_settings

logger = logging.getLogger(__name__)

DatabaseStatus = Literal[
    "not_configured",
    "configured_unverified",
    "connected",
    "disconnected",
]
EngineFactory = Callable[..., Engine]


class DatabaseUnavailableError(RuntimeError):
    """Raised when a database session or operation cannot reach PostgreSQL."""


class DatabaseManager:
    """Manages one reusable SQLAlchemy Engine and sessionmaker lifecycle."""

    def __init__(self, engine_factory: EngineFactory | None = None) -> None:
        self._engine_factory: EngineFactory = engine_factory or create_engine
        self._engine: Engine | None = None
        self._session_factory: sessionmaker[Session] | None = None
        self._status: DatabaseStatus = "not_configured"
        self._endpoint: str | None = None

    @property
    def engine(self) -> Engine | None:
        """Return the active SQLAlchemy engine, or None when unconfigured."""
        return self._engine

    @property
    def status(self) -> DatabaseStatus:
        """Return honest PostgreSQL connectivity status."""
        return self._status

    @property
    def is_connected(self) -> bool:
        """Return True only after a successful SELECT 1 verification."""
        return self._engine is not None and self._status == "connected"

    def initialize(self, settings: Settings | None = None) -> bool:
        """Create the SQLAlchemy pooled engine and verify connectivity via SELECT 1.

        Returns True when verification succeeds, False when unconfigured or unreachable.
        Never logs credentials or full connection strings.
        """
        cfg = settings or get_settings()

        if self._engine is not None:
            self.dispose()

        sqlalchemy_url = cfg.get_sqlalchemy_database_url()
        if sqlalchemy_url is None:
            self._endpoint = None
            self._status = "not_configured"
            logger.info("DATABASE_URL is not configured; PostgreSQL connection is disabled.")
            return False

        endpoint = format_safe_database_endpoint(sqlalchemy_url)
        self._endpoint = endpoint

        try:
            engine = self._engine_factory(
                sqlalchemy_url,
                pool_pre_ping=True,
                pool_size=cfg.db_pool_size,
                max_overflow=cfg.db_max_overflow,
                pool_timeout=cfg.db_pool_timeout_seconds,
                pool_recycle=cfg.db_pool_recycle_seconds,
                connect_args={"connect_timeout": cfg.db_connect_timeout_seconds},
                future=True,
            )
        except (SQLAlchemyError, OSError, ValueError) as exc:
            self._engine = None
            self._session_factory = None
            self._status = "disconnected"
            logger.warning(
                "PostgreSQL engine initialization failed (%s): %s",
                endpoint,
                type(exc).__name__,
            )
            return False

        self._engine = engine
        self._session_factory = sessionmaker(
            bind=engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        return self.ping()

    def ensure_engine(self, settings: Settings | None = None) -> Engine:
        """Return an initialized engine or raise DatabaseUnavailableError."""
        if self._engine is not None:
            return self._engine

        cfg = settings or get_settings()
        sqlalchemy_url = cfg.get_sqlalchemy_database_url()
        if sqlalchemy_url is None:
            self._status = "not_configured"
            raise DatabaseUnavailableError("Database is not configured.")

        self.initialize(cfg)
        if self._engine is None:
            raise DatabaseUnavailableError("Database is unavailable.")
        return self._engine

    def ping(self) -> bool:
        """Verify PostgreSQL connectivity using a lightweight SELECT 1 probe."""
        if self._engine is None:
            return False

        endpoint = self._endpoint or "unknown-host:5432/postgres"
        try:
            with self._engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            self._status = "disconnected"
            logger.warning(
                "PostgreSQL connectivity check failed (%s): %s",
                endpoint,
                type(exc).__name__,
            )
            return False

        self._status = "connected"
        logger.info("PostgreSQL connection verified (%s).", endpoint)
        return True

    def create_session(self) -> Session:
        """Create a new ORM Session, raising DatabaseUnavailableError if unconfigured."""
        if self._session_factory is None:
            self.ensure_engine()
        if self._session_factory is None:
            raise DatabaseUnavailableError("Database is unavailable.")
        return self._session_factory()

    def dispose(self) -> None:
        """Dispose the SQLAlchemy connection pool safely."""
        engine = self._engine
        endpoint = self._endpoint or "unknown-host:5432/postgres"
        self._engine = None
        self._session_factory = None

        if self._endpoint is None:
            self._status = "not_configured"
        else:
            self._status = "disconnected"

        if engine is not None:
            try:
                engine.dispose()
                logger.info("PostgreSQL connection pool disposed (%s).", endpoint)
            except (SQLAlchemyError, OSError) as exc:
                logger.warning(
                    "Error while disposing PostgreSQL engine (%s): %s",
                    endpoint,
                    type(exc).__name__,
                )


database_manager = DatabaseManager()


def get_database_manager() -> DatabaseManager:
    """Return the shared application DatabaseManager instance."""
    return database_manager


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding a scoped SQLAlchemy session per request."""
    session = database_manager.create_session()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
