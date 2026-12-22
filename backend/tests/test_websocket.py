"""Isolated tests for WS ticket auth, gap-free replay, Redis Pub/Sub, and backpressure."""

import asyncio
from datetime import datetime, timezone
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect

from app.core.config import Settings, get_settings
from app.core.redis import RedisManager
from app.core.security import create_access_token, hash_password
from app.db.base import Base
from app.db.session import DatabaseManager, get_db
from app.main import app
from app.models import Ball, Innings, Match, Team, User
from app.services.matches import to_ball_response
from app.services.simulator import DeliveryOutcome, generate_next_demo_ball
from app.websocket.hub import LiveEventHub, MaxConnectionsExceededError, build_ball_event, match_channel
from app.websocket.tickets import WsTicketStore

TEST_SECRET = "krikbuzz-phase05-test-secret-key-at-least-32-chars!"


def _create_test_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    return engine, factory


def _seed_env(factory: sessionmaker[Session], *, ball_count: int = 0):
    scheduled = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    with factory() as db:
        kbs = Team(name="Krikbuzz Strikers", short_name="KBS")
        ntc = Team(name="Neon Titans", short_name="NTC")
        db.add_all([kbs, ntc])
        db.flush()

        demo = Match(
            id="demo",
            home_team_id=kbs.id,
            away_team_id=ntc.id,
            competition_name="Krikbuzz Demo Series",
            venue="Krikbuzz Digital Arena",
            match_status="live",
            current_innings=1,
            overs_limit=20,
            scheduled_at=scheduled,
        )
        db.add(demo)
        db.flush()

        inn1 = Innings(
            match_id="demo",
            innings_number=1,
            batting_team_id=kbs.id,
            bowling_team_id=ntc.id,
        )
        inn2 = Innings(
            match_id="demo",
            innings_number=2,
            batting_team_id=ntc.id,
            bowling_team_id=kbs.id,
        )
        db.add_all([inn1, inn2])
        db.flush()

        for seq in range(1, ball_count + 1):
            db.add(
                Ball(
                    match_id="demo",
                    innings_id=inn1.id,
                    sequence_number=seq,
                    over_number=(seq - 1) // 6,
                    ball_in_over=((seq - 1) % 6) + 1,
                    batsman_runs=1,
                    extras=0,
                    total_runs=1,
                    is_legal_delivery=True,
                    striker_name="Aarav Demo",
                    non_striker_name="Vihaan Demo",
                    bowler_name="Varun Demo",
                    is_simulated=True,
                )
            )

        fan = User(
            name="Fan",
            email="fan@example.com",
            password_hash=hash_password("secure-password"),
            role="fan",
            is_active=True,
        )
        admin = User(
            name="Admin",
            email="admin@example.com",
            password_hash=hash_password("secure-password"),
            role="admin",
            is_active=True,
        )
        db.add_all([fan, admin])
        db.commit()
        return inn1.id, fan.id, admin.id


def _make_fake_db_manager(factory: sessionmaker[Session]) -> DatabaseManager:
    mgr = MagicMock(spec=DatabaseManager)
    mgr.create_session.side_effect = factory
    return mgr


def _override_db(factory: sessionmaker[Session]):
    def _dep():
        with factory() as db:
            yield db

    return _dep


