"""Tests for grounded async AI commentary, commentary history, and Ask the Match."""

import asyncio
from datetime import datetime, timezone
import json
import logging
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.core.security import create_access_token, hash_password
from app.db.base import Base
from app.db.session import DatabaseManager, get_db
from app.main import app
from app.models import Ball, BallCommentary, Innings, Match, Team, User
from app.services.ai_match import AskRateLimiter, answer_match_question, build_match_context
from app.services.gemini import (
    GeminiClient,
    GeminiTimeoutError,
    GeminiUnavailableError,
)
from app.websocket.hub import LiveEventHub
from app.workers.commentary import CommentaryJob, CommentaryWorker

TEST_SECRET = "krikbuzz-phase06-test-secret-key-at-least-32-chars!"
FAKE_GEMINI_KEY = "AIzaFakeGeminiTestKeyNeverAppearInLogsOrResponses00"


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


def _seed(factory: sessionmaker[Session], *, with_balls: bool = True, with_players: bool = True):
    scheduled = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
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
            venue="Krikbuzz Digital Arena",
            match_status="live",
            current_innings=1,
            overs_limit=20,
            scheduled_at=scheduled,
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

        balls: list[Ball] = []
        if with_balls:
            b1 = Ball(
                match_id="demo",
                innings_id=inn1.id,
                sequence_number=1,
                over_number=0,
                ball_in_over=1,
                batsman_runs=4,
                extras=0,
                total_runs=4,
                is_legal_delivery=True,
                striker_name="Aarav Demo" if with_players else None,
                non_striker_name="Vihaan Demo" if with_players else None,
                bowler_name="Varun Demo" if with_players else None,
                is_simulated=True,
            )
            b2 = Ball(
                match_id="demo",
                innings_id=inn1.id,
                sequence_number=2,
                over_number=0,
                ball_in_over=2,
                batsman_runs=1,
                extras=0,
                total_runs=1,
                is_legal_delivery=True,
                striker_name="Aarav Demo" if with_players else None,
                non_striker_name="Vihaan Demo" if with_players else None,
                bowler_name="Varun Demo" if with_players else None,
                is_simulated=True,
            )
            db.add_all([b1, b2])
            db.flush()
            balls = [b1, b2]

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
        return [b.id for b in balls], fan.id, admin.id


def _fake_db_manager(factory: sessionmaker[Session]) -> DatabaseManager:
    mgr = MagicMock(spec=DatabaseManager)
    mgr.create_session.side_effect = factory
    return mgr


def _override_db(factory: sessionmaker[Session]):
    def _dep():
        with factory() as db:
            yield db

    return _dep


def test_gemini_client_uses_header_not_query_param_and_masks_key(caplog) -> None:
    seen_request: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_request["url"] = str(request.url)
        seen_request["header_key"] = request.headers.get("x-goog-api-key")
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": "Four runs scored off the first ball."}]}}
                ]
            },
        )

    async def _run() -> None:
        cfg = Settings(_env_file=None, gemini_api_key=FAKE_GEMINI_KEY, gemini_model="gemini-3.5-flash-lite")
        client = GeminiClient(transport=httpx.MockTransport(handler))
        with caplog.at_level(logging.DEBUG):
            text_out, model = await client.generate_text(
                system_instruction="Be factual.",
                user_prompt="DELIVERY_DATA={}",
                settings=cfg,
            )
        assert text_out == "Four runs scored off the first ball."
        assert model == "gemini-3.5-flash-lite"
        assert FAKE_GEMINI_KEY not in str(seen_request["url"])
        assert seen_request["header_key"] == FAKE_GEMINI_KEY
        assert FAKE_GEMINI_KEY not in caplog.text

    asyncio.run(_run())


