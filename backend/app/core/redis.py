"""Reusable async Redis connection manager for Upstash Redis (TLS TCP).

Supabase PostgreSQL remains the permanent source of truth. Redis supports
future cross-instance WebSocket Pub/Sub, chat rate limiting, and short-lived
cache entries. Never store the only copy of durable match data in Redis.
"""

import asyncio
from collections.abc import Callable
import logging
import time
from typing import Literal

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings, format_safe_redis_endpoint, get_settings

logger = logging.getLogger(__name__)

JWT_REVOKED_KEY_PREFIX = "krikbuzz:jwt-revoked:"
RECONNECT_BASE_DELAY_SECONDS = 15.0
RECONNECT_MAX_DELAY_SECONDS = 300.0
RECONNECT_MAX_BACKOFF_EXPONENT = 10

RedisStatus = Literal[
    "not_configured",
    "configured_unverified",
    "connected",
    "reconnecting",
    "degraded",
    "unavailable",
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
        self._settings: Settings | None = None
        self._reconnect_lock = asyncio.Lock()
        self._reconnect_attempts: int = 0
        self._next_reconnect_monotonic: float = 0.0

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

    def _reset_backoff(self) -> None:
        self._reconnect_attempts = 0
        self._next_reconnect_monotonic = 0.0

    def _record_reconnect_failure(self) -> float:
        self._reconnect_attempts += 1
        exponent = min(max(self._reconnect_attempts - 1, 0), RECONNECT_MAX_BACKOFF_EXPONENT)
        delay = min(RECONNECT_BASE_DELAY_SECONDS * (2 ** exponent), RECONNECT_MAX_DELAY_SECONDS)
        self._next_reconnect_monotonic = time.monotonic() + delay
        return delay

    def mark_connection_failed(
        self,
        *,
        failed_client: Redis | None = None,
        reason: str = "command_error",
    ) -> None:
        """Transition an established Redis connection to degraded/unavailable on runtime failure.

        Ignores late failures from already-replaced client instances so an old failed call
        cannot downgrade a newly verified connection. Starts bounded backoff once per outage.
        """
        if failed_client is not None and self._client is not failed_client:
            return
        if self._status == "not_configured":
            return
        if self._status == "connected":
            self._status = "degraded" if self._client is not None else "unavailable"
            delay = self._record_reconnect_failure()
            logger.warning(
                "Redis connection degraded (%s): %s (next reconnect in %.0fs)",
                self._endpoint or "unknown-host:6379",
                reason,
                delay,
            )
        elif self._client is None and self._status not in {"reconnecting", "disconnected"}:
            self._status = "unavailable"

    @staticmethod
    def _ping_timeout_seconds(cfg: Settings | None) -> float:
        if cfg is None:
            return 10.0
        return max(
            float(cfg.redis_connect_timeout_seconds) + float(cfg.redis_socket_timeout_seconds),
            1.0,
        )

    async def _close_unlocked(self, *, log_closed: bool = False) -> None:
        client = self._client
        endpoint = self._endpoint or "unknown-host:6379"
        self._client = None

        if self._endpoint is None:
            self._status = "not_configured"
        else:
            self._status = "disconnected"

        if client is not None:
            await self._safe_close(client, endpoint)
            if log_closed:
                logger.info("Redis connection closed (%s).", endpoint)

    async def _connect_unlocked(self, cfg: Settings) -> bool:
        if self._client is not None:
            await self._close_unlocked()

        if cfg.redis_url is None:
            self._endpoint = None
            self._status = "not_configured"
            self._reset_backoff()
            logger.info("REDIS_URL is not configured; Redis integration is disabled.")
            return False

        raw_url = cfg.redis_url.get_secret_value()
        endpoint = format_safe_redis_endpoint(raw_url)
        self._endpoint = endpoint
        self._status = "reconnecting"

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
            await asyncio.wait_for(
                client.ping(),
                timeout=self._ping_timeout_seconds(cfg),
            )
        except asyncio.CancelledError:
            if client is not None:
                await self._safe_close(client, endpoint)
            self._client = None
            self._status = "unavailable"
            raise
        except (RedisError, OSError, TimeoutError, ValueError) as exc:
            if client is not None:
                await self._safe_close(client, endpoint)
            self._client = None
            self._status = "unavailable"
            delay = self._record_reconnect_failure()
            # Log exception class name only so third-party errors cannot leak URL tokens.
            logger.warning(
                "Redis connection verification failed (%s): %s (next retry in %.0fs)",
                endpoint,
                type(exc).__name__,
                delay,
            )
            return False

        self._client = client
        self._status = "connected"
        self._reset_backoff()
        logger.info("Redis connection verified (%s).", endpoint)
        return True

    async def _ping_unlocked(self, cfg: Settings | None = None) -> bool:
        client = self._client
        if client is None:
            return False

        endpoint = self._endpoint or "unknown-host:6379"
        try:
            result = await asyncio.wait_for(
                client.ping(),
                timeout=self._ping_timeout_seconds(cfg or self._settings),
            )
        except (RedisError, OSError, TimeoutError) as exc:
            self._status = "degraded"
            delay = self._record_reconnect_failure()
            logger.warning(
                "Redis health ping failed (%s): %s (next retry in %.0fs)",
                endpoint,
                type(exc).__name__,
                delay,
            )
            return False

        if result:
            self._status = "connected"
            self._reset_backoff()
            return True

        self._status = "degraded"
        self._record_reconnect_failure()
        return False

    async def connect(self, settings: Settings | None = None) -> bool:
        """Initialize the async Redis client and verify connectivity via PING.

        Returns True when PING succeeds, False when unconfigured or unreachable.
        Serialized with an asyncio lock so concurrent callers never leak extra pools.
        Never logs credentials, tokens, or full connection URLs.
        """
        async with self._reconnect_lock:
            cfg = settings or get_settings()
            self._settings = cfg
            return await self._connect_unlocked(cfg)

    async def ensure_connected(self, settings: Settings | None = None) -> bool:
        """Ensure a single reusable Redis client is connected, with bounded backoff.

        Recreates the client safely if startup connection failed (client is None) or
        a previous client became unusable, without creating duplicate clients/pools.
        """
        if self._client is not None and self._status == "connected":
            return True

        async with self._reconnect_lock:
            if self._client is not None and self._status == "connected":
                return True

            if settings is not None:
                self._settings = settings
            cfg = settings or self._settings or get_settings()
            if cfg.redis_url is None:
                self._endpoint = None
                self._status = "not_configured"
                self._reset_backoff()
                return False

            if time.monotonic() < self._next_reconnect_monotonic:
                return False

            # Always close and replace a degraded/stale client pool with a fresh PING-verified client.
            return await self._connect_unlocked(cfg)

    async def ping(self) -> bool:
        """Run a lightweight connectivity check against the active client."""
        async with self._reconnect_lock:
            return await self._ping_unlocked(self._settings)

    async def revoke_jti(self, jti: str, ttl_seconds: int) -> bool:
        """Record a revoked JWT jti in Redis with TTL so other instances reject it.

        Returns True when stored in Redis, False when Redis is unavailable or fails.
        """
        client = self._client if self.is_connected else None
        if client is None or not jti or ttl_seconds <= 0:
            return False
        try:
            await client.setex(f"{JWT_REVOKED_KEY_PREFIX}{jti}", int(ttl_seconds), "1")
            return True
        except (RedisError, OSError, TimeoutError) as exc:
            self.mark_connection_failed(failed_client=client, reason=type(exc).__name__)
            logger.warning(
                "Redis JWT revocation write failed (%s): %s",
                self._endpoint or "unknown-host:6379",
                type(exc).__name__,
            )
            return False

    async def check_jti_revoked(self, jti: str) -> bool | None:
        """Check shared Redis JWT revocation, returning None when Redis is unavailable.

        Callers enforcing cross-instance revocation must fail closed on None rather than
        treating a Redis outage as proof that a token is valid.
        """
        client = self._client if self.is_connected else None
        if client is None or not jti:
            return None
        try:
            result = await client.exists(f"{JWT_REVOKED_KEY_PREFIX}{jti}")
            return bool(result)
        except (RedisError, OSError, TimeoutError) as exc:
            self.mark_connection_failed(failed_client=client, reason=type(exc).__name__)
            logger.warning(
                "Redis JWT revocation lookup failed (%s): %s",
                self._endpoint or "unknown-host:6379",
                type(exc).__name__,
            )
            return None

    async def is_jti_revoked(self, jti: str) -> bool:
        """Compatibility helper returning False when Redis is unavailable."""
        return bool(await self.check_jti_revoked(jti))

    async def close(self) -> None:
        """Gracefully close the active async Redis client if open."""
        async with self._reconnect_lock:
            await self._close_unlocked(log_closed=True)
            self._reset_backoff()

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
