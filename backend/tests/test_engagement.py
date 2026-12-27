"""Tests for Phase 09.1 bucket predictions (10/3/0), fail-closed chat moderation, Lua RL, and WS dedup."""

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.security import create_access_token, hash_password
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import Ball, ChatMessage, Innings, Match, Prediction, Team, User
from app.services.ai_match import AskRateLimiter
from app.services.gemini import (
    GeminiClient,
    GeminiRateLimitError,
    GeminiTimeoutError,
    GeminiUnavailableError,
)
from app.services.predictions import (
    DuplicatePredictionError,
    calculate_bucket_points,
    create_prediction,
    runs_to_bucket,
    score_completed_overs,
)
from app.websocket.hub import LiveEventHub
from app.websocket.ws import _emit_ordered_event

TEST_SECRET = "krikbuzz-phase091-test-secret-key-at-least-32-chars!"
FAKE_GEMINI_KEY = "AIzaFakeGeminiPhase091KeyNeverExpose000000000"


def _create_test_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _enable_fks(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    return engine, factory


def _seed(factory: sessionmaker[Session]):
    with factory() as db:
        kbs = Team(name="Krikbuzz Strikers", short_name="KBS")
        ntc = Team(name="Neon Titans", short_name="NTC")
        db.add_all([kbs, ntc])
        db.flush()

        match = Match(
            id="demo",
            home_team_id=kbs.id,
            away_team_id=ntc.id,
            competition_name="Krikbuzz Demo Series",
            venue="Krikbuzz Arena",
            match_status="live",
            current_innings=1,
            overs_limit=20,
            scheduled_at=datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc),
        )
        db.add(match)
        db.flush()

        inn1 = Innings(
            match_id="demo",
            innings_number=1,
            batting_team_id=kbs.id,
            bowling_team_id=ntc.id,
        )
        db.add(inn1)
        db.flush()

        # Ball 1 in over 0 (Over 1) already bowled -> open over is 1-based Over 2.
        db.add(
            Ball(
                match_id="demo",
                innings_id=inn1.id,
                sequence_number=1,
                over_number=0,
                ball_in_over=1,
                batsman_runs=2,
                extras=0,
                total_runs=2,
                is_legal_delivery=True,
                is_simulated=True,
            )
        )

        fan1 = User(
            name="Asha",
            email="asha@example.com",
            password_hash=hash_password("secure-password"),
            role="fan",
            is_active=True,
        )
        fan2 = User(
            name="Bala",
            email="bala@example.com",
            password_hash=hash_password("secure-password"),
            role="fan",
            is_active=True,
        )
        fan3 = User(
            name="Chitra",
            email="chitra@example.com",
            password_hash=hash_password("secure-password"),
            role="fan",
            is_active=True,
        )
        admin = User(
            name="ModAdmin",
            email="admin@example.com",
            password_hash=hash_password("secure-password"),
            role="admin",
            is_active=True,
        )
        db.add_all([fan1, fan2, fan3, admin])
        db.commit()
        return inn1.id, fan1.id, fan2.id, fan3.id, admin.id


def _override_db(factory: sessionmaker[Session]):
    def _dep():
        with factory() as db:
            yield db

    return _dep


@pytest.mark.parametrize(
    ("runs", "expected_bucket"),
    [(0, "0-5"), (5, "0-5"), (6, "6-10"), (10, "6-10"), (11, "11+"), (36, "11+")],
)
def test_runs_to_bucket_mapping(runs: int, expected_bucket: str) -> None:
    assert runs_to_bucket(runs) == expected_bucket


@pytest.mark.parametrize(
    ("predicted", "actual", "expected"),
    [
        ("0-5", "0-5", 10),
        ("6-10", "6-10", 10),
        ("11+", "11+", 10),
        ("0-5", "6-10", 3),
        ("6-10", "0-5", 3),
        ("6-10", "11+", 3),
        ("11+", "6-10", 3),
        ("0-5", "11+", 0),
        ("11+", "0-5", 0),
    ],
)
def test_bucket_scoring_rubric_10_3_0(predicted: str, actual: str, expected: int) -> None:
    assert calculate_bucket_points(predicted, actual) == expected


