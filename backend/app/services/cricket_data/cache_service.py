"""TTL response cache, daily quota tracking, and Retry-After throttling."""

import asyncio
import json
import logging
import time
from typing import Any

from redis.exceptions import RedisError

from app.core.redis import RedisManager, redis_manager

logger = logging.getLogger(__name__)


class CricketDataCacheService:
    """Bounded TTL cache and upstream rate-limit gate using Redis or in-memory fallback."""

    def __init__(self, redis_mgr: RedisManager = redis_manager) -> None:
        self._redis_manager = redis_mgr
        self._lock = asyncio.Lock()
        self._memory: dict[str, tuple[float, str]] = {}
        self._cooldown_until: float = 0.0
        self._hits_today: int | None = None
        self._hits_limit: int | None = None
        self._uncertain_hits: int = 0
        self._quota_uncertain: bool = False
        self._next_generation: int = 0
        self._authoritative_generation: int = 0
        self._limit_generation: int = 0
        self._uncertain_generation: int = 0

    def begin_quota_operation(self) -> int:
        """Issue a monotonically increasing in-process generation ID before an outbound call."""
        self._next_generation += 1
        return self._next_generation

    def record_quota(
        self,
        hits_today: int | None,
        hits_limit: int | None,
        *,
        generation: int | None = None,
        allow_clear_uncertainty: bool = False,
    ) -> None:
        valid_gen = (
            generation is not None
            and not isinstance(generation, bool)
            and isinstance(generation, int)
        )
        valid_today = (
            not isinstance(hits_today, bool)
            and isinstance(hits_today, int)
            and hits_today >= 0
        )
        valid_limit = (
            not isinstance(hits_limit, bool)
            and isinstance(hits_limit, int)
            and hits_limit > 0
        )
        pre_uncertainty_gen = bool(
            valid_gen and self._quota_uncertain and generation < self._uncertain_generation
        )

        if valid_today:
            if valid_gen:
                # Ignore stale out-of-order responses and pre-uncertainty readings.
                if generation >= self._authoritative_generation and not pre_uncertainty_gen:
                    self._hits_today = hits_today
                    self._authoritative_generation = generation
                    if generation > self._uncertain_generation:
                        self._uncertain_hits = 0
                        self._quota_uncertain = False
            elif allow_clear_uncertainty:
                # Explicit reconciliation path clears uncertainty and advances generation.
                self._hits_today = hits_today
                self._authoritative_generation = self.begin_quota_operation()
                self._uncertain_hits = 0
                self._quota_uncertain = False
            elif not self._quota_uncertain and self._authoritative_generation == 0:
                # Startup hydration when no tagged response or uncertainty exists yet.
                self._hits_today = hits_today

        if valid_limit:
            if valid_gen:
                # Track hits_limit generation independently so missing hits_today cannot let older limits win.
                if generation >= self._limit_generation and not pre_uncertainty_gen:
                    self._hits_limit = hits_limit
                    self._limit_generation = generation
            elif allow_clear_uncertainty or (
                not self._quota_uncertain and self._limit_generation == 0
            ):
                self._hits_limit = hits_limit

    def record_uncertain_usage(self, estimated_hits: int) -> None:
        """Conservatively hold quota after an ambiguous/canceled attempt without faking hits_today.

        Bumps the uncertainty generation at the moment uncertainty is recorded so any
        response started earlier (even if it finishes later) cannot clear this hold.
        """
        if isinstance(estimated_hits, bool) or not isinstance(estimated_hits, int) or estimated_hits <= 0:
            return
        self._uncertain_generation = self.begin_quota_operation()
        self._quota_uncertain = True
        self._uncertain_hits += estimated_hits

    @property
    def redis_manager(self) -> RedisManager:
        return self._redis_manager

    @property
    def hits_today(self) -> int | None:
        return self._hits_today

    @property
    def hits_limit(self) -> int | None:
        return self._hits_limit

    @property
    def uncertain_hits(self) -> int:
        return self._uncertain_hits

    @property
    def quota_uncertain(self) -> bool:
        return self._quota_uncertain

    def sync_cooldown_from_remaining(self, seconds: float) -> None:
        """Mirror a shared Redis cooldown deadline without ever shortening the local cooldown."""
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0:
            return
        self.set_cooldown(float(seconds))

    def apply_shared_snapshot(
        self,
        *,
        hits_today: int | None,
        hits_limit: int | None,
        uncertain_hits: int,
        quota_uncertain: bool,
        cooldown_remaining_seconds: int = 0,
    ) -> None:
        """Mirror authoritative shared Redis quota state locally for status and diagnostics."""
        valid_today = (
            not isinstance(hits_today, bool)
            and isinstance(hits_today, int)
            and hits_today >= 0
        )
        valid_limit = (
            not isinstance(hits_limit, bool)
            and isinstance(hits_limit, int)
            and hits_limit > 0
        )
        self._hits_today = hits_today if valid_today else None
        self._hits_limit = hits_limit if valid_limit else None
        self._uncertain_hits = (
            uncertain_hits
            if not isinstance(uncertain_hits, bool) and isinstance(uncertain_hits, int) and uncertain_hits >= 0
            else 0
        )
        self._quota_uncertain = bool(quota_uncertain)
        if cooldown_remaining_seconds > 0:
            self.sync_cooldown_from_remaining(float(cooldown_remaining_seconds))

    def is_quota_exhausted(self) -> bool:
        if (
            isinstance(self._hits_today, bool)
            or isinstance(self._hits_limit, bool)
            or not isinstance(self._hits_today, int)
            or not isinstance(self._hits_limit, int)
            or self._hits_today < 0
            or self._hits_limit <= 0
        ):
            return False
        return self._hits_today >= self._hits_limit

    def set_cooldown(self, seconds: float) -> None:
        bounded = max(1.0, min(seconds, 86400.0))
        self._cooldown_until = max(self._cooldown_until, time.monotonic() + bounded)

    def remaining_cooldown_seconds(self) -> int:
        remaining = self._cooldown_until - time.monotonic()
        return max(0, int(round(remaining)))

    def is_in_cooldown(self) -> bool:
        return time.monotonic() < self._cooldown_until

    async def get_json(self, key: str) -> Any | None:
        namespaced = f"krikbuzz:cricket-cache:{key}"
        client = self._redis_manager.client if self._redis_manager.is_connected else None
        if client is not None:
            try:
                raw = await client.get(namespaced)
                if raw is not None:
                    return json.loads(raw)
                return None
            except (RedisError, OSError, TimeoutError) as exc:
                self._redis_manager.mark_connection_failed(
                    failed_client=client,
                    reason=type(exc).__name__,
                )
                logger.warning("Cricket cache Redis read failed (%s).", type(exc).__name__)
            except ValueError as exc:
                logger.warning("Cricket cache Redis payload decode failed (%s).", type(exc).__name__)

        now = time.monotonic()
        async with self._lock:
            item = self._memory.get(namespaced)
            if item is None:
                return None
            expires_at, raw = item
            if expires_at <= now:
                self._memory.pop(namespaced, None)
                return None
            return json.loads(raw)

    async def set_json(self, key: str, value: Any, *, ttl_seconds: int) -> None:
        namespaced = f"krikbuzz:cricket-cache:{key}"
        encoded = json.dumps(value)
        client = self._redis_manager.client if self._redis_manager.is_connected else None
        if client is not None:
            try:
                await client.set(namespaced, encoded, ex=max(1, ttl_seconds))
                return
            except (RedisError, OSError, TimeoutError) as exc:
                self._redis_manager.mark_connection_failed(
                    failed_client=client,
                    reason=type(exc).__name__,
                )
                logger.warning("Cricket cache Redis write failed (%s).", type(exc).__name__)

        async with self._lock:
            # Keep memory bounded.
            if len(self._memory) >= 256:
                now = time.monotonic()
                expired = [k for k, (exp, _) in self._memory.items() if exp <= now]
                for k in expired:
                    self._memory.pop(k, None)
                if len(self._memory) >= 256:
                    oldest_key = min(self._memory, key=lambda k: self._memory[k][0])
                    self._memory.pop(oldest_key, None)
            self._memory[namespaced] = (time.monotonic() + max(1, ttl_seconds), encoded)