def test_commentary_persists_broadcasts_after_commit_and_is_idempotent() -> None:
    engine, factory = _create_test_db()
    ball_ids, _, _ = _seed(factory)
    events_order: list[str] = []

    async def _run() -> None:
        db_mgr = _fake_db_manager(factory)
        hub = LiveEventHub(redis_mgr=MagicMock(is_connected=False, client=None))
        sub = await hub.subscribe("demo")
        ai_mock = MagicMock(spec=GeminiClient)

        async def _gen(**_kwargs):
            events_order.append("gemini_called")
            return "Aarav Demo hits four runs to move KBS to 4/0.\nExtra line ignored.", "gemini-3.5-flash-lite"

        ai_mock.generate_text = AsyncMock(side_effect=_gen)
        cfg = Settings(
            _env_file=None,
            gemini_api_key=FAKE_GEMINI_KEY,
            commentary_max_retries=2,
            commentary_retry_delay_seconds=0.05,
        )
        worker = CommentaryWorker(db_manager=db_mgr, event_hub=hub, ai_client=ai_mock)
        worker.configure(cfg)

        job = CommentaryJob(match_id="demo", ball_id=ball_ids[0], sequence_number=1)
        assert worker.enqueue(job) is True
        # Duplicate enqueue rejected cleanly
        assert worker.enqueue(job) is False

        ok = await worker.process_job(job, settings=cfg)
        assert ok is True
        ev = sub.queue.get_nowait()
        assert ev == {
            "type": "commentary",
            "event_id": "commentary:demo:1",
            "match_id": "demo",
            "seq": 1,
            "commentary": "Aarav Demo hits four runs to move KBS to 4/0.",
        }

        # Re-processing same job is idempotent (no duplicate row, no second Gemini call!)
        ai_mock.generate_text.reset_mock()
        assert await worker.process_job(job, settings=cfg) is False
        ai_mock.generate_text.assert_not_called()

        with factory() as db:
            rows = db.scalars(select(BallCommentary)).all()
            assert len(rows) == 1
            assert rows[0].status == "completed"
            assert rows[0].model_name == "gemini-3.5-flash-lite"
            assert rows[0].attempts == 1
            assert rows[0].error_category is None

        # Nonexistent ball produces zero commentary rows
        missing = CommentaryJob(match_id="demo", ball_id=uuid4(), sequence_number=99)
        assert await worker.process_job(missing, settings=cfg) is False
        with factory() as db:
            assert len(db.scalars(select(BallCommentary)).all()) == 1

        await hub.stop()

    asyncio.run(_run())
    engine.dispose()


def test_commentary_retries_timeout_records_failure_and_respects_queue_bound() -> None:
    engine, factory = _create_test_db()
    ball_ids, _, _ = _seed(factory)

    async def _run() -> None:
        db_mgr = _fake_db_manager(factory)
        hub = LiveEventHub(redis_mgr=MagicMock(is_connected=False, client=None))
        ai_mock = MagicMock(spec=GeminiClient)
        ai_mock.generate_text = AsyncMock(side_effect=GeminiTimeoutError("timeout"))
        cfg = Settings(
            _env_file=None,
            gemini_api_key=FAKE_GEMINI_KEY,
            commentary_max_retries=2,
            commentary_retry_delay_seconds=0.05,
            commentary_queue_size=1,
        )
        worker = CommentaryWorker(db_manager=db_mgr, event_hub=hub, ai_client=ai_mock, queue_size=1)

        # Queue bound enforced without blocking
        j1 = CommentaryJob(match_id="demo", ball_id=ball_ids[0], sequence_number=1)
        j2 = CommentaryJob(match_id="demo", ball_id=ball_ids[1], sequence_number=2)
        assert worker.enqueue(j1) is True
        assert worker.enqueue(j2) is False

        ok = await worker.process_job(j1, settings=cfg)
        assert ok is False
        assert ai_mock.generate_text.await_count == 2

        with factory() as db:
            row = db.scalar(select(BallCommentary).where(BallCommentary.sequence_number == 1))
            assert row is not None
            assert row.status == "failed"
            assert row.attempts == 2
            assert row.error_category == "timeout"
            assert row.commentary is None

        # Missing Gemini key records unavailable without retrying
        cfg_no_key = Settings(_env_file=None, gemini_api_key=None)
        ai_mock.generate_text.reset_mock()
        assert await worker.process_job(j2, settings=cfg_no_key) is False
        ai_mock.generate_text.assert_not_called()
        with factory() as db:
            row2 = db.scalar(select(BallCommentary).where(BallCommentary.sequence_number == 2))
            assert row2 is not None
            assert row2.status == "failed"
            assert row2.attempts == 0
            assert row2.error_category == "unavailable"

    asyncio.run(_run())
    engine.dispose()


