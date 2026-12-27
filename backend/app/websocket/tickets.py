"""Short-lived, single-use opaque WebSocket ticket issuance and consumption.

Avoids exposing long-lived JWT access tokens in browser WebSocket query strings.
Stores only the SHA-256 digest of each ticket. Uses Redis atomic GETDEL when
available (for multi-instance ticket handoff), falling back to a bounded
in-memory store when Redis is unconfigured or unavailable.
"""

import asyncio
from dataclasses import dataclass
import hashlib
import json
import logging
import os
import secrets
import time
from uuid import UUID

from redis.exceptions import RedisError

from app.core.config import Settings, get_settings
from app.core.redis import RedisManager, redis_manager

logger = logging.getLogger(__name__)

_TICKET_KEY_PREFIX = "krikbuzz:ws-ticket:"
_MAX_IN_MEMORY_TICKETS = 5000


class WsTicketStoreUnavailableError(RuntimeError):
    """Raised when shared Redis WS ticket storage is required but unavailable."""


def _requires_shared_redis_tickets(settings: Settings) -> bool:
    if not settings.is_redis_configured:
        return False
    env_name = settings.app_env.strip().lower()
    worker_count = 1
    for env_key in ("WEB_CONCURRENCY", "UVICORN_WORKERS"):
        raw = os.getenv(env_key, "").strip()
        if raw.isdigit():
            worker_count = max(worker_count, int(raw))
    return env_name in {"production", "prod", "staging"} or worker_count > 1


@dataclass(frozen=True)
class TicketRecord:
    """Server-side metadata bound to a single-use WebSocket ticket."""

    user_id: UUID
    role: str
    match_id: str | None
    expires_at: float


def _digest_ticket(raw_ticket: str) -> str:
    return hashlib.sha256(raw_ticket.encode("utf-8")).hexdigest()


class WsTicketStore:
    """Manages short-lived, single-use WebSocket handshake tickets."""

    def __init__(self, redis_mgr: RedisManager = redis_manager) -> None:
        self._redis_manager = redis_mgr
        self._lock = asyncio.Lock()
        self._memory: dict[str, TicketRecord] = {}

    async def issue(
        self,
        *,
        user_id: UUID,
        role: str,
        ttl_seconds: int = 30,
        match_id: str | None = None,
    ) -> str:
        """Issue an opaque CSPRNG ticket and store only its SHA-256 digest."""
        raw_ticket = secrets.token_urlsafe(32)
        digest = _digest_ticket(raw_ticket)
        expires_at = time.monotonic() + ttl_seconds
        record = TicketRecord(
            user_id=user_id,
            role=role,
            match_id=match_id,
            expires_at=expires_at,
        )

        settings = get_settings()
        fail_closed = _requires_shared_redis_tickets(settings)
        client = self._redis_manager.client if self._redis_manager.is_connected else None
        if client is not None:
            payload = json.dumps(
                {
                    "user_id": str(user_id),
                    "role": role,
                    "match_id": match_id,
                }
            )
            try:
                await client.set(f"{_TICKET_KEY_PREFIX}{digest}", payload, ex=ttl_seconds)
                return raw_ticket
            except (RedisError, OSError, TimeoutError) as exc:
                self._redis_manager.mark_connection_failed(
                    failed_client=client,
                    reason=type(exc).__name__,
                )
                if fail_closed:
                    logger.warning(
                        "Redis unavailable while issuing WS ticket (%s); failing closed.",
                        type(exc).__name__,
                    )
                    raise WsTicketStoreUnavailableError(
                        "WebSocket ticket service is temporarily unavailable."
                    ) from exc
                logger.warning(
                    "Redis unavailable while issuing WS ticket (%s); using in-memory store.",
                    type(exc).__name__,
                )
        elif fail_closed:
            logger.warning("Shared Redis WS ticket store disconnected; failing closed on issue.")
            raise WsTicketStoreUnavailableError(
                "WebSocket ticket service is temporarily unavailable."
            )

        async with self._lock:
            self._prune_expired_locked()
            if len(self._memory) >= _MAX_IN_MEMORY_TICKETS:
                oldest_key = min(self._memory, key=lambda key: self._memory[key].expires_at)
                self._memory.pop(oldest_key, None)
            self._memory[digest] = record

        return raw_ticket

    async def consume(
        self,
        raw_ticket: str | None,
        *,
        match_id: str,
    ) -> TicketRecord | None:
        """Atomically consume and validate a single-use ticket for match_id."""
        if not raw_ticket or not raw_ticket.strip():
            return None

        digest = _digest_ticket(raw_ticket.strip())
        settings = get_settings()
        fail_closed = _requires_shared_redis_tickets(settings)
        client = self._redis_manager.client if self._redis_manager.is_connected else None
        if client is not None:
            try:
                raw_payload = await client.getdel(f"{_TICKET_KEY_PREFIX}{digest}")
            except (RedisError, OSError, TimeoutError) as exc:
                self._redis_manager.mark_connection_failed(
                    failed_client=client,
                    reason=type(exc).__name__,
                )
                if fail_closed:
                    logger.warning(
                        "Redis unavailable while consuming WS ticket (%s); failing closed.",
                        type(exc).__name__,
                    )
                    raise WsTicketStoreUnavailableError(
                        "WebSocket ticket service is temporarily unavailable."
                    ) from exc
                logger.warning(
                    "Redis unavailable while consuming WS ticket (%s); checking memory store.",
                    type(exc).__name__,
                )
            else:
                if raw_payload is None:
                    if fail_closed:
                        return None
                else:
                    try:
                        data = json.loads(raw_payload)
                        bound_match = data.get("match_id")
                        if bound_match is not None and bound_match != match_id:
                            return None
                        return TicketRecord(
                            user_id=UUID(str(data["user_id"])),
                            role=str(data["role"]),
                            match_id=bound_match,
                            expires_at=time.monotonic() + 1.0,
                        )
                    except (ValueError, KeyError, TypeError):
                        return None
        elif fail_closed:
            logger.warning("Shared Redis WS ticket store disconnected; failing closed on consume.")
            raise WsTicketStoreUnavailableError(
                "WebSocket ticket service is temporarily unavailable."
            )

        async with self._lock:
            self._prune_expired_locked()
            record = self._memory.pop(digest, None)

        if record is None:
            return None
        if record.expires_at < time.monotonic():
            return None
        if record.match_id is not None and record.match_id != match_id:
            return None
        return record

    def _prune_expired_locked(self) -> None:
        now = time.monotonic()
        expired = [key for key, rec in self._memory.items() if rec.expires_at < now]
        for key in expired:
            self._memory.pop(key, None)


ws_ticket_store = WsTicketStore()


def get_ws_ticket_store() -> WsTicketStore:
    """Return the shared application WsTicketStore."""
    return ws_ticket_store
