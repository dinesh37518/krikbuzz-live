"""SQLAlchemy 2.x PostgreSQL connection manager with safe pooling and logging.

Supabase PostgreSQL is the permanent source of truth for Krikbuzz Live.
Connection strings and credentials are never logged or returned in API payloads.
"""

from collections.abc import Callable, Iterator
import logging
import threading
import time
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


_DB_RECONNECT_BASE_DELAY_SECONDS = 5.0
_DB_RECONNECT_MAX_DELAY_SECONDS = 60.0
_DB_RECONNECT_MAX_BACKOFF_EXPONENT = 6


class DatabaseManager:
    """Manages one reusable SQLAlchemy Engine and sessionmaker lifecycle."""

    def __init__(self, engine_factory: EngineFactory | None = None) -> None:
        self._engine_factory: EngineFactory = engine_factory or create_engine
        self._engine: Engine | None = None
        self._session_factory: sessionmaker[Session] | None = None
        self._status: DatabaseStatus = "not_configured"
        self._endpoint: str | None = None
        self._dispose_hooks: list[Callable[[Engine], None]] = []
        self._lock = threading.RLock()
        self._reconnect_attempts: int = 0
        self._next_reconnect_monotonic: float = 0.0

    def _reset_backoff_unlocked(self) -> None:
        self._reconnect_attempts = 0
        self._next_reconnect_monotonic = 0.0

    def _record_failure_unlocked(self) -> float:
        self._reconnect_attempts += 1
        exponent = min(max(self._reconnect_attempts - 1, 0), _DB_RECONNECT_MAX_BACKOFF_EXPONENT)
        delay = min(
            _DB_RECONNECT_BASE_DELAY_SECONDS * (2 ** exponent),
            _DB_RECONNECT_MAX_DELAY_SECONDS,
        )
        self._next_reconnect_monotonic = time.monotonic() + delay
        return delay

    def mark_disconnected(self, reason: str = "runtime_error") -> None:
        """Mark a configured PostgreSQL connection disconnected and start bounded backoff."""
        with self._lock:
            if self._status == "not_configured" and self._endpoint is None:
                return
            was_connected = self._status == "connected"
            self._status = "disconnected"
            if was_connected or self._next_reconnect_monotonic <= time.monotonic():
                delay = self._record_failure_unlocked()
                logger.warning(
                    "PostgreSQL connection marked disconnected (%s): %s (next retry in %.0fs)",
                    self._endpoint or "unknown-host:5432/postgres",
                    reason,
                    delay,
                )

    def register_dispose_hook(self, hook: Callable[[Engine], None]) -> None:
        """Register a callback invoked when a pooled SQLAlchemy engine is disposed."""
        with self._lock:
            if hook not in self._dispose_hooks:
                self._dispose_hooks.append(hook)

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
        Serialized with a lock so concurrent callers never leak duplicate pools.
        Never logs credentials or full connection strings.
        """
        with self._lock:
            cfg = settings or get_settings()

            if self._engine is not None:
                self.dispose()

            sqlalchemy_url = cfg.get_sqlalchemy_database_url()
            if sqlalchemy_url is None:
                self._endpoint = None
                self._status = "not_configured"
                self._reset_backoff_unlocked()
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
                delay = self._record_failure_unlocked()
                logger.warning(
                    "PostgreSQL engine initialization failed (%s): %s (next retry in %.0fs)",
                    endpoint,
                    type(exc).__name__,
                    delay,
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

    def recover(self, settings: Settings | None = None, *, force: bool = False) -> bool:
        """Attempt bounded, serialized PostgreSQL recovery after a temporary outage."""
        with self._lock:
            if self._engine is not None and self._status == "connected":
                return True

            cfg = settings or get_settings()
            if cfg.get_sqlalchemy_database_url() is None:
                self._endpoint = None
                self._status = "not_configured"
                self._reset_backoff_unlocked()
                return False

            if not force and time.monotonic() < self._next_reconnect_monotonic:
                return False

            if self._engine is None:
                return self.initialize(cfg)

            if self.ping():
                return True

            # Ping failed on an existing pool; dispose stale connections and rebuild once.
            self.dispose()
            return self.initialize(cfg)

    def ensure_engine(self, settings: Settings | None = None) -> Engine:
        """Return an initialized engine or raise DatabaseUnavailableError."""
        with self._lock:
            if self._engine is not None:
                return self._engine

            cfg = settings or get_settings()
            sqlalchemy_url = cfg.get_sqlalchemy_database_url()
            if sqlalchemy_url is None:
                self._status = "not_configured"
                self._reset_backoff_unlocked()
                raise DatabaseUnavailableError("Database is not configured.")

            if time.monotonic() < self._next_reconnect_monotonic:
                raise DatabaseUnavailableError("Database is temporarily unavailable.")

            self.initialize(cfg)
            if self._engine is None:
                raise DatabaseUnavailableError("Database is unavailable.")
            return self._engine

    def ping(self) -> bool:
        """Verify PostgreSQL connectivity using a lightweight SELECT 1 probe."""
        with self._lock:
            engine = self._engine
            if engine is None:
                return False

            endpoint = self._endpoint or "unknown-host:5432/postgres"
            try:
                with engine.connect() as connection:
                    connection.execute(text("SELECT 1"))
            except (SQLAlchemyError, OSError, TimeoutError) as exc:
                self._status = "disconnected"
                delay = self._record_failure_unlocked()
                logger.warning(
                    "PostgreSQL connectivity check failed (%s): %s (next retry in %.0fs)",
                    endpoint,
                    type(exc).__name__,
                    delay,
                )
                return False

            self._status = "connected"
            self._reset_backoff_unlocked()
            logger.info("PostgreSQL connection verified (%s).", endpoint)
            return True

    def create_session(self) -> Session:
        """Create a new ORM Session, raising DatabaseUnavailableError if unconfigured."""
        with self._lock:
            if self._session_factory is None:
                self.ensure_engine()
            if self._session_factory is None:
                raise DatabaseUnavailableError("Database is unavailable.")
            return self._session_factory()

    def dispose(self) -> None:
        """Dispose the SQLAlchemy connection pool safely."""
        with self._lock:
            engine = self._engine
            endpoint = self._endpoint or "unknown-host:5432/postgres"
            self._engine = None
            self._session_factory = None

            if self._endpoint is None:
                self._status = "not_configured"
            else:
                self._status = "disconnected"

            hooks = list(self._dispose_hooks)

        if engine is not None:
            for hook in hooks:
                try:
                    hook(engine)
                except Exception as exc:
                    logger.warning(
                        "Error while running PostgreSQL dispose hook (%s): %s",
                        endpoint,
                        type(exc).__name__,
                    )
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
