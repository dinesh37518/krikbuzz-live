"""Tests for over-based predictions, leaderboard, fan chat moderation, admin overview, and WS event routing."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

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
from app.services.gemini import GeminiClient, GeminiUnavailableError
from app.services.predictions import calculate_prediction_points, score_completed_overs
from app.websocket.hub import LiveEventHub
from app.websocket.ws import _emit_ordered_event

TEST_SECRET = "krikbuzz-engagement-test-secret-key-at-least-32-chars!"
FAKE_GEMINI_KEY = "AIzaFakeGeminiEngagementKeyNeverExpose00000000"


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

        # First ball of Over 0 already started -> open over is 1 (Over 2).
        b1 = Ball(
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
        db.add(b1)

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
        admin = User(
            name="ModAdmin",
            email="admin@example.com",
            password_hash=hash_password("secure-password"),
            role="admin",
            is_active=True,
        )
        db.add_all([fan1, fan2, admin])
        db.commit()
        return inn1.id, fan1.id, fan2.id, admin.id


def _override_db(factory: sessionmaker[Session]):
    def _dep():
        with factory() as db:
            yield db

    return _dep


@pytest.mark.parametrize(
    ("predicted", "actual", "expected"),
    [(8, 8, 100), (9, 8, 60), (6, 8, 35), (11, 8, 15), (12, 8, 15), (13, 8, 0)],
)
def test_prediction_points_rubric(predicted: int, actual: int, expected: int) -> None:
    assert calculate_prediction_points(predicted, actual) == expected


def test_predictions_window_duplicate_scoring_and_leaderboard() -> None:
    engine, factory = _create_test_db()
    inn1_id, fan1_id, fan2_id, _ = _seed(factory)
    cfg = Settings(_env_file=None, secret_key=TEST_SECRET)
    h1 = {"Authorization": f"Bearer {create_access_token(fan1_id, 'fan', settings=cfg)}"}
    h2 = {"Authorization": f"Bearer {create_access_token(fan2_id, 'fan', settings=cfg)}"}

    app.dependency_overrides[get_db] = _override_db(factory)
    try:
        with patch("app.api.dependencies.get_settings", return_value=cfg):
            client = TestClient(app)

            # Unauthenticated rejected
            assert client.get("/api/matches/demo/predictions").status_code == 401

            # Over 0 already started -> open over is 1 (Over 2)
            listing = client.get("/api/matches/demo/predictions", headers=h1)
            assert listing.status_code == 200
            assert listing.json()["open_target_over_number"] == 1

            # Reject already-started over 0
            assert (
                client.post(
                    "/api/matches/demo/predictions",
                    json={"target_over_number": 0, "predicted_runs": 7},
                    headers=h1,
                ).status_code
                == 409
            )

            # Valid predictions for Over 1 (displayed Over 2)
            p1 = client.post(
                "/api/matches/demo/predictions",
                json={"predicted_runs": 9},
                headers=h1,
            )
            assert p1.status_code == 201
            assert p1.json()["target_over_number"] == 1
            assert p1.json()["status"] == "pending"

            # Duplicate rejected
            assert (
                client.post(
                    "/api/matches/demo/predictions",
                    json={"target_over_number": 1, "predicted_runs": 10},
                    headers=h1,
                ).status_code
                == 409
            )

            # Fan 2 off by 1
            p2 = client.post(
                "/api/matches/demo/predictions",
                json={"target_over_number": 1, "predicted_runs": 10},
                headers=h2,
            )
            assert p2.status_code == 201

            # Complete over 1 with total 9 runs (1 wide + 6 legal balls totaling 8)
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
                db.commit()

                scored_events = score_completed_overs(db, "demo")
                assert len(scored_events) == 1
                assert scored_events[0].actual_runs == 9
                assert scored_events[0].scored_count == 2
                # Idempotent: running again scores nothing
                assert score_completed_overs(db, "demo") == []

            # Leaderboard ranks Asha (100) ahead of Bala (60), never exposes emails
            lb = client.get("/api/matches/demo/leaderboard")
            assert lb.status_code == 200
            entries = lb.json()["entries"]
            assert [e["user_name"] for e in entries] == ["Asha", "Bala"]
            assert [e["total_points"] for e in entries] == [100, 60]
            assert entries[0]["exact_hits"] == 1
            assert "asha@example.com" not in lb.text

            global_lb = client.get("/api/leaderboard")
            assert global_lb.status_code == 200
            assert len(global_lb.json()["entries"]) == 2
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_chat_moderation_rate_limit_broadcast_and_admin_overview() -> None:
    engine, factory = _create_test_db()
    _, fan1_id, _, admin_id = _seed(factory)
    cfg = Settings(
        _env_file=None,
        secret_key=TEST_SECRET,
        gemini_api_key=FAKE_GEMINI_KEY,
        chat_rate_limit_per_minute=5,
    )
    h_fan = {"Authorization": f"Bearer {create_access_token(fan1_id, 'fan', settings=cfg)}"}
    h_admin = {"Authorization": f"Bearer {create_access_token(admin_id, 'admin', settings=cfg)}"}
    local_hub = LiveEventHub(redis_mgr=MagicMock(is_connected=False, client=None))
    fresh_rl = AskRateLimiter(redis_mgr=MagicMock(is_connected=False, client=None))

    fake_ai = MagicMock(spec=GeminiClient)
    fake_ai.generate_text = AsyncMock(return_value=("SAFE", "gemini-2.5-flash"))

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

            # Unauth rejected
            assert client.get("/api/matches/demo/chat").status_code == 401
            assert client.post("/api/matches/demo/chat", json={"body": "Go team!"}).status_code == 401

            # Approved message broadcasts via hub
            sub = asyncio.run(local_hub.subscribe("demo"))
            ok = client.post(
                "/api/matches/demo/chat",
                json={"body": "What a start by KBS!"},
                headers=h_fan,
            )
            assert ok.status_code == 201
            assert ok.json()["moderation_status"] == "approved"
            ev = sub.queue.get_nowait()
            assert ev["type"] == "chat"
            assert ev["message"]["body"] == "What a start by KBS!"

            # Deterministic block on link -> persisted as removed, NOT broadcast
            blocked = client.post(
                "/api/matches/demo/chat",
                json={"body": "Click https://spam.example now"},
                headers=h_fan,
            )
            assert blocked.status_code == 201
            assert blocked.json()["moderation_status"] == "removed"
            assert sub.queue.empty()

            # Gemini UNSAFE block -> removed, NOT broadcast
            fake_ai.generate_text = AsyncMock(return_value=("UNSAFE: abusive banter", "gemini-2.5-flash"))
            ai_blocked = client.post(
                "/api/matches/demo/chat",
                json={"body": "Rude personal attack here"},
                headers=h_fan,
            )
            assert ai_blocked.status_code == 201
            assert ai_blocked.json()["moderation_status"] == "removed"
            assert sub.queue.empty()

            # Gemini outage falls back to deterministic approved
            fake_ai.generate_text = AsyncMock(side_effect=GeminiUnavailableError("down"))
            fallback = client.post(
                "/api/matches/demo/chat",
                json={"body": "Hoping for a boundary next ball!"},
                headers=h_fan,
            )
            assert fallback.status_code == 201
            assert fallback.json()["moderation_status"] == "approved"

            # Fans see only approved messages; admin sees all 4
            fan_hist = client.get("/api/matches/demo/chat", headers=h_fan)
            assert fan_hist.status_code == 200
            assert len(fan_hist.json()["messages"]) == 2
            assert "asha@example.com" not in fan_hist.text

            admin_hist = client.get("/api/matches/demo/chat", headers=h_admin)
            assert admin_hist.status_code == 200
            assert len(admin_hist.json()["messages"]) == 4

            # Admin moderation removes approved message and emits chat_removed
            target_id = ok.json()["id"]
            mod = client.patch(
                f"/api/matches/demo/chat/{target_id}",
                json={"moderation_status": "removed", "moderation_reason": "Off-topic"},
                headers=h_admin,
            )
            assert mod.status_code == 200
            assert mod.json()["moderation_status"] == "removed"

            # Fan cannot access admin endpoints
            assert client.get("/api/admin/overview", headers=h_fan).status_code == 403
            overview = client.get("/api/admin/overview", headers=h_admin)
            assert overview.status_code == 200
            data = overview.json()
            assert data["total_matches"] == 1
            assert data["total_chat_messages"] == 4
            assert data["gemini_configured"] is True
            assert len(data["flagged_or_removed_messages"]) == 3
            assert FAKE_GEMINI_KEY not in overview.text

            # Rate limit kicks in on 6th message within window
            client.post("/api/matches/demo/chat", json={"body": "Msg 5"}, headers=h_fan)
            rl = client.post("/api/matches/demo/chat", json={"body": "Msg 6"}, headers=h_fan)
            assert rl.status_code == 429

            with factory() as db:
                assert len(db.scalars(select(ChatMessage)).all()) == 5
                assert len(db.scalars(select(Prediction)).all()) == 0
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_ws_forwards_commentary_and_chat_even_when_seq_matches_last_sent() -> None:
    sent: list[dict] = []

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
        )
        assert last == 3

        # Commentary for seq=3 MUST NOT be dropped by ball sequence deduplication!
        last = await _emit_ordered_event(
            ws,  # type: ignore[arg-type]
            "demo",
            {"type": "commentary", "match_id": "demo", "seq": 3, "commentary": "Great four!"},
            last,
            allow_gap_backfill=False,
        )
        assert last == 3

        # Chat event passes straight through without affecting last_sent_seq.
        last = await _emit_ordered_event(
            ws,  # type: ignore[arg-type]
            "demo",
            {"type": "chat", "match_id": "demo", "message": {"body": "Wow!"}},
            last,
            allow_gap_backfill=False,
        )
        assert last == 3
        assert [m["type"] for m in sent] == ["ball", "commentary", "chat"]

    asyncio.run(_run())