def test_bucket_predictions_contract_scoring_partial_over_void_and_leaderboard() -> None:
    engine, factory = _create_test_db()
    inn1_id, fan1_id, fan2_id, fan3_id, _ = _seed(factory)
    cfg = Settings(_env_file=None, secret_key=TEST_SECRET)
    h1 = {"Authorization": f"Bearer {create_access_token(fan1_id, 'fan', settings=cfg)}"}
    h2 = {"Authorization": f"Bearer {create_access_token(fan2_id, 'fan', settings=cfg)}"}
    h3 = {"Authorization": f"Bearer {create_access_token(fan3_id, 'fan', settings=cfg)}"}

    app.dependency_overrides[get_db] = _override_db(factory)
    try:
        with patch("app.api.dependencies.get_settings", return_value=cfg):
            client = TestClient(app)

            assert client.get("/api/matches/demo/predictions").status_code == 401

            listing = client.get("/api/matches/demo/predictions", headers=h1)
            assert listing.status_code == 200
            assert listing.json()["current_innings"] == 1
            assert listing.json()["open_over"] == 2

            # Legacy integer payload and invalid bucket rejected with 422
            assert (
                client.post(
                    "/api/matches/demo/predictions",
                    json={"predicted_runs": 8},
                    headers=h1,
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/matches/demo/predictions",
                    json={"innings": 1, "over": 2, "bucket": "12-15"},
                    headers=h1,
                ).status_code
                == 422
            )

            # Over 1 already started -> 409
            assert (
                client.post(
                    "/api/matches/demo/predictions",
                    json={"innings": 1, "over": 1, "bucket": "0-5"},
                    headers=h1,
                ).status_code
                == 409
            )

            # Valid bucket submissions for Innings 1, Over 2
            p1 = client.post(
                "/api/matches/demo/predictions",
                json={"innings": 1, "over": 2, "bucket": "6-10"},
                headers=h1,
            )
            assert p1.status_code == 201
            assert p1.json()["innings"] == 1
            assert p1.json()["over"] == 2
            assert p1.json()["bucket"] == "6-10"

            # Duplicate rejected
            assert (
                client.post(
                    "/api/matches/demo/predictions",
                    json={"innings": 1, "over": 2, "bucket": "0-5"},
                    headers=h1,
                ).status_code
                == 409
            )

            # Bala adjacent ('11+' vs actual '6-10' -> 3 pts), Chitra exact ('0-5' -> later Over 3 test)
            assert (
                client.post(
                    "/api/matches/demo/predictions",
                    json={"innings": 1, "over": 2, "bucket": "11+"},
                    headers=h2,
                ).status_code
                == 201
            )
            # For non-adjacent (0-5 vs actual 11+ or 11+ vs 0-5) test Over 3 with partial innings-ending void too
            assert (
                client.post(
                    "/api/matches/demo/predictions",
                    json={"innings": 1, "over": 2, "bucket": "0-5"},
                    headers=h3,
                ).status_code
                == 201
            )
            # Prediction on Over 3 will be incomplete when innings finishes mid-over -> must VOID
            assert (
                client.post(
                    "/api/matches/demo/predictions",
                    json={"innings": 1, "over": 3, "bucket": "0-5"},
                    headers=h1,
                ).status_code
                == 201
            )

            # Complete Over 2 (over_number=1) with 9 runs (1 wide + 6 legal balls = 8 -> bucket '6-10')
            with factory() as db:
                seq = 2
                db.add(
                    Ball(
                        match_id="demo",
                        innings_id=inn1_id,
                        sequence_number=seq,
                        over_number=1,
                        ball_in_over=1,
                        batsman_runs=0,
                        extras=1,
                        total_runs=1,
                        extra_type="wide",
                        is_legal_delivery=False,
                        is_simulated=True,
                    )
                )
                for idx, runs in enumerate([2, 1, 0, 4, 0, 1], start=2):
                    seq += 1
                    db.add(
                        Ball(
                            match_id="demo",
                            innings_id=inn1_id,
                            sequence_number=seq,
                            over_number=1,
                            ball_in_over=idx,
                            batsman_runs=runs,
                            extras=0,
                            total_runs=runs,
                            is_legal_delivery=True,
                            is_simulated=True,
                        )
                    )
                # Incomplete Over 3 (2 legal balls) + mark innings completed
                seq += 1
                db.add(
                    Ball(
                        match_id="demo",
                        innings_id=inn1_id,
                        sequence_number=seq,
                        over_number=2,
                        ball_in_over=1,
                        batsman_runs=1,
                        extras=0,
                        total_runs=1,
                        is_legal_delivery=True,
                        is_simulated=True,
                    )
                )
                inn = db.get(Innings, inn1_id)
                assert inn is not None
                inn.is_completed = True
                db.commit()

                scored = score_completed_overs(db, "demo")
                assert len(scored) == 1
                assert scored[0].over == 2
                assert scored[0].actual_runs == 9
                assert scored[0].actual_bucket == "6-10"
                assert scored[0].scored_count == 3
                # Idempotent: repeat call produces zero events
                assert score_completed_overs(db, "demo") == []

                # Incomplete innings-ending Over 3 MUST be voided (0 pts, actual_runs=None)
                over3_pred = db.scalar(
                    select(Prediction).where(
                        Prediction.user_id == fan1_id,
                        Prediction.target_over_number == 2,
                    )
                )
                assert over3_pred is not None
                assert over3_pred.status == "void"
                assert over3_pred.points_awarded == 0
                assert over3_pred.actual_runs is None

            lb = client.get("/api/matches/demo/leaderboard")
            assert lb.status_code == 200
            entries = lb.json()["entries"]
            # Asha=10 (exact 6-10), Bala=3 (adjacent 11+), Chitra=3 (adjacent 0-5)
            assert [e["user_name"] for e in entries] == ["Asha", "Bala", "Chitra"]
            assert [e["total_points"] for e in entries] == [10, 3, 3]
            assert entries[0]["exact_hits"] == 1
            assert entries[1]["exact_hits"] == 0
            assert "asha@example.com" not in lb.text

            global_lb = client.get("/api/leaderboard")
            assert global_lb.status_code == 200
            assert global_lb.json()["entries"] == entries
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_concurrent_prediction_submission_and_settlement_idempotency(tmp_path) -> None:
    db_file = tmp_path / "concurrent.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 10},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _enable_fks(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    inn1_id, fan1_id, _, _, _ = _seed(factory)

    def _try_submit(_i: int) -> str:
        with factory() as db:
            try:
                create_prediction(db, "demo", fan1_id, innings=1, over=2, bucket="6-10")
                return "created"
            except DuplicatePredictionError:
                return "duplicate"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = sorted(pool.map(_try_submit, range(2)))
        assert outcomes == ["created", "duplicate"]

        with factory() as db:
            for idx in range(1, 7):
                db.add(
                    Ball(
                        match_id="demo",
                        innings_id=inn1_id,
                        sequence_number=idx + 1,
                        over_number=1,
                        ball_in_over=idx,
                        batsman_runs=2,
                        extras=0,
                        total_runs=2,
                        is_legal_delivery=True,
                        is_simulated=True,
                    )
                )
            db.commit()

        # Concurrent/repeated settlement results in exactly 1 scored row with 3 pts (6-10 vs 11+).
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _i: _settle_once(factory), range(2)))
        assert sum(len(ev) for ev in results) == 1

        with factory() as db:
            preds = db.scalars(select(Prediction)).all()
            assert len(preds) == 1
            assert preds[0].status == "scored"
            assert preds[0].actual_bucket == "11+"
            assert preds[0].points_awarded == 3
    finally:
        engine.dispose()


