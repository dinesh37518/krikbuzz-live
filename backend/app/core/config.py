"""Environment-backed application settings for Krikbuzz Live."""

from functools import lru_cache
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def format_safe_redis_endpoint(url: str) -> str:
    """Return host:port for logging without exposing credentials, paths, or tokens."""
    parsed = urlsplit(url)
    host = parsed.hostname or "unknown-host"
    try:
        port = parsed.port or 6379
    except ValueError:
        port = 6379
    return f"{host}:{port}"


class Settings(BaseSettings):
    """Typed configuration loaded from environment variables or backend/.env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Krikbuzz Live API"
    app_env: str = "development"
    api_v1_prefix: str = "/api/v1"
    cors_origins: str = "http://localhost:5173"
    database_url: str | None = None

    # Redis (Upstash TLS TCP via redis-py async client; backend only)
    redis_url: SecretStr | None = None
    redis_connect_timeout_seconds: float = Field(default=5.0, gt=0)
    redis_socket_timeout_seconds: float = Field(default=5.0, gt=0)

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
        """Return True when a non-empty DATABASE_URL is supplied."""
        return bool(self.database_url and self.database_url.strip())

    @property
    def is_redis_configured(self) -> bool:
        """Return True when a validated REDIS_URL is supplied."""
        return self.redis_url is not None


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