def _mint_ticket(client: TestClient, jwt_token: str, match_id: str | None = "demo") -> str:
    body = {"match_id": match_id} if match_id is not None else {}
    resp = client.post(
        "/api/auth/ws-ticket",
        json=body,
        headers={"Authorization": f"Bearer {jwt_token}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["expires_in"] == 30
    return data["ticket"]


def test_ws_ticket_is_single_use_match_bound_and_supports_expiry() -> None:
    async def _run() -> None:
        mock_redis = MagicMock(spec=RedisManager)
        mock_redis.is_connected = False
        mock_redis.client = None
        store = WsTicketStore(redis_mgr=mock_redis)

        with _create_test_db()[0].connect():
            pass
        engine, factory = _create_test_db()
        _, fan_id, _ = _seed_env(factory)
        engine.dispose()

        ticket = await store.issue(user_id=fan_id, role="fan", ttl_seconds=30, match_id="demo")
        assert await store.consume(ticket, match_id="wrong-match") is None
        # Re-issue and consume once; second consume fails (single-use).
        ticket2 = await store.issue(user_id=fan_id, role="fan", ttl_seconds=30, match_id="demo")
        consumed = await store.consume(ticket2, match_id="demo")
        assert consumed is not None and consumed.user_id == fan_id
        assert await store.consume(ticket2, match_id="demo") is None

        # Expired ticket rejected.
        expired = await store.issue(user_id=fan_id, role="fan", ttl_seconds=-1, match_id="demo")
        assert await store.consume(expired, match_id="demo") is None

    asyncio.run(_run())


def test_ws_auth_validation_and_role_handling() -> None:
    engine, factory = _create_test_db()
    _, fan_id, admin_id = _seed_env(factory, ball_count=0)
    cfg = Settings(_env_file=None, secret_key=TEST_SECRET)
    fan_jwt = create_access_token(fan_id, "fan", settings=cfg)
    admin_jwt = create_access_token(admin_id, "admin", settings=cfg)
    fake_db = _make_fake_db_manager(factory)
    local_hub = LiveEventHub(redis_mgr=MagicMock(is_connected=False, client=None))
    local_tickets = WsTicketStore(redis_mgr=MagicMock(is_connected=False, client=None))

    app.dependency_overrides[get_db] = _override_db(factory)
    try:
        with (
            patch("app.api.dependencies.get_settings", return_value=cfg),
            patch("app.api.auth.get_settings", return_value=cfg),
            patch("app.api.auth.ws_ticket_store", local_tickets),
            patch("app.websocket.ws.ws_ticket_store", local_tickets),
            patch("app.websocket.ws.database_manager", fake_db),
            patch("app.websocket.ws.live_event_hub", local_hub),
        ):
            client = TestClient(app)

            # Ticket endpoint requires auth
            assert client.post("/api/auth/ws-ticket", json={"match_id": "demo"}).status_code == 401

            # Unauthenticated WS rejected (no ticket)
            with pytest.raises(WebSocketDisconnect) as exc:
                with client.websocket_connect("/ws?matchId=demo&since=0"):
                    pass
            assert exc.value.code == 1008

            # Invalid sequence rejected
            bad_seq_ticket = _mint_ticket(client, fan_jwt, "demo")
            with pytest.raises(WebSocketDisconnect) as exc:
                with client.websocket_connect(f"/ws?matchId=demo&since=-1&ticket={bad_seq_ticket}"):
                    pass
            assert exc.value.code == 1008

            # Unknown match rejected
            unknown_ticket = _mint_ticket(client, fan_jwt, "unknown")
            with pytest.raises(WebSocketDisconnect) as exc:
                with client.websocket_connect(f"/ws?matchId=unknown&since=0&ticket={unknown_ticket}"):
                    pass
            assert exc.value.code == 1008

            # Fan & admin both connect cleanly with single-use tickets
            for jwt_tok in (fan_jwt, admin_jwt):
                ticket = _mint_ticket(client, jwt_tok, "demo")
                with client.websocket_connect(f"/ws?matchId=demo&since=0&ticket={ticket}"):
                    assert local_hub.subscriber_count("demo") == 1
                # Cleanup verified on disconnect
                assert local_hub.subscriber_count("demo") == 0

                # Reusing consumed ticket is rejected
                with pytest.raises(WebSocketDisconnect) as exc:
                    with client.websocket_connect(f"/ws?matchId=demo&since=0&ticket={ticket}"):
                        pass
                assert exc.value.code == 1008
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_ws_replays_missed_balls_in_order_and_delivers_live_committed_ball() -> None:
    engine, factory = _create_test_db()
    _, fan_id, admin_id = _seed_env(factory, ball_count=3)
    cfg = Settings(_env_file=None, secret_key=TEST_SECRET)
    fan_jwt = create_access_token(fan_id, "fan", settings=cfg)
    admin_jwt = create_access_token(admin_id, "admin", settings=cfg)
    fake_db = _make_fake_db_manager(factory)
    local_hub = LiveEventHub(redis_mgr=MagicMock(is_connected=False, client=None))
    local_tickets = WsTicketStore(redis_mgr=MagicMock(is_connected=False, client=None))

    app.dependency_overrides[get_db] = _override_db(factory)
    try:
        with (
            patch("app.api.dependencies.get_settings", return_value=cfg),
            patch("app.api.auth.get_settings", return_value=cfg),
            patch("app.api.auth.ws_ticket_store", local_tickets),
            patch("app.websocket.ws.ws_ticket_store", local_tickets),
            patch("app.websocket.ws.database_manager", fake_db),
            patch("app.websocket.ws.live_event_hub", local_hub),
            patch("app.api.matches.live_event_hub", local_hub),
        ):
            client = TestClient(app)
            ticket = _mint_ticket(client, fan_jwt, "demo")
            with client.websocket_connect(f"/ws?matchId=demo&since=1&ticket={ticket}") as ws:
                # Replays strictly seq 2 and 3 in ascending order
                ev2 = ws.receive_json()
                ev3 = ws.receive_json()
                assert ev2["type"] == "ball" and ev2["seq"] == 2
                assert ev3["type"] == "ball" and ev3["seq"] == 3

                # Trigger committed delivery via admin endpoint and measure delivery latency
                t0 = time.perf_counter()
                step = client.post(
                    "/api/matches/demo/simulate",
                    json={"action": "step"},
                    headers={"Authorization": f"Bearer {admin_jwt}"},
                )
                assert step.status_code == 200
                ev4 = ws.receive_json()
                latency_ms = (time.perf_counter() - t0) * 1000
                assert ev4["type"] == "ball" and ev4["seq"] == 4
                assert ev4["is_simulated"] is True
                assert latency_ms < 1000.0
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_ws_subscribe_before_replay_deduplicates_and_fills_gaps() -> None:
    engine, factory = _create_test_db()
    inn1_id, fan_id, _ = _seed_env(factory, ball_count=2)
    cfg = Settings(_env_file=None, secret_key=TEST_SECRET)
    fan_jwt = create_access_token(fan_id, "fan", settings=cfg)
    fake_db = _make_fake_db_manager(factory)
    local_hub = LiveEventHub(redis_mgr=MagicMock(is_connected=False, client=None))
    local_tickets = WsTicketStore(redis_mgr=MagicMock(is_connected=False, client=None))

    from app.websocket.ws import _fetch_replay_batch as real_fetch_replay

    def _race_fetch_replay(match_id: str, since: int):
        # Simulate concurrent commits & duplicate live broadcasts arriving DURING replay.
        hwm, batch = real_fetch_replay(match_id, since)
        with factory() as db:
            r3 = generate_next_demo_ball(
                db, "demo", outcome_generator=lambda _r: DeliveryOutcome(batsman_runs=4)
            )
            r4 = generate_next_demo_ball(
                db, "demo", outcome_generator=lambda _r: DeliveryOutcome(batsman_runs=6)
            )
            assert r3 is not None and r4 is not None
            ev3 = build_ball_event(to_ball_response(r3.ball, r3.innings_number))
            ev4 = build_ball_event(to_ball_response(r4.ball, r4.innings_number))

        # Push duplicate of seq=2 (already in replay), skip pushing seq=3 (tests gap backfill!),
        # and push duplicate seq=4!
        sub_list = list(local_hub._subscribers.get(match_id, ()))
        for sub in sub_list:
            sub.queue.put_nowait(batch[-1])  # duplicate seq=2
            sub.queue.put_nowait(ev4)  # out-of-order ahead of seq=3 -> triggers gap backfill
            sub.queue.put_nowait(ev4)  # duplicate seq=4
        _ = ev3
        return hwm, batch

    app.dependency_overrides[get_db] = _override_db(factory)
    try:
        with (
            patch("app.api.dependencies.get_settings", return_value=cfg),
            patch("app.api.auth.get_settings", return_value=cfg),
            patch("app.api.auth.ws_ticket_store", local_tickets),
            patch("app.websocket.ws.ws_ticket_store", local_tickets),
            patch("app.websocket.ws.database_manager", fake_db),
            patch("app.websocket.ws.live_event_hub", local_hub),
            patch("app.websocket.ws._fetch_replay_batch", side_effect=_race_fetch_replay),
        ):
            client = TestClient(app)
            ticket = _mint_ticket(client, fan_jwt, "demo")
            with client.websocket_connect(f"/ws?matchId=demo&since=0&ticket={ticket}") as ws:
                received = [ws.receive_json()["seq"] for _ in range(4)]
                assert received == [1, 2, 3, 4]
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_ws_emits_explicit_gap_event_when_sequence_missing_in_db() -> None:
    engine, factory = _create_test_db()
    inn1_id, fan_id, _ = _seed_env(factory, ball_count=1)
    # Intentionally insert seq=3 (leaving seq=2 absent in DB) to verify explicit gap detection.
    with factory() as db:
        db.add(
            Ball(
                match_id="demo",
                innings_id=inn1_id,
                sequence_number=3,
                over_number=0,
                ball_in_over=2,
                batsman_runs=2,
                extras=0,
                total_runs=2,
                is_legal_delivery=True,
                is_simulated=True,
            )
        )
        db.commit()

    cfg = Settings(_env_file=None, secret_key=TEST_SECRET)
    fan_jwt = create_access_token(fan_id, "fan", settings=cfg)
    fake_db = _make_fake_db_manager(factory)
    local_hub = LiveEventHub(redis_mgr=MagicMock(is_connected=False, client=None))
    local_tickets = WsTicketStore(redis_mgr=MagicMock(is_connected=False, client=None))

    app.dependency_overrides[get_db] = _override_db(factory)
    try:
        with (
            patch("app.api.dependencies.get_settings", return_value=cfg),
            patch("app.api.auth.get_settings", return_value=cfg),
            patch("app.api.auth.ws_ticket_store", local_tickets),
            patch("app.websocket.ws.ws_ticket_store", local_tickets),
            patch("app.websocket.ws.database_manager", fake_db),
            patch("app.websocket.ws.live_event_hub", local_hub),
        ):
            client = TestClient(app)
            ticket = _mint_ticket(client, fan_jwt, "demo")
            with client.websocket_connect(f"/ws?matchId=demo&since=0&ticket={ticket}") as ws:
                ev1 = ws.receive_json()
                gap = ws.receive_json()
                ev3 = ws.receive_json()
                assert ev1["type"] == "ball" and ev1["seq"] == 1
                assert gap == {
                    "type": "gap",
                    "match_id": "demo",
                    "expected_seq": 2,
                    "received_seq": 3,
                }
                assert ev3["type"] == "ball" and ev3["seq"] == 3
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_redis_pubsub_cross_instance_delivery_and_fallback() -> None:
    async def _run() -> None:
        mock_redis_a = AsyncMock()
        mgr_a = MagicMock(spec=RedisManager)
        mgr_a.is_connected = True
        mgr_a.client = mock_redis_a

        mgr_b = MagicMock(spec=RedisManager)
        mgr_b.is_connected = True
        mgr_b.client = AsyncMock()

        hub_a = LiveEventHub(redis_mgr=mgr_a, instance_id="instance-a")
        hub_b = LiveEventHub(redis_mgr=mgr_b, instance_id="instance-b")

        sub_a = await hub_a.subscribe("demo")
        sub_b = await hub_b.subscribe("demo")
        sub_other = await hub_b.subscribe("other-match")

        event = {"type": "ball", "seq": 10, "total_runs": 4}
        published = await hub_a.publish_ball("demo", event)
        assert published is True
        # Instance A receives locally immediately
        assert sub_a.queue.get_nowait()["seq"] == 10

        # Capture published payload & forward to Instance B listener handler
        channel_arg, raw_payload = mock_redis_a.publish.call_args.args
        assert channel_arg == match_channel("demo")
        pmessage = {"type": "pmessage", "channel": channel_arg, "data": raw_payload}

        # Origin filtering prevents duplicate delivery on Instance A
        await hub_a._handle_redis_message(pmessage)
        assert sub_a.queue.empty()

        # Instance B receives replicated event on match 'demo' ONLY (channel isolation!)
        await hub_b._handle_redis_message(pmessage)
        received_b = sub_b.queue.get_nowait()
        assert received_b == {"type": "ball", "seq": 10, "total_runs": 4}
        assert sub_other.queue.empty()

        # Redis failure falls back cleanly to single-instance local delivery
        mock_redis_a.publish.side_effect = RedisConnectionError("redis down")
        event2 = {"type": "ball", "seq": 11, "total_runs": 6}
        published2 = await hub_a.publish_ball("demo", event2)
        assert published2 is False
        assert sub_a.queue.get_nowait()["seq"] == 11

        await hub_a.stop()
        await hub_b.stop()
        assert hub_a.connection_count == 0
        assert hub_b.connection_count == 0

    asyncio.run(_run())


def test_slow_client_eviction_and_max_connections_and_replay_benchmark() -> None:
    async def _run() -> None:
        mgr = MagicMock(spec=RedisManager)
        mgr.is_connected = False
        mgr.client = None
        hub = LiveEventHub(redis_mgr=mgr, max_connections=2, client_queue_size=2)

        slow = await hub.subscribe("demo")
        fast = await hub.subscribe("demo")
        with pytest.raises(MaxConnectionsExceededError):
            await hub.subscribe("demo")

        # Fill both queues (size 2), then drain fast only, then publish a 3rd event.
        await hub.dispatch_local("demo", {"type": "ball", "seq": 1})
        await hub.dispatch_local("demo", {"type": "ball", "seq": 2})
        assert fast.queue.get_nowait()["seq"] == 1
        assert fast.queue.get_nowait()["seq"] == 2

        await hub.dispatch_local("demo", {"type": "ball", "seq": 3})
        # Slow client evicted cleanly without blocking fast client!
        assert slow.overflowed.is_set() is True
        assert fast.overflowed.is_set() is False
        assert fast.queue.get_nowait()["seq"] == 3
        assert hub.subscriber_count("demo") == 1

        await hub.stop()
        assert fast.overflowed.is_set() is True
        assert hub.connection_count == 0

    asyncio.run(_run())

    # Replay benchmark: 120 balls (full 20-over innings)
    engine, factory = _create_test_db()
    _, fan_id, _ = _seed_env(factory, ball_count=120)
    cfg = Settings(_env_file=None, secret_key=TEST_SECRET)
    fan_jwt = create_access_token(fan_id, "fan", settings=cfg)
    fake_db = _make_fake_db_manager(factory)
    local_hub = LiveEventHub(redis_mgr=MagicMock(is_connected=False, client=None))
    local_tickets = WsTicketStore(redis_mgr=MagicMock(is_connected=False, client=None))
    app.dependency_overrides[get_db] = _override_db(factory)
    try:
        with (
            patch("app.api.dependencies.get_settings", return_value=cfg),
            patch("app.api.auth.get_settings", return_value=cfg),
            patch("app.api.auth.ws_ticket_store", local_tickets),
            patch("app.websocket.ws.ws_ticket_store", local_tickets),
            patch("app.websocket.ws.database_manager", fake_db),
            patch("app.websocket.ws.live_event_hub", local_hub),
        ):
            client = TestClient(app)
            ticket = _mint_ticket(client, fan_jwt, "demo")
            t0 = time.perf_counter()
            with client.websocket_connect(f"/ws?matchId=demo&since=0&ticket={ticket}") as ws:
                seqs = [ws.receive_json()["seq"] for _ in range(120)]
            elapsed_ms = (time.perf_counter() - t0) * 1000
            assert seqs == list(range(1, 121))
            assert elapsed_ms < 2000.0
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