def _settle_once(factory: sessionmaker[Session]):
    with factory() as db:
        return score_completed_overs(db, "demo")


def test_chat_fail_closed_moderation_422_503_admin_review_and_public_isolation() -> None:
    engine, factory = _create_test_db()
    _, fan1_id, _, _, admin_id = _seed(factory)
    cfg = Settings(
        _env_file=None,
        secret_key=TEST_SECRET,
        gemini_api_key=FAKE_GEMINI_KEY,
        chat_rate_limit_per_minute=20,
        chat_rate_limit_max_messages=20,
    )
    h_fan = {"Authorization": f"Bearer {create_access_token(fan1_id, 'fan', settings=cfg)}"}
    h_admin = {"Authorization": f"Bearer {create_access_token(admin_id, 'admin', settings=cfg)}"}
    local_hub = LiveEventHub(redis_mgr=MagicMock(is_connected=False, client=None))
    fresh_rl = AskRateLimiter(redis_mgr=MagicMock(is_connected=False, client=None), key_prefix="chat-rl")
    fake_ai = MagicMock(spec=GeminiClient)

    app.dependency_overrides[get_db] = _override_db(factory)
    try:
        with (
            patch("app.api.dependencies.get_settings", return_value=cfg),
            patch("app.api.engagement.get_settings", return_value=cfg),
            patch("app.api.engagement.gemini_client", fake_ai),
            patch("app.api.engagement.live_event_hub", local_hub),
            patch("app.api.engagement.chat_rate_limiter", fresh_rl),
        ):
            client = TestClient(app)
            sub = asyncio.run(local_hub.subscribe("demo"))

            # 1. Explicit SAFE -> HTTP 201 and broadcast
            fake_ai.generate_text = AsyncMock(return_value=("SAFE", "gemini-3.5-flash-lite"))
            ok = client.post(
                "/api/matches/demo/chat",
                json={"body": "Great bowling spell!"},
                headers=h_fan,
            )
            assert ok.status_code == 201
            assert ok.json()["moderation_status"] == "approved"
            ev = sub.queue.get_nowait()
            assert ev["type"] == "chat"
            assert ev["event_id"].startswith("chat:")

            # 2. Deterministic block (link) -> HTTP 422 and NEVER broadcast
            det = client.post(
                "/api/matches/demo/chat",
                json={"body": "Visit https://spam.example"},
                headers=h_fan,
            )
            assert det.status_code == 422
            assert sub.queue.empty()

            # 3. Gemini UNSAFE -> HTTP 422 and NEVER broadcast
            fake_ai.generate_text = AsyncMock(return_value=("UNSAFE: abusive remark", "gemini-3.5-flash-lite"))
            ai_rej = client.post(
                "/api/matches/demo/chat",
                json={"body": "Mean personal attack"},
                headers=h_fan,
            )
            assert ai_rej.status_code == 422
            assert sub.queue.empty()

            # 4. Gemini timeout / 429 / unavailable / unexpected reply -> fail CLOSED (503, pending_review, NOT broadcast!)
            for side_effect in [
                GeminiTimeoutError("timeout"),
                GeminiRateLimitError("429"),
                GeminiUnavailableError("down"),
            ]:
                fake_ai.generate_text = AsyncMock(side_effect=side_effect)
                held = client.post(
                    "/api/matches/demo/chat",
                    json={"body": "Checking outage handling"},
                    headers=h_fan,
                )
                assert held.status_code == 503
                assert sub.queue.empty()

            fake_ai.generate_text = AsyncMock(return_value=("MAYBE_OKAY", "gemini-3.5-flash-lite"))
            ambig = client.post(
                "/api/matches/demo/chat",
                json={"body": "Ambiguous verdict check"},
                headers=h_fan,
            )
            assert ambig.status_code == 503
            assert sub.queue.empty()

            # 5. Public fan chat history ONLY exposes the 1 approved message (never pending_review or rejected)
            fan_hist = client.get("/api/matches/demo/chat", headers=h_fan)
            assert fan_hist.status_code == 200
            assert len(fan_hist.json()["messages"]) == 1
            assert fan_hist.json()["messages"][0]["moderation_status"] == "approved"

            # 6. Admin sees all rows and approves a pending_review message with audit fields
            admin_overview = client.get("/api/admin/overview", headers=h_admin)
            assert admin_overview.status_code == 200
            held_rows = [
                m for m in admin_overview.json()["flagged_or_removed_messages"]
                if m["moderation_status"] == "pending_review"
            ]
            assert len(held_rows) == 4

            target_id = held_rows[0]["id"]
            # Fan cannot approve their own pending message
            assert (
                client.patch(
                    f"/api/matches/demo/chat/{target_id}",
                    json={"moderation_status": "approved"},
                    headers=h_fan,
                ).status_code
                == 403
            )

            approved_by_admin = client.patch(
                f"/api/matches/demo/chat/{target_id}",
                json={"moderation_status": "approved", "moderation_reason": "Safe banter"},
                headers=h_admin,
            )
            assert approved_by_admin.status_code == 200
            assert approved_by_admin.json()["moderation_status"] == "approved"
            assert approved_by_admin.json()["reviewed_by"] == str(admin_id)
            assert approved_by_admin.json()["reviewed_at"] is not None
            ev_approved = sub.queue.get_nowait()
            assert ev_approved["type"] == "chat"

            # Verify missing GEMINI_API_KEY also fails closed
            cfg_no_key = Settings(
                _env_file=None,
                secret_key=TEST_SECRET,
                gemini_api_key=None,
                chat_rate_limit_per_minute=20,
                chat_rate_limit_max_messages=20,
            )
            with patch("app.api.engagement.get_settings", return_value=cfg_no_key):
                no_key = client.post(
                    "/api/matches/demo/chat",
                    json={"body": "Key unset test"},
                    headers=h_fan,
                )
                assert no_key.status_code == 503
                assert sub.queue.empty()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_atomic_redis_lua_rate_limiter_and_memory_fallback() -> None:
    async def _run() -> None:
        mock_client = MagicMock()
        calls: list[tuple] = []

        async def _eval(script, numkeys, key, ttl):
            calls.append((script, numkeys, key, ttl))
            return len(calls)

        mock_client.eval = AsyncMock(side_effect=_eval)
        redis_mgr = MagicMock(is_connected=True, client=mock_client)
        limiter = AskRateLimiter(redis_mgr=redis_mgr, key_prefix="chat-rl")
        uid = uuid4()

        assert await limiter.allow(uid, 2) is True
        assert await limiter.allow(uid, 2) is True
        assert await limiter.allow(uid, 2) is False
        assert len(calls) == 3
        assert "INCR" in calls[0][0] and "EXPIRE" in calls[0][0]
        assert f"krikbuzz:chat-rl:{uid}" == calls[0][2]

        # Memory fallback when Redis disconnected
        mem_limiter = AskRateLimiter(
            redis_mgr=MagicMock(is_connected=False, client=None),
            key_prefix="chat-rl",
        )
        assert await mem_limiter.allow(uid, 1) is True
        assert await mem_limiter.allow(uid, 1) is False

    asyncio.run(_run())