def test_simulate_step_publishes_ball_without_blocking_on_slow_commentary() -> None:
    engine, factory = _create_test_db()
    _, _, admin_id = _seed(factory, with_balls=False)
    cfg = Settings(
        _env_file=None,
        secret_key=TEST_SECRET,
        gemini_api_key=FAKE_GEMINI_KEY,
        commentary_enabled=True,
    )
    admin_token = create_access_token(admin_id, "admin", settings=cfg)
    local_hub = LiveEventHub(redis_mgr=MagicMock(is_connected=False, client=None))
    fake_commentary_worker = MagicMock(spec=CommentaryWorker)
    fake_commentary_worker.enqueue.return_value = True

    app.dependency_overrides[get_db] = _override_db(factory)
    try:
        with (
            patch("app.api.dependencies.get_settings", return_value=cfg),
            patch("app.api.matches.get_settings", return_value=cfg),
            patch("app.api.matches.live_event_hub", local_hub),
            patch("app.api.matches.commentary_worker", fake_commentary_worker),
        ):
            client = TestClient(app)
            resp = client.post(
                "/api/matches/demo/simulate",
                json={"action": "step"},
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert resp.status_code == 200
            assert resp.json()["generated"] is True
            fake_commentary_worker.enqueue.assert_called_once()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_commentary_history_endpoint_ordering_and_validation() -> None:
    engine, factory = _create_test_db()
    ball_ids, _, _ = _seed(factory)
    with factory() as db:
        db.add_all(
            [
                BallCommentary(
                    match_id="demo",
                    ball_id=ball_ids[1],
                    sequence_number=2,
                    status="failed",
                    attempts=3,
                    error_category="timeout",
                ),
                BallCommentary(
                    match_id="demo",
                    ball_id=ball_ids[0],
                    sequence_number=1,
                    status="completed",
                    commentary="Four runs on the opening delivery.",
                    model_name="gemini-3.5-flash-lite",
                    attempts=1,
                ),
            ]
        )
        db.commit()

    app.dependency_overrides[get_db] = _override_db(factory)
    try:
        client = TestClient(app)
        resp = client.get("/api/matches/demo/commentary?since=0")
        assert resp.status_code == 200
        items = resp.json()["commentary"]
        assert [i["sequence_number"] for i in items] == [1, 2]
        assert items[0]["status"] == "completed"
        assert items[1]["status"] == "failed"

        since_1 = client.get("/api/matches/demo/commentary?since=1")
        assert since_1.status_code == 200
        assert [i["sequence_number"] for i in since_1.json()["commentary"]] == [2]

        assert client.get("/api/matches/unknown/commentary").status_code == 404
        assert client.get("/api/matches/demo/commentary?since=-1").status_code == 422
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_ask_the_match_grounding_auth_validation_and_error_handling() -> None:
    engine, factory = _create_test_db()
    _, fan_id, _ = _seed(factory, with_balls=True, with_players=True)
    cfg = Settings(
        _env_file=None,
        secret_key=TEST_SECRET,
        gemini_api_key=FAKE_GEMINI_KEY,
        ask_rate_limit_per_minute=10,
    )
    fan_token = create_access_token(fan_id, "fan", settings=cfg)
    headers = {"Authorization": f"Bearer {fan_token}"}

    captured_prompt: dict[str, str] = {}

    async def _fake_ask(**kwargs):
        captured_prompt["user"] = kwargs["user_prompt"]
        return "Aarav Demo leads with 5 runs off 2 balls.", "gemini-3.5-flash-lite"

    fake_ai = MagicMock(spec=GeminiClient)
    fake_ai.generate_text = AsyncMock(side_effect=_fake_ask)
    fresh_rl = AskRateLimiter(redis_mgr=MagicMock(is_connected=False, client=None))

    app.dependency_overrides[get_db] = _override_db(factory)
    try:
        with (
            patch("app.api.dependencies.get_settings", return_value=cfg),
            patch("app.api.matches.get_settings", return_value=cfg),
            patch("app.api.matches.gemini_client", fake_ai),
            patch("app.api.matches.ask_rate_limiter", fresh_rl),
        ):
            client = TestClient(app)

            # Unauthenticated -> 401
            assert client.post("/api/matches/demo/ask", json={"question": "What is the score?"}).status_code == 401
            # Unknown match -> 404
            assert client.post("/api/matches/nope/ask", json={"question": "What is the score?"}, headers=headers).status_code == 404
            # Empty / whitespace / oversized questions -> 422
            assert client.post("/api/matches/demo/ask", json={"question": "   "}, headers=headers).status_code == 422
            assert client.post("/api/matches/demo/ask", json={"question": "a" * 501}, headers=headers).status_code == 422

            # Match-related question passes DB context (never secrets/passwords/emails)
            ok = client.post(
                "/api/matches/demo/ask",
                json={"question": "Who scored the most runs in this innings?"},
                headers=headers,
            )
            assert ok.status_code == 200
            assert "Aarav Demo" in ok.json()["answer"]
            assert "Aarav Demo" in captured_prompt["user"]
            assert "password" not in captured_prompt["user"].lower()
            assert "fan@example.com" not in captured_prompt["user"]
            assert FAKE_GEMINI_KEY not in captured_prompt["user"]
            assert FAKE_GEMINI_KEY not in ok.text

            # Off-topic question politely redirected without calling Gemini
            fake_ai.generate_text.reset_mock()
            off = client.post(
                "/api/matches/demo/ask",
                json={"question": "What is the weather forecast tomorrow?"},
                headers=headers,
            )
            assert off.status_code == 200
            assert "only answer questions about this cricket match" in off.json()["answer"].lower()
            fake_ai.generate_text.assert_not_called()

            # Gemini unavailable -> safe 503 with zero secret leakage
            fake_ai.generate_text = AsyncMock(side_effect=GeminiUnavailableError("down"))
            unavail = client.post(
                "/api/matches/demo/ask",
                json={"question": "What is the current score?"},
                headers=headers,
            )
            assert unavail.status_code == 503
            assert unavail.json() == {"detail": "AI assistant is currently unavailable."}
            assert FAKE_GEMINI_KEY not in unavail.text
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_ask_returns_honest_unavailable_when_match_has_no_balls_or_players() -> None:
    engine_empty, factory_empty = _create_test_db()
    _seed(factory_empty, with_balls=False)
    engine_no_players, factory_no_players = _create_test_db()
    _seed(factory_no_players, with_balls=True, with_players=False)
    fake_ai = MagicMock(spec=GeminiClient)
    fake_ai.generate_text = AsyncMock()
    cfg = Settings(_env_file=None, gemini_api_key=FAKE_GEMINI_KEY)

    async def _run() -> None:
        with factory_empty() as db:
            ctx_empty = build_match_context(db, "demo")
        ans_empty = await answer_match_question(
            ctx_empty, "Who scored the most runs?", client=fake_ai, settings=cfg
        )
        assert "not available" in ans_empty.lower()

        with factory_no_players() as db:
            ctx_no_players = build_match_context(db, "demo")
        ans_no_players = await answer_match_question(
            ctx_no_players, "Who scored the most runs?", client=fake_ai, settings=cfg
        )
        assert "not available" in ans_no_players.lower()
        fake_ai.generate_text.assert_not_called()

    asyncio.run(_run())
    engine_empty.dispose()
    engine_no_players.dispose()


def test_ask_rate_limit_enforced_per_user() -> None:
    async def _run() -> None:
        limiter = AskRateLimiter(redis_mgr=MagicMock(is_connected=False, client=None))
        u1 = uuid4()
        u2 = uuid4()
        assert await limiter.allow(u1, 2) is True
        assert await limiter.allow(u1, 2) is True
        assert await limiter.allow(u1, 2) is False
        # Separate user unaffected
        assert await limiter.allow(u2, 2) is True

    asyncio.run(_run())
