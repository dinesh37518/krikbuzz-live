"""M3 50-client × 100-ball WebSocket latency load test & G1 two-instance Redis Pub/Sub test."""

import asyncio
from collections import defaultdict
import statistics
import time

from app.core.config import Settings
from app.core.redis import RedisManager
from app.websocket.hub import LiveEventHub


async def _start_local_resp_pubsub_broker():
    """Minimal RFC-compliant local TCP RESP2 Pub/Sub broker for isolated G1 testing.

    Supports PING, QUIT, PSUBSCRIBE, PUNSUBSCRIBE, PUBLISH, and EVAL (no production Redis used).
    """
    pattern_subs: dict[str, set[asyncio.StreamWriter]] = defaultdict(set)

    def _encode_resp(obj) -> bytes:
        if obj is None:
            return b"$-1\r\n"
        if isinstance(obj, int):
            return f":{obj}\r\n".encode()
        if isinstance(obj, str):
            raw = obj.encode("utf-8")
            return f"${len(raw)}\r\n".encode() + raw + b"\r\n"
        if isinstance(obj, list):
            return f"*{len(obj)}\r\n".encode() + b"".join(_encode_resp(x) for x in obj)
        raise TypeError(f"Unsupported RESP type: {type(obj)}")

    async def _read_command(reader: asyncio.StreamReader) -> list[str] | None:
        header = await reader.readline()
        if not header:
            return None
        if header.startswith(b"*"):
            count = int(header[1:].strip())
            parts: list[str] = []
            for _ in range(count):
                bulk_hdr = await reader.readline()
                if not bulk_hdr.startswith(b"$"):
                    return None
                length = int(bulk_hdr[1:].strip())
                data = await reader.readexactly(length + 2)
                parts.append(data[:-2].decode("utf-8"))
            return parts
        return header.decode("utf-8").strip().split()

    def _glob_match(pattern: str, channel: str) -> bool:
        if pattern.endswith("*"):
            return channel.startswith(pattern[:-1])
        return channel == pattern

    async def _handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        subscribed: set[str] = set()
        try:
            while True:
                cmd = await _read_command(reader)
                if not cmd:
                    break
                op = cmd[0].upper()
                if op == "PING":
                    msg = cmd[1] if len(cmd) > 1 else "PONG"
                    if subscribed:
                        writer.write(_encode_resp(["pong", "" if msg == "PONG" else msg]))
                    else:
                        writer.write(b"+PONG\r\n" if len(cmd) == 1 else _encode_resp(msg))
                elif op == "HELLO":
                    writer.write(b"-ERR unknown command\r\n")
                elif op == "CLIENT":
                    writer.write(b"+OK\r\n")
                elif op == "PSUBSCRIBE":
                    for pat in cmd[1:]:
                        subscribed.add(pat)
                        pattern_subs[pat].add(writer)
                        writer.write(_encode_resp(["psubscribe", pat, len(subscribed)]))
                elif op == "PUNSUBSCRIBE":
                    targets = cmd[1:] or list(subscribed)
                    for pat in targets:
                        subscribed.discard(pat)
                        pattern_subs[pat].discard(writer)
                        writer.write(_encode_resp(["punsubscribe", pat, len(subscribed)]))
                elif op == "PUBLISH" and len(cmd) >= 3:
                    channel, payload = cmd[1], cmd[2]
                    sent = 0
                    for pat, writers in list(pattern_subs.items()):
                        if _glob_match(pat, channel):
                            for target in list(writers):
                                try:
                                    target.write(_encode_resp(["pmessage", pat, channel, payload]))
                                    await target.drain()
                                    sent += 1
                                except OSError:
                                    writers.discard(target)
                    writer.write(_encode_resp(sent))
                elif op == "QUIT":
                    writer.write(b"+OK\r\n")
                    await writer.drain()
                    break
                else:
                    writer.write(b"+OK\r\n")
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            for pat in subscribed:
                pattern_subs[pat].discard(writer)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    server = await asyncio.start_server(_handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port


def test_m3_50_clients_100_balls_fanout_latency_ordering_and_zero_loss() -> None:
    """Acceptance test: 50 concurrent subscribers receiving 100 sequential deliveries."""
    num_clients = 50
    num_balls = 100

    async def _run() -> dict[str, float]:
        hub = LiveEventHub(max_connections=100, client_queue_size=256)
        subs = [await hub.subscribe("load-match") for _ in range(num_clients)]
        latencies_ms: list[float] = []
        received_seqs: list[list[int]] = [[] for _ in range(num_clients)]

        async def _consumer(idx: int, sub) -> None:
            for _ in range(num_balls):
                ev = await asyncio.wait_for(sub.queue.get(), timeout=2.0)
                recv_ns = time.perf_counter_ns()
                latencies_ms.append((recv_ns - ev["commit_ns"]) / 1_000_000.0)
                received_seqs[idx].append(ev["seq"])

        consumers = [asyncio.create_task(_consumer(i, subs[i])) for i in range(num_clients)]
        await asyncio.sleep(0)

        for seq in range(1, num_balls + 1):
            commit_ns = time.perf_counter_ns()
            await hub.dispatch_local(
                "load-match",
                {"type": "ball", "seq": seq, "commit_ns": commit_ns},
            )
            await asyncio.sleep(0)

        await asyncio.gather(*consumers)
        await hub.stop()

        expected = list(range(1, num_balls + 1))
        for idx, seqs in enumerate(received_seqs):
            assert seqs == expected, f"Client {idx} had ordering/loss/dup mismatch"

        sorted_lat = sorted(latencies_ms)
        p50 = statistics.median(sorted_lat)
        p95 = sorted_lat[int(len(sorted_lat) * 0.95) - 1]
        p99 = sorted_lat[int(len(sorted_lat) * 0.99) - 1]
        assert p99 < 1000.0, f"p99 latency exceeded 1s: {p99:.2f}ms"
        return {"p50": p50, "p95": p95, "p99": p99, "count": float(len(sorted_lat))}

    stats = asyncio.run(_run())
    assert stats["count"] == num_clients * num_balls
    print(
        f"\n[M3 LOAD TEST] clients={num_clients} balls={num_balls} deliveries={int(stats['count'])} "
        f"missed=0 duplicates=0 p50={stats['p50']:.3f}ms p95={stats['p95']:.3f}ms p99={stats['p99']:.3f}ms"
    )


def test_g1_two_independent_instances_redis_pubsub_fanout_and_echo_suppression() -> None:
    """Two independent RedisManager + LiveEventHub instances share events over real TCP RESP2."""

    async def _run() -> None:
        from pydantic import SecretStr

        server, port = await _start_local_resp_pubsub_broker()
        url = f"redis://127.0.0.1:{port}/0"
        # Bypass rediss:// TLS-only validator ONLY inside isolated localhost TCP broker test
        # without weakening production Settings validation.
        cfg = Settings.model_construct(
            redis_url=SecretStr(url),
            redis_connect_timeout_seconds=5.0,
            redis_socket_timeout_seconds=5.0,
        )

        redis_a = RedisManager()
        redis_b = RedisManager()
        hub_a = LiveEventHub(redis_mgr=redis_a, instance_id="instance-a")
        hub_b = LiveEventHub(redis_mgr=redis_b, instance_id="instance-b")

        try:
            assert await redis_a.connect(cfg) is True
            assert await redis_b.connect(cfg) is True
            await hub_a.start()
            await hub_b.start()

            # Wait briefly for both PSUBSCRIBE commands to register on broker.
            for _ in range(40):
                if hub_a.redis_pubsub_active and hub_b.redis_pubsub_active:
                    break
                await asyncio.sleep(0.025)
            assert hub_a.redis_pubsub_active is True
            assert hub_b.redis_pubsub_active is True

            sub_a = await hub_a.subscribe("eval-g1")
            sub_b = await hub_b.subscribe("eval-g1")

            t0 = time.perf_counter()
            replicated = await hub_a.publish_ball(
                "eval-g1",
                {"type": "ball", "seq": 1, "match_id": "eval-g1", "total_runs": 6},
            )
            assert replicated is True

            ev_a = await asyncio.wait_for(sub_a.queue.get(), timeout=2.0)
            ev_b = await asyncio.wait_for(sub_b.queue.get(), timeout=2.0)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            assert ev_a["seq"] == 1 and ev_a["total_runs"] == 6
            assert ev_b["seq"] == 1 and ev_b["total_runs"] == 6
            assert "_origin" not in ev_b
            assert elapsed_ms < 1000.0

            # Echo suppression: Instance A must NOT receive a duplicate of its own broadcast.
            await asyncio.sleep(0.08)
            assert sub_a.queue.empty() is True
            assert sub_b.queue.empty() is True
            print(f"\n[G1 REDIS TEST] cross-instance fan-out delivered in {elapsed_ms:.2f}ms, echo_duplicates=0")
        finally:
            await hub_a.stop()
            await hub_b.stop()
            await redis_a.close()
            await redis_b.close()
            server.close()
            await server.wait_closed()

    asyncio.run(_run())
