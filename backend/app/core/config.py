"""Environment-backed application settings for Krikbuzz Live."""

from functools import lru_cache
import logging
import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
logger = logging.getLogger(__name__)


class AuthConfigurationError(RuntimeError):
    """Raised when required authentication configuration (e.g., SECRET_KEY) is missing."""


def format_safe_redis_endpoint(url: str) -> str:
    """Return host:port for logging without exposing credentials, paths, or tokens."""
    parsed = urlsplit(url)
    host = parsed.hostname or "unknown-host"
    try:
        port = parsed.port or 6379
    except ValueError:
        port = 6379
    return f"{host}:{port}"


def format_safe_database_endpoint(url: str) -> str:
    """Return host:port/dbname for logging without exposing credentials."""
    parsed = urlsplit(url)
    host = parsed.hostname or "unknown-host"
    try:
        port = parsed.port or 5432
    except ValueError:
        port = 5432
    db_name = parsed.path.lstrip("/") or "postgres"
    return f"{host}:{port}/{db_name}"


def normalize_sqlalchemy_database_url(url: str) -> str:
    """Normalize postgres:// or postgresql:// URLs to use psycopg2 driver."""
    if url.startswith("postgres://"):
        return "postgresql+psycopg2://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url[len("postgresql://") :]
    return url


