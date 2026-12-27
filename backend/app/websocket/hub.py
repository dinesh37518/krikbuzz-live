"""WebSocket live event hub with bounded per-client queues and Redis Pub/Sub fan-out.

PostgreSQL remains the single source of truth; only committed events are
published. Local subscribers receive events immediately, while Redis Pub/Sub
replicates events across backend instances with origin filtering to prevent
echo duplicates. When Redis is unavailable, single-instance delivery continues.
"""

import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
import json
import logging
from typing import Any
from uuid import uuid4

from redis.exceptions import RedisError

from app.core.redis import RedisManager, redis_manager
from app.schemas.match import BallResponse

logger = logging.getLogger(__name__)

CHANNEL_PREFIX = "krikbuzz:match:"
CHANNEL_PATTERN = f"{CHANNEL_PREFIX}*"


def match_channel(match_id: str) -> str:
    """Return the isolated Redis Pub/Sub channel name for a match."""
    return f"{CHANNEL_PREFIX}{match_id}"


def build_ball_event(ball_resp: BallResponse) -> dict[str, Any]:
    """Serialize a committed BallResponse using the {'type':'ball','seq':...} contract."""
    payload = ball_resp.model_dump(mode="json")
    return {
        "type": "ball",
        "seq": ball_resp.sequence_number,
        **payload,
    }


@dataclass(eq=False)
class ClientSubscription:
    """Bounded queue subscription representing one connected WebSocket client."""

    match_id: str
    queue: asyncio.Queue[dict[str, Any]]
    overflowed: asyncio.Event = field(default_factory=asyncio.Event)


class MaxConnectionsExceededError(RuntimeError):
    """Raised when the configured maximum WebSocket connection limit is reached."""


