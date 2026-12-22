"""Reusable async Redis connection manager for Upstash Redis (TLS TCP).

Supabase PostgreSQL remains the permanent source of truth. Redis supports
future cross-instance WebSocket Pub/Sub, chat rate limiting, and short-lived
cache entries. Never store the only copy of durable match data in Redis.
"""

from collections.abc import Callable
import logging
from typing import Literal

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings, format_safe_redis_endpoint, get_settings

logger = logging.getLogger(__name__)

RedisStatus = Literal[
    "not_configured",
    "configured_unverified",
    "connected",
    "disconnected",
]
RedisClientFactory = Callable[..., Redis]


class RedisManager:
    """Manages one reusable async redis-py client with TLS and safe logging."""

    def __init__(self, client_factory: RedisClientFactory | None = None) -> None:
        self._client_factory: RedisClientFactory = client_factory or Redis.from_url
        self._client: Redis | None = None
        self._status: RedisStatus = "not_configured"
        self._endpoint: str | None = None

    @property
    def client(self) -> Redis | None:
        """Return the active async Redis client, or None when unavailable."""
        return self._client

    @property
    def is_connected(self) -> bool:
        """Return True only after a successful ping verification."""
        return self._client is not None and self._status == "connected"

    @property
    def status(self) -> RedisStatus:
        """Return honest Redis connection state."""
        return self._status

    async def connect(self, settings: Settings | None = None) -> bool:
        """Initialize the async Redis client and verify connectivity via PING.

        Returns True when PING succeeds, False when unconfigured or unreachable.
        Never logs credentials, tokens, or full connection URLs.
        """
        cfg = settings or get_settings()

        if self._client is not None:
            await self.close()

        if cfg.redis_url is None:
            self._endpoint = None
            self._status = "not_configured"
            logger.info("REDIS_URL is not configured; Redis integration is disabled.")
            return False

        raw_url = cfg.redis_url.get_secret_value()
        endpoint = format_safe_redis_endpoint(raw_url)
        self._endpoint = endpoint

        client: Redis | None = None
        try:
            client = self._client_factory(
                raw_url,
                decode_responses=True,
                socket_connect_timeout=cfg.redis_connect_timeout_seconds,
                socket_timeout=cfg.redis_socket_timeout_seconds,
                health_check_interval=30,
                retry_on_timeout=True,
            )
            await client.ping()
        except (RedisError, OSError, TimeoutError, ValueError) as exc:
            if client is not None:
                await self._safe_close(client, endpoint)
            self._client = None
            self._status = "disconnected"
            # Log exception class name only so third-party errors cannot leak URL tokens.
            logger.warning(
                "Redis connection verification failed (%s): %s",
                endpoint,
                type(exc).__name__,
            )
            return False

        self._client = client
        self._status = "connected"
        logger.info("Redis connection verified (%s).", endpoint)
        return True

    async def ping(self) -> bool:
        """Run a lightweight connectivity check against the active client."""
        if self._client is None:
            return False

        endpoint = self._endpoint or "unknown-host:6379"
        try:
            result = await self._client.ping()
        except (RedisError, OSError, TimeoutError) as exc:
            self._status = "disconnected"
            logger.warning(
                "Redis health ping failed (%s): %s",
                endpoint,
                type(exc).__name__,
            )
            return False

        if result:
            self._status = "connected"
            return True

        self._status = "disconnected"
        return False

    async def close(self) -> None:
        """Gracefully close the active async Redis client if open."""
        client = self._client
        endpoint = self._endpoint or "unknown-host:6379"
        self._client = None

        if self._endpoint is None:
            self._status = "not_configured"
        else:
            self._status = "disconnected"

        if client is not None:
            await self._safe_close(client, endpoint)
            logger.info("Redis connection closed (%s).", endpoint)

    @staticmethod
    async def _safe_close(client: Redis, endpoint: str) -> None:
        try:
            await client.aclose()
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning(
                "Error while closing Redis client (%s): %s",
                endpoint,
                type(exc).__name__,
            )


redis_manager = RedisManager()


def get_redis_manager() -> RedisManager:
    """Return the shared application RedisManager instance."""
    return redis_manager