class Settings(BaseSettings):
    """Typed configuration loaded from environment variables or backend/.env."""

    model_config = SettingsConfigDict(
        env_file=BACKEND_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = "Krikbuzz Live API"
    app_env: str = "development"
    api_v1_prefix: str = "/api/v1"
    cors_origins: str = "http://localhost:5173"

    # Authentication & JWT (Phase 02 — backend only; never expose SECRET_KEY to frontend)
    secret_key: SecretStr | None = None
    access_token_expire_minutes: int = Field(default=60, ge=1, le=10080)
    jwt_algorithm: Literal["HS256"] = "HS256"

    # PostgreSQL (Supabase PostgreSQL — permanent source of truth; backend only)
    database_url: SecretStr | None = None
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    db_pool_timeout_seconds: int = Field(default=10, ge=1)
    db_pool_recycle_seconds: int = Field(default=1800, ge=60)
    db_connect_timeout_seconds: int = Field(default=5, ge=1)

    # Redis (Upstash TLS TCP via redis-py async client; backend only)
    redis_url: SecretStr | None = None
    redis_connect_timeout_seconds: float = Field(default=5.0, gt=0)
    redis_socket_timeout_seconds: float = Field(default=5.0, gt=0)

    # Optional Gemini API configuration (Phase 06 — backend only; never expose to frontend)
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_timeout_seconds: float = Field(default=8.0, gt=0, le=30.0)
    commentary_enabled: bool = True
    commentary_queue_size: int = Field(default=100, ge=1, le=2000)
    commentary_max_retries: int = Field(default=3, ge=1, le=5)
    commentary_retry_delay_seconds: float = Field(default=0.5, ge=0.05, le=10.0)
    ask_rate_limit_per_minute: int = Field(default=15, ge=1, le=120)
    chat_rate_limit_per_minute: int = Field(default=12, ge=1, le=120)
    chat_rate_limit_max_messages: int = Field(default=5, ge=1, le=120)
    chat_rate_limit_window_seconds: int = Field(default=10, ge=1, le=300)

    # Demo ball simulator (Phase 04 — targets match id='demo' only)
    simulator_enabled: bool = True
    simulator_interval_seconds: float = Field(default=3.0, gt=0, le=60.0)
    simulator_max_retries: int = Field(default=3, ge=1, le=10)
    simulator_retry_delay_seconds: float = Field(default=0.5, ge=0.05, le=10.0)

    # WebSocket live delivery (Phase 05)
    ws_ticket_ttl_seconds: int = Field(default=30, ge=5, le=300)
    ws_client_queue_size: int = Field(default=128, ge=1, le=2048)
    ws_max_connections: int = Field(default=200, ge=1, le=10000)
    ws_heartbeat_seconds: float = Field(default=25.0, ge=1.0, le=120.0)

    # Global real cricket data provider (CricketData.org default; SportScore optional additive adapter)
    cricket_data_api_key: SecretStr | None = None
    cricket_data_provider: Literal["cricketdata", "sportscore"] = "cricketdata"
    cricket_data_base_url: str = "https://api.cricapi.com/v1"
    cricket_data_timeout_seconds: float = Field(default=10.0, gt=0, le=30.0)
    sportscore_base_url: str = "https://sportscore.com"
    sportscore_user_agent: str = "KrikbuzzLive/1.0"
    sportscore_timeout_seconds: float = Field(default=10.0, gt=0, le=30.0)
    cricket_sync_enabled: bool = True
    cricket_live_sync_interval_seconds: int = Field(default=1800, ge=60, le=86400)
    cricket_live_refresh_interval_seconds: int = Field(default=60, ge=60, le=3600)
    # Retained for env/config backwards compatibility; active live refreshes no longer throttle
    # to these intervals while quota remains safely reservable above cricket_min_reserve_hits.
    cricket_live_low_quota_interval_seconds: int = Field(default=900, ge=180, le=7200)
    cricket_live_critical_quota_interval_seconds: int = Field(default=1800, ge=300, le=14400)
    # Fresh Data First: do not leave unused daily quota idle; hard hits_today < hits_limit
    # remains enforced atomically in Redis.
    cricket_min_reserve_hits: int = Field(default=0, ge=0, le=50)
    cricket_live_fresh_seconds: int = Field(default=150, ge=60, le=1800)
    cricket_live_delayed_seconds: int = Field(default=360, ge=120, le=3600)
    cricket_manual_refresh_cooldown_seconds: int = Field(default=120, ge=15, le=3600)
    cricket_fixture_sync_interval_seconds: int = Field(default=21600, ge=300, le=86400)
    cricket_completed_sync_interval_seconds: int = Field(default=3600, ge=300, le=86400)
    cricket_live_stale_seconds: int = Field(default=900, ge=180, le=86400)
    cricket_fixture_stale_seconds: int = Field(default=86400, ge=3600, le=604800)
    cricket_scorecard_hit_cost: int = Field(default=10, ge=1, le=50)
    cricket_scorecard_min_remaining_hits: int = Field(default=10, ge=0, le=100)

    @field_validator("secret_key", mode="after")
    @classmethod
    def validate_secret_key(cls, value: SecretStr | None) -> SecretStr | None:
        """Validate SECRET_KEY length after SecretStr wrapping so errors never leak it."""
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw:
            return None
        if len(raw) < 32:
            raise ValueError("SECRET_KEY must be at least 32 characters long.")
        return SecretStr(raw)

    @field_validator("gemini_api_key", "cricket_data_api_key", mode="before")
    @classmethod
    def validate_optional_api_key(cls, value: object) -> SecretStr | None:
        """Normalize blank backend API key values to None."""
        if value is None:
            return None
        if isinstance(value, SecretStr):
            raw = value.get_secret_value().strip()
        elif isinstance(value, str):
            raw = value.strip()
        else:
            raise ValueError("API key must be a string.")
        return SecretStr(raw) if raw else None

    @field_validator("database_url", mode="before")
    @classmethod
    def validate_database_url(cls, value: object) -> SecretStr | None:
        """Validate DATABASE_URL uses PostgreSQL without leaking credentials in errors."""
        if value is None:
            return None
        if isinstance(value, SecretStr):
            raw = value.get_secret_value().strip()
        elif isinstance(value, str):
            raw = value.strip()
        else:
            raise ValueError("DATABASE_URL must be a string.")

        if not raw:
            return None

        parsed = urlsplit(raw)
        if parsed.scheme not in {"postgres", "postgresql", "postgresql+psycopg2"}:
            raise ValueError(
                "DATABASE_URL must use a PostgreSQL scheme "
                "(postgres://, postgresql://, or postgresql+psycopg2://)."
            )
        if not parsed.hostname:
            raise ValueError("DATABASE_URL must include a valid hostname.")
        try:
            _ = parsed.port
        except ValueError as exc:
            raise ValueError("DATABASE_URL must include a valid port number.") from exc

        return SecretStr(raw)

    @field_validator("redis_url", mode="before")
    @classmethod
    def validate_redis_url(cls, value: object) -> SecretStr | None:
        """Validate REDIS_URL uses rediss:// TLS TCP without leaking secrets in errors."""
        if value is None:
            return None
        if isinstance(value, SecretStr):
            raw = value.get_secret_value().strip()
        elif isinstance(value, str):
            raw = value.strip()
        else:
            raise ValueError("REDIS_URL must be a string.")

        if not raw:
            return None

        parsed = urlsplit(raw)
        if parsed.scheme != "rediss":
            raise ValueError("REDIS_URL must use the rediss:// scheme for TLS Redis connections.")
        if not parsed.hostname:
            raise ValueError("REDIS_URL must include a valid hostname.")
        try:
            _ = parsed.port
        except ValueError as exc:
            raise ValueError("REDIS_URL must include a valid port number.") from exc

        return SecretStr(raw)

    @property
    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS origins into a clean list."""
        origins = [item.strip() for item in self.cors_origins.split(",") if item.strip()]
        return origins or ["http://localhost:5173"]

    @property
    def is_database_configured(self) -> bool:
        """Return True when a validated DATABASE_URL is supplied."""
        return self.database_url is not None

    def get_sqlalchemy_database_url(self) -> str | None:
        """Return normalized SQLAlchemy PostgreSQL URL when configured."""
        if self.database_url is None:
            return None
        return normalize_sqlalchemy_database_url(self.database_url.get_secret_value())

    @property
    def is_redis_configured(self) -> bool:
        """Return True when a validated REDIS_URL is supplied."""
        return self.redis_url is not None

    @property
    def is_auth_configured(self) -> bool:
        """Return True when a validated SECRET_KEY is supplied."""
        return self.secret_key is not None

    def require_secret_key(self) -> str:
        """Return the JWT signing secret or fail closed when unconfigured."""
        if self.secret_key is None:
            raise AuthConfigurationError("Authentication secret key is not configured.")
        return self.secret_key.get_secret_value()

    def validate_production_redis(self) -> None:
        """Fail closed at startup if production lacks shared Redis for rate limiting & JWT revocation.

        Inspects existing standard environment variables only (`APP_ENV`, `REDIS_URL`,
        and optional process-count hints `WEB_CONCURRENCY` / `UVICORN_WORKERS`).
        """
        env_name = self.app_env.strip().lower()
        worker_count = 1
        for env_key in ("WEB_CONCURRENCY", "UVICORN_WORKERS"):
            raw = os.getenv(env_key, "").strip()
            if raw.isdigit():
                worker_count = max(worker_count, int(raw))

        if env_name in {"production", "prod", "staging"} and not self.is_redis_configured:
            raise RuntimeError(
                f"REDIS_URL is required when APP_ENV is {env_name} to enforce shared "
                "chat rate limiting and cross-instance JWT revocation."
            )
        if worker_count > 1 and not self.is_redis_configured:
            raise RuntimeError(
                "REDIS_URL is required when running multiple backend workers "
                "(WEB_CONCURRENCY / UVICORN_WORKERS > 1) to enforce shared chat rate limiting "
                "and cross-instance JWT revocation."
            )
        if not self.is_redis_configured:
            logger.info(
                "REDIS_URL not configured in %s single-worker mode; using local fallbacks.",
                self.app_env,
            )


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
