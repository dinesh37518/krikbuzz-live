"""India AI Open evaluation tests: M1 logout/revocation, M2 chasing, M4 adjacent_hits, M5 5/10s RL, M6 deterministic Ask Match, G2 innings summary."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.security import create_access_token, hash_password, token_revocation_store
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import Ball, Innings, InningsSummary, Match, Prediction, Team, User
from app.services.ai_match import (
    AskRateLimiter,
    answer_match_question,
    build_match_context,
    compute_match_fact,
)
from app.services.gemini import GeminiClient, GeminiUnavailableError
from app.services.innings_summary import generate_innings_summary
from app.services.matches import get_match_detail
from app.websocket.hub import LiveEventHub

TEST_SECRET = "krikbuzz-india-ai-open-test-secret-key-32-chars!!"
FAKE_GEMINI_KEY = "AIzaFakeIndiaAIOpenGeminiKeyNeverExpose00000"


def _make_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _fk(dbapi_connection, _connection_record) -> None:
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _seed_eval_match(factory: sessionmaker[Session]):
    with factory() as db:
        t1 = Team(name="Alpha Strikers", short_name="ALP")
        t2 = Team(name="Beta Blazers", short_name="BLZ")
        db.add_all([t1, t2])
        db.flush()

        match = Match(
            id="eval-test",
            home_team_id=t1.id,
            away_team_id=t2.id,
            competition_name="Evaluation Series",
            venue="Test Arena",
            match_status="live",
            current_innings=2,
            overs_limit=2,
            scheduled_at=datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc),
        )
        other = Match(
            id="other-match",
            home_team_id=t1.id,
            away_team_id=t2.id,
            competition_name="Other Series",
            venue="Other Arena",
            match_status="live",
            current_innings=1,
            overs_limit=2,
            scheduled_at=datetime(2026, 12, 24, 11, 0, tzinfo=timezone.utc),
        )
        db.add_all([match, other])
        db.flush()

        inn1 = Innings(
            match_id="eval-test",
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            is_completed=True,
        )
        inn2 = Innings(
            match_id="eval-test",
            innings_number=2,
            batting_team_id=t2.id,
            bowling_team_id=t1.id,
            target_runs=20,
        )
        db.add_all([inn1, inn2])
        db.flush()

        # Innings 1: 19/2 in 1.0 ov (plus 1 wide = illegal delivery!)
        balls = [
            Ball(match_id="eval-test", innings_id=inn1.id, sequence_number=1, over_number=0, ball_in_over=1,
                 batsman_runs=4, extras=0, total_runs=4, is_legal_delivery=True,
                 striker_name="Aarav", non_striker_name="Vihaan", bowler_name="Karan", is_simulated=True),
            Ball(match_id="eval-test", innings_id=inn1.id, sequence_number=2, over_number=0, ball_in_over=2,
                 batsman_runs=6, extras=0, total_runs=6, is_legal_delivery=True,
                 striker_name="Aarav", non_striker_name="Vihaan", bowler_name="Karan", is_simulated=True),
            Ball(match_id="eval-test", innings_id=inn1.id, sequence_number=3, over_number=0, ball_in_over=3,
                 batsman_runs=0, extras=1, total_runs=1, extra_type="wide", is_legal_delivery=False,
                 striker_name="Aarav", non_striker_name="Vihaan", bowler_name="Karan", is_simulated=True),
            Ball(match_id="eval-test", innings_id=inn1.id, sequence_number=4, over_number=0, ball_in_over=4,
                 batsman_runs=2, extras=0, total_runs=2, is_legal_delivery=True,
                 striker_name="Aarav", non_striker_name="Vihaan", bowler_name="Karan", is_simulated=True),
            Ball(match_id="eval-test", innings_id=inn1.id, sequence_number=5, over_number=0, ball_in_over=5,
                 batsman_runs=0, extras=0, total_runs=0, is_wicket=True, wicket_type="bowled", is_legal_delivery=True,
                 striker_name="Aarav", non_striker_name="Vihaan", bowler_name="Karan", is_simulated=True),
            Ball(match_id="eval-test", innings_id=inn1.id, sequence_number=6, over_number=0, ball_in_over=6,
                 batsman_runs=6, extras=0, total_runs=6, is_legal_delivery=True,
                 striker_name="Rohan", non_striker_name="Vihaan", bowler_name="Karan", is_simulated=True),
            Ball(match_id="eval-test", innings_id=inn1.id, sequence_number=7, over_number=0, ball_in_over=7,
                 batsman_runs=0, extras=0, total_runs=0, is_wicket=True, wicket_type="caught", is_legal_delivery=True,
                 striker_name="Rohan", non_striker_name="Vihaan", bowler_name="Karan", is_simulated=True),
            # Innings 2: chasing 20 in 2 overs; currently 8/0 after 0.3 ov -> needs 12 off 9 balls (RRR 8.00)
            Ball(match_id="eval-test", innings_id=inn2.id, sequence_number=8, over_number=0, ball_in_over=1,
                 batsman_runs=4, extras=0, total_runs=4, is_legal_delivery=True,
                 striker_name="Dev", non_striker_name="Yash", bowler_name="Arjun", is_simulated=True),
            Ball(match_id="eval-test", innings_id=inn2.id, sequence_number=9, over_number=0, ball_in_over=2,
                 batsman_runs=2, extras=0, total_runs=2, is_legal_delivery=True,
                 striker_name="Dev", non_striker_name="Yash", bowler_name="Arjun", is_simulated=True),
            Ball(match_id="eval-test", innings_id=inn2.id, sequence_number=10, over_number=0, ball_in_over=3,
                 batsman_runs=2, extras=0, total_runs=2, is_legal_delivery=True,
                 striker_name="Dev", non_striker_name="Yash", bowler_name="Arjun", is_simulated=True),
        ]
        db.add_all(balls)

        fan1 = User(name="FanOne", email="fan1@example.com", password_hash=hash_password("Pass1234"), role="fan", is_active=True)
        fan2 = User(name="FanTwo", email="fan2@example.com", password_hash=hash_password("Pass1234"), role="fan", is_active=True)
        admin = User(name="Boss", email="boss@example.com", password_hash=hash_password("Pass1234"), role="admin", is_active=True)
        db.add_all([fan1, fan2, admin])
        db.commit()
        return inn1.id, inn2.id, fan1.id, fan2.id, admin.id


def _override(factory: sessionmaker[Session]):
    def _dep():
        with factory() as db:
            yield db

    return _dep


def test_m1_logout_revokes_active_jwt_and_rejects_subsequent_calls() -> None:
    token_revocation_store.clear()
    engine, factory = _make_db()
    _, _, fan1_id, _, _ = _seed_eval_match(factory)
    cfg = Settings(_env_file=None, secret_key=TEST_SECRET)
    token = create_access_token(fan1_id, "fan", settings=cfg)
    headers = {"Authorization": f"Bearer {token}"}

    app.dependency_overrides[get_db] = _override(factory)
    try:
        with (
            patch("app.api.dependencies.get_settings", return_value=cfg),
            patch("app.api.auth.get_settings", return_value=cfg),
        ):
            client = TestClient(app)
            assert client.get("/api/auth/me", headers=headers).status_code == 200
            out = client.post("/api/auth/logout", headers=headers)
            assert out.status_code == 200
            assert out.json() == {"status": "logged_out"}
            # Token is now invalidated server-side -> HTTP 401
            assert client.get("/api/auth/me", headers=headers).status_code == 401
    finally:
        token_revocation_store.clear()
        app.dependency_overrides.clear()
        engine.dispose()


def test_m2_chasing_scoreboard_calculates_target_remaining_and_rrr() -> None:
    engine, factory = _make_db()
    _seed_eval_match(factory)
    try:
        with factory() as db:
            detail = get_match_detail(db, "eval-test")
            assert detail.score == 8
            assert detail.wickets == 0
            assert detail.overs == "0.3"
            assert detail.run_rate == 16.0
            assert detail.target_runs == 20
            assert detail.runs_remaining == 12
            assert detail.balls_remaining == 9
            assert detail.required_run_rate == 8.0
    finally:
        engine.dispose()


def test_m4_leaderboard_exposes_exact_and_adjacent_hit_counts() -> None:
    engine, factory = _make_db()
    inn1_id, _, fan1_id, fan2_id, _ = _seed_eval_match(factory)
    now = datetime.now(timezone.utc)
    with factory() as db:
        db.add_all(
            [
                Prediction(
                    match_id="eval-test", innings_id=inn1_id, user_id=fan1_id,
                    target_over_number=0, predicted_bucket="11+", actual_runs=19,
                    actual_bucket="11+", points_awarded=10, status="scored", scored_at=now,
                ),
                Prediction(
                    match_id="eval-test", innings_id=inn1_id, user_id=fan2_id,
                    target_over_number=0, predicted_bucket="6-10", actual_runs=19,
                    actual_bucket="11+", points_awarded=3, status="scored", scored_at=now,
                ),
            ]
        )
        db.commit()

    app.dependency_overrides[get_db] = _override(factory)
    try:
        client = TestClient(app)
        res = client.get("/api/matches/eval-test/leaderboard")
        assert res.status_code == 200
        entries = res.json()["entries"]
        assert entries[0]["user_name"] == "FanOne"
        assert entries[0]["exact_hits"] == 1
        assert entries[0]["adjacent_hits"] == 0
        assert entries[1]["user_name"] == "FanTwo"
        assert entries[1]["exact_hits"] == 0
        assert entries[1]["adjacent_hits"] == 1
        assert entries[1]["total_points"] == 3
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_m5_chat_rate_limit_5_per_10s_independent_users_and_burst() -> None:
    engine, factory = _make_db()
    _, _, fan1_id, fan2_id, _ = _seed_eval_match(factory)
    cfg = Settings(
        _env_file=None,
        secret_key=TEST_SECRET,
        gemini_api_key=FAKE_GEMINI_KEY,
        chat_rate_limit_max_messages=5,
        chat_rate_limit_window_seconds=10,
    )
    h1 = {"Authorization": f"Bearer {create_access_token(fan1_id, 'fan', settings=cfg)}"}
    h2 = {"Authorization": f"Bearer {create_access_token(fan2_id, 'fan', settings=cfg)}"}
    fake_ai = MagicMock(spec=GeminiClient)
    fake_ai.generate_text = AsyncMock(return_value=("SAFE", "gemini-3.5-flash-lite"))
    local_hub = LiveEventHub(redis_mgr=MagicMock(is_connected=False, client=None))
    fresh_rl = AskRateLimiter(redis_mgr=MagicMock(is_connected=False, client=None), key_prefix="chat-rl", window_seconds=10)

    app.dependency_overrides[get_db] = _override(factory)
    try:
        with (
            patch("app.api.dependencies.get_settings", return_value=cfg),
            patch("app.api.engagement.get_settings", return_value=cfg),
            patch("app.api.engagement.gemini_client", fake_ai),
            patch("app.api.engagement.live_event_hub", local_hub),
            patch("app.api.engagement.chat_rate_limiter", fresh_rl),
        ):
            client = TestClient(app)
            for i in range(5):
                r = client.post("/api/matches/eval-test/chat", json={"body": f"Go team {i}"}, headers=h1)
                assert r.status_code == 201
            # 6th message within 10s window -> HTTP 429
            sixth = client.post("/api/matches/eval-test/chat", json={"body": "Too fast"}, headers=h1)
            assert sixth.status_code == 429
            # Independent user still allowed
            other = client.post("/api/matches/eval-test/chat", json={"body": "Hi from fan2"}, headers=h2)
            assert other.status_code == 201
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_m6_deterministic_match_facts_and_cross_match_isolation() -> None:
    engine, factory = _make_db()
    _seed_eval_match(factory)
    try:
        with factory() as db:
            ctx = build_match_context(db, "eval-test")
            other_ctx = build_match_context(db, "other-match")

        assert "Aarav" in (compute_match_fact(ctx, "Who is the top scorer?") or "")
        assert "12 runs" in (compute_match_fact(ctx, "Who is the top scorer?") or "")
        assert "Karan" in (compute_match_fact(ctx, "Who took the most wickets?") or "")
        assert "2 wickets" in (compute_match_fact(ctx, "Who took the most wickets?") or "")
        assert "Aarav" in (compute_match_fact(ctx, "How many runs did Aarav score?") or "")
        assert "12 runs" in (compute_match_fact(ctx, "How many runs did Aarav score?") or "")
        assert "13 runs" in (compute_match_fact(ctx, "What is the highest partnership?") or "")
        assert "target is 20" in (compute_match_fact(ctx, "What is the current target?") or "")
        assert "8.00" in (compute_match_fact(ctx, "What is the required run rate?") or "")
        assert "16.00" in (compute_match_fact(ctx, "What is the current run rate?") or "")
        assert "0 wickets" in (compute_match_fact(ctx, "How many wickets have fallen?") or "")
        assert (compute_match_fact(ctx, "How many runs did UnknownBatter score?") or "").startswith(
            "I don't have enough match data to answer that yet."
        )
        # Cross-match isolation: other-match has 0 balls -> refuses rather than leaking eval-test data
        assert (
            compute_match_fact(other_ctx, "Who is the top scorer?")
            == "I don't have enough match data to answer that yet. (Not available in stored match data.)"
        )
    finally:
        engine.dispose()


def test_g2_innings_summary_three_highlights_idempotent_and_insufficient_data() -> None:
    engine, factory = _make_db()
    _, _, fan1_id, _, _ = _seed_eval_match(factory)
    cfg_no_ai = Settings(_env_file=None, secret_key=TEST_SECRET, gemini_api_key=None)
    cfg_ai_down = Settings(_env_file=None, secret_key=TEST_SECRET, gemini_api_key=FAKE_GEMINI_KEY)
    fake_ai = MagicMock(spec=GeminiClient)
    fake_ai.generate_text = AsyncMock(side_effect=GeminiUnavailableError("down"))

    async def _run() -> None:
        with factory() as db:
            # 1. Full innings with batting, partnership, bowling -> exactly 3 highlights even without Gemini
            s1 = await generate_innings_summary(db, "eval-test", 1, client=fake_ai, settings=cfg_no_ai)
            assert s1.status == "completed"
            assert len(s1.highlights_json) == 3
            categories = [h["category"] for h in s1.highlights_json]
            assert categories == ["batting", "partnership", "bowling"]
            assert s1.final_score == 19
            assert s1.final_wickets == 2
            assert s1.final_overs == "1.0"

            # 2. Idempotent repeat call returns same row, no duplicates
            s2 = await generate_innings_summary(db, "eval-test", 1, client=fake_ai, settings=cfg_ai_down)
            assert s2.id == s1.id
            assert len(db.scalars(select(InningsSummary).where(InningsSummary.match_id == "eval-test")).all()) == 1

            # 3. Empty match innings -> insufficient_data (never fabricates 3 highlights!)
            empty_inn = Innings(
                match_id="other-match",
                innings_number=1,
                batting_team_id=db.get(Match, "other-match").home_team_id,
                bowling_team_id=db.get(Match, "other-match").away_team_id,
            )
            db.add(empty_inn)
            db.commit()
            s_empty = await generate_innings_summary(db, "other-match", 1, client=fake_ai, settings=cfg_no_ai)
            assert s_empty.status == "insufficient_data"
            assert s_empty.highlights_json == []

    asyncio.run(_run())

    # HTTP GET/POST endpoint verification
    headers = {"Authorization": f"Bearer {create_access_token(fan1_id, 'fan', settings=cfg_no_ai)}"}
    app.dependency_overrides[get_db] = _override(factory)
    try:
        with (
            patch("app.api.dependencies.get_settings", return_value=cfg_no_ai),
            patch("app.api.matches.get_settings", return_value=cfg_no_ai),
        ):
            client = TestClient(app)
            got = client.get("/api/matches/eval-test/innings/1/summary")
            assert got.status_code == 200
            assert got.json()["status"] == "completed"
            assert len(got.json()["highlights"]) == 3
            assert client.post("/api/matches/eval-test/innings/1/summary").status_code == 401
            posted = client.post("/api/matches/eval-test/innings/1/summary", headers=headers)
            assert posted.status_code == 200
            assert len(posted.json()["highlights"]) == 3
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