class LiveEventHub:
    """Manages per-match WebSocket subscribers and optional Redis Pub/Sub fan-out."""

    def __init__(
        self,
        redis_mgr: RedisManager = redis_manager,
        *,
        max_connections: int = 200,
        client_queue_size: int = 128,
        instance_id: str | None = None,
    ) -> None:
        self._redis_manager = redis_mgr
        self._max_connections = max_connections
        self._client_queue_size = client_queue_size
        self._instance_id = instance_id or uuid4().hex
        self._subscribers: dict[str, set[ClientSubscription]] = defaultdict(set)
        self._lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._listener_task: asyncio.Task[None] | None = None
        self._redis_subscribed = False

    @property
    def instance_id(self) -> str:
        return self._instance_id

    @property
    def redis_pubsub_active(self) -> bool:
        """Return True only when the Redis Pub/Sub listener is actively subscribed."""
        return self._redis_subscribed

    def configure(self, *, max_connections: int, client_queue_size: int) -> None:
        """Apply runtime limits from application Settings."""
        self._max_connections = max_connections
        self._client_queue_size = client_queue_size

    @property
    def connection_count(self) -> int:
        return sum(len(subs) for subs in self._subscribers.values())

    def subscriber_count(self, match_id: str) -> int:
        return len(self._subscribers.get(match_id, ()))

    async def start(self) -> None:
        """Start the optional Redis Pub/Sub listener task (safe if Redis is absent)."""
        async with self._lock:
            if self._listener_task is not None and not self._listener_task.done():
                return
            self._stop_event = asyncio.Event()
            if self._redis_manager.status == "not_configured" and self._redis_manager.client is None:
                self._redis_subscribed = False
                logger.info(
                    "Redis is not configured; WebSocket hub running in single-instance mode."
                )
                return
            self._listener_task = asyncio.create_task(
                self._redis_listener_loop(),
                name=f"krikbuzz-ws-redis-{self._instance_id[:8]}",
            )

    async def stop(self) -> None:
        """Stop Redis listener cleanly and evict all remaining client subscriptions."""
        async with self._lock:
            task = self._listener_task
            self._listener_task = None
            self._redis_subscribed = False
            self._stop_event.set()
            all_subs = [sub for subs in self._subscribers.values() for sub in subs]
            self._subscribers.clear()

        for sub in all_subs:
            sub.overflowed.set()

        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def subscribe(self, match_id: str) -> ClientSubscription:
        """Register a bounded queue subscription for match_id."""
        async with self._lock:
            if self.connection_count >= self._max_connections:
                raise MaxConnectionsExceededError("Maximum WebSocket connections reached.")
            sub = ClientSubscription(
                match_id=match_id,
                queue=asyncio.Queue(maxsize=self._client_queue_size),
            )
            self._subscribers[match_id].add(sub)
            return sub

    async def unsubscribe(self, match_id: str, sub: ClientSubscription) -> None:
        """Remove a client subscription and release empty match buckets."""
        async with self._lock:
            subs = self._subscribers.get(match_id)
            if subs is not None:
                subs.discard(sub)
                if not subs:
                    self._subscribers.pop(match_id, None)

    async def dispatch_local(self, match_id: str, event: dict[str, Any]) -> int:
        """Fan out an event to local match subscribers without blocking on slow clients.

        Returns the number of subscribers that received the event.
        """
        async with self._lock:
            subs = list(self._subscribers.get(match_id, ()))

        delivered = 0
        slow_subs: list[ClientSubscription] = []
        for sub in subs:
            if sub.overflowed.is_set():
                slow_subs.append(sub)
                continue
            try:
                sub.queue.put_nowait(event)
                delivered += 1
            except asyncio.QueueFull:
                sub.overflowed.set()
                slow_subs.append(sub)
                logger.warning(
                    "Evicting slow WebSocket client on match '%s' (queue full).",
                    match_id,
                )

        if slow_subs:
            async with self._lock:
                bucket = self._subscribers.get(match_id)
                if bucket is not None:
                    for sub in slow_subs:
                        bucket.discard(sub)
                    if not bucket:
                        self._subscribers.pop(match_id, None)

        return delivered

    async def publish_ball(self, match_id: str, event: dict[str, Any]) -> bool:
        """Deliver a committed ball event locally and replicate via Redis Pub/Sub.

        Returns True if Redis publish succeeded, False if operating single-instance only.
        """
        return await self.publish_event(match_id, event)

    async def publish_commentary(self, match_id: str, event: dict[str, Any]) -> bool:
        """Deliver a persisted commentary event locally and replicate via Redis Pub/Sub."""
        return await self.publish_event(match_id, event)

    async def publish_event(self, match_id: str, event: dict[str, Any]) -> bool:
        """Deliver an event locally and replicate via Redis Pub/Sub with origin tagging."""
        await self.dispatch_local(match_id, event)

        client = self._redis_manager.client if self._redis_manager.is_connected else None
        if client is None:
            return False

        envelope = json.dumps({**event, "_origin": self._instance_id})
        try:
            await client.publish(match_channel(match_id), envelope)
            return True
        except (RedisError, OSError, TimeoutError) as exc:
            self._redis_manager.mark_connection_failed(
                failed_client=client,
                reason=type(exc).__name__,
            )
            logger.warning(
                "Redis Pub/Sub publish failed for match '%s' (%s); local delivery succeeded.",
                match_id,
                type(exc).__name__,
            )
            return False

    async def _handle_redis_message(self, message: dict[str, Any]) -> None:
        if message.get("type") != "pmessage":
            return
        raw_channel = message.get("channel")
        raw_data = message.get("data")
        if not isinstance(raw_channel, str) or not isinstance(raw_data, str):
            return
        if not raw_channel.startswith(CHANNEL_PREFIX):
            return
        match_id = raw_channel[len(CHANNEL_PREFIX) :]
        try:
            parsed = json.loads(raw_data)
        except ValueError:
            logger.warning("Ignoring malformed Redis Pub/Sub message on match '%s'.", match_id)
            return
        if not isinstance(parsed, dict):
            return
        if parsed.pop("_origin", None) == self._instance_id:
            return
        await self.dispatch_local(match_id, parsed)

    async def _redis_listener_loop(self) -> None:
        backoff = 2.0
        while not self._stop_event.is_set():
            client = self._redis_manager.client
            if client is None or not self._redis_manager.is_connected:
                self._redis_subscribed = False
                try:
                    connected = await self._redis_manager.ensure_connected()
                except Exception as exc:
                    logger.warning(
                        "Redis reconnect check failed in WS hub (%s).",
                        type(exc).__name__,
                    )
                    connected = False
                if not connected or self._redis_manager.client is None:
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                    except asyncio.TimeoutError:
                        backoff = min(backoff * 2, 15.0)
                        continue
                    break
                client = self._redis_manager.client

            pubsub = client.pubsub()
            try:
                await pubsub.psubscribe(CHANNEL_PATTERN)
                self._redis_subscribed = True
                backoff = 2.0
                logger.info("Subscribed to Redis Pub/Sub pattern '%s'.", CHANNEL_PATTERN)

                while not self._stop_event.is_set():
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=True,
                        timeout=1.0,
                    )
                    if message is not None:
                        await self._handle_redis_message(message)
            except asyncio.CancelledError:
                raise
            except (RedisError, OSError, TimeoutError) as exc:
                self._redis_subscribed = False
                self._redis_manager.mark_connection_failed(
                    failed_client=client,
                    reason=type(exc).__name__,
                )
                logger.warning(
                    "Redis Pub/Sub listener error (%s); retrying in %.1fs.",
                    type(exc).__name__,
                    backoff,
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    backoff = min(backoff * 2, 15.0)
            finally:
                self._redis_subscribed = False
                try:
                    await pubsub.punsubscribe(CHANNEL_PATTERN)
                except (RedisError, OSError, TimeoutError):
                    pass
                try:
                    await pubsub.aclose()
                except (RedisError, OSError, TimeoutError):
                    pass


live_event_hub = LiveEventHub()


def get_live_event_hub() -> LiveEventHub:
    """Return the shared application LiveEventHub instance."""
    return live_event_hub