def test_ws_deduplicates_non_ball_event_id_while_preserving_shared_seq() -> None:
    sent: list[dict] = []
    seen_ids: set[str] = set()
    seen_order: deque[str] = deque(maxlen=256)

    class _FakeWS:
        async def send_json(self, payload: dict) -> None:
            sent.append(payload)

    async def _run() -> None:
        ws = _FakeWS()
        last = await _emit_ordered_event(
            ws,  # type: ignore[arg-type]
            "demo",
            {"type": "ball", "seq": 3, "total_runs": 4},
            2,
            allow_gap_backfill=False,
            seen_event_ids=seen_ids,
            seen_order=seen_order,
        )
        assert last == 3

        comm = {
            "type": "commentary",
            "event_id": "commentary:demo:3",
            "match_id": "demo",
            "seq": 3,
            "commentary": "Great four!",
        }
        # First delivery passes even though seq==3 matches ball seq
        last = await _emit_ordered_event(
            ws,  # type: ignore[arg-type]
            "demo",
            comm,
            last,
            allow_gap_backfill=False,
            seen_event_ids=seen_ids,
            seen_order=seen_order,
        )
        # Duplicate delivery with same event_id is suppressed
        last = await _emit_ordered_event(
            ws,  # type: ignore[arg-type]
            "demo",
            comm,
            last,
            allow_gap_backfill=False,
            seen_event_ids=seen_ids,
            seen_order=seen_order,
        )
        # Chat event with separate event_id passes through
        await _emit_ordered_event(
            ws,  # type: ignore[arg-type]
            "demo",
            {"type": "chat", "event_id": "chat:abc", "match_id": "demo", "message": {"body": "Wow!"}},
            last,
            allow_gap_backfill=False,
            seen_event_ids=seen_ids,
            seen_order=seen_order,
        )
        assert [m["type"] for m in sent] == ["ball", "commentary", "chat"]

    asyncio.run(_run())
