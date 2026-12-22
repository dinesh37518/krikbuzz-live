"""Comprehensive isolated tests for the demo ball simulator, worker, and admin API."""

import asyncio
from datetime import datetime, timezone
import random
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.core.security import create_access_token, hash_password
from app.db.base import Base
from app.db.session import DatabaseManager, get_db
from app.main import app
from app.models import Ball, Innings, Match, Team, User
from app.services.matches import MatchNotFoundError
from app.services.simulator import (
    DEMO_ROSTERS,
    DeliveryOutcome,
    SimulationNotAllowedError,
    generate_next_demo_ball,
)
from app.workers.simulator import DemoSimulatorWorker

TEST_SECRET = "krikbuzz-phase04-test-secret-key-at-least-32-chars!"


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


def _seed_demo(
    session_factory: sessionmaker[Session],
    *,
    overs_limit: int = 20,
    match_status: str = "live",
    match_id: str = "demo",
) -> None:
    scheduled = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    with session_factory() as db:
        kbs = Team(name="Krikbuzz Strikers", short_name="KBS")
        ntc = Team(name="Neon Titans", short_name="NTC")
        db.add_all([kbs, ntc])
        db.flush()

        match = Match(
            id=match_id,
            home_team_id=kbs.id,
            away_team_id=ntc.id,
            competition_name="Krikbuzz Demo Series",
            venue="Krikbuzz Digital Arena",
            match_status=match_status,
            current_innings=1,
            overs_limit=overs_limit,
            scheduled_at=scheduled,
        )
        db.add(match)
        db.flush()
        db.add_all(
            [
                Innings(
                    match_id=match_id,
                    innings_number=1,
                    batting_team_id=kbs.id,
                    bowling_team_id=ntc.id,
                ),
                Innings(
                    match_id=match_id,
                    innings_number=2,
                    batting_team_id=ntc.id,
                    bowling_team_id=kbs.id,
                ),
            ]
        )
        db.commit()


def _seq_outcomes(*outcomes: DeliveryOutcome):
    iterator = iter(outcomes)

    def _gen(_rng: random.Random) -> DeliveryOutcome:
        return next(iterator)

    return _gen


def _override_db(session_factory: sessionmaker[Session]):
    def _dep():
        with session_factory() as db:
            yield db

    return _dep


def test_simulator_generates_valid_persisted_delivery_with_structured_players() -> None:
    engine, factory = _create_test_db()
    _seed_demo(factory)
    try:
        with factory() as db:
            res = generate_next_demo_ball(db, "demo", rng=random.Random(42))
            assert res is not None
            assert res.ball.sequence_number == 1
            assert res.ball.is_simulated is True
            assert res.ball.striker_name == DEMO_ROSTERS["KBS"]["batters"][0]
            assert res.ball.non_striker_name == DEMO_ROSTERS["KBS"]["batters"][1]
            assert res.ball.bowler_name == DEMO_ROSTERS["NTC"]["bowlers"][0]
            assert res.ball.total_runs == res.ball.batsman_runs + res.ball.extras
            if not res.ball.is_wicket:
                assert res.ball.dismissal_details is None

        with factory() as db:
            balls = db.scalars(select(Ball)).all()
            assert len(balls) == 1
            inn1 = db.scalar(select(Innings).where(Innings.innings_number == 1))
            assert inn1 is not None
            assert inn1.total_runs == balls[0].total_runs
            assert inn1.legal_balls == (1 if balls[0].is_legal_delivery else 0)
            assert inn1.extras == balls[0].extras
    finally:
        engine.dispose()


def test_sequence_numbers_scoring_extras_rotation_and_wicket_replacement() -> None:
    engine, factory = _create_test_db()
    _seed_demo(factory)
    outcomes = _seq_outcomes(
        # 1: dot ball
        DeliveryOutcome(batsman_runs=0),
        # 2: single -> rotate strike
        DeliveryOutcome(batsman_runs=1),
        # 3: wide (illegal) -> no legal ball increment, no strike rotate
        DeliveryOutcome(extras=1, extra_type="wide", is_legal_delivery=False),
        # 4: no-ball + 4 off bat (illegal) -> 4 batsman + 1 extra
        DeliveryOutcome(batsman_runs=4, extras=1, extra_type="no_ball", is_legal_delivery=False),
        # 5: bye (1 run, legal) -> rotate strike
        DeliveryOutcome(extras=1, extra_type="bye", is_legal_delivery=True),
        # 6: leg-bye (2 runs, legal) -> no rotate
        DeliveryOutcome(extras=2, extra_type="leg_bye", is_legal_delivery=True),
        # 7: wicket (legal) -> batter replacement
        DeliveryOutcome(is_wicket=True, wicket_type="caught", is_legal_delivery=True),
        # 8: six (legal) -> completes over 0 (6 legal balls), swaps ends & bowler
        DeliveryOutcome(batsman_runs=6, is_legal_delivery=True),
    )
    try:
        results = []
        with factory() as db:
            for _ in range(8):
                r = generate_next_demo_ball(db, "demo", outcome_generator=outcomes)
                assert r is not None
                results.append(r)

        assert [r.ball.sequence_number for r in results] == [1, 2, 3, 4, 5, 6, 7, 8]
        # Ball 1: Aarav on strike
        assert results[0].ball.striker_name == "Aarav Demo"
        # Ball 2: Aarav hits 1 -> Vihaan takes strike for balls 3, 4, 5
        assert results[2].ball.striker_name == "Vihaan Demo"
        assert results[3].ball.striker_name == "Vihaan Demo"
        assert results[4].ball.striker_name == "Vihaan Demo"
        # Ball 5: 1 bye -> Aarav back on strike for balls 6 & 7
        assert results[5].ball.striker_name == "Aarav Demo"
        assert results[6].ball.striker_name == "Aarav Demo"
        assert results[6].ball.dismissal_details == {
            "kind": "caught",
            "dismissed_batter": "Aarav Demo",
            "simulated": True,
        }
        # Ball 8: Rohan replaced Aarav and hits 6 on ball 6 of over 0
        assert results[7].ball.striker_name == "Rohan Demo"
        assert results[7].ball.over_number == 0
        assert results[7].ball.ball_in_over == 8

        # Final scorecard: 0+1+1+5+1+2+0+6 = 16 runs, 1 wicket, 6 legal balls (1.0 ov), 5 extras
        final_sc = results[-1].scorecard
        assert final_sc.total_runs == 16
        assert final_sc.batsman_runs == 11
        assert final_sc.extras == 5
        assert final_sc.wickets == 1
        assert final_sc.legal_balls == 6
        assert final_sc.overs == "1.0"
        assert final_sc.run_rate == 16.0
        assert final_sc.extras_breakdown.wide == 1
        assert final_sc.extras_breakdown.no_ball == 1
        assert final_sc.extras_breakdown.bye == 1
        assert final_sc.extras_breakdown.leg_bye == 2

        # End of over: bowler rotated and strike swapped (Vihaan now on strike)
        with factory() as db:
            inn1 = db.scalar(select(Innings).where(Innings.innings_number == 1))
            assert inn1 is not None
            assert inn1.striker_name == "Vihaan Demo"
            assert inn1.non_striker_name == "Rohan Demo"
            assert inn1.bowler_name == DEMO_ROSTERS["NTC"]["bowlers"][1]
            assert inn1.bowler_name != DEMO_ROSTERS["NTC"]["bowlers"][0]
    finally:
        engine.dispose()


def test_innings_and_match_completion_and_no_balls_after_completion() -> None:
    engine, factory = _create_test_db()
    _seed_demo(factory, overs_limit=1)
    try:
        with factory() as db:
            # Innings 1: 6 legal singles -> 6/0 in 1.0 ov -> transitions to innings 2, target 7
            for i in range(6):
                res = generate_next_demo_ball(
                    db,
                    "demo",
                    outcome_generator=_seq_outcomes(DeliveryOutcome(batsman_runs=1)),
                )
                assert res is not None
                if i < 5:
                    assert res.innings_completed is False
                else:
                    assert res.innings_completed is True
                    assert res.match_completed is False

            match = db.get(Match, "demo")
            assert match is not None
            assert match.current_innings == 2
            assert match.match_status == "live"
            inn1 = db.scalar(select(Innings).where(Innings.innings_number == 1))
            inn2 = db.scalar(select(Innings).where(Innings.innings_number == 2))
            assert inn1 is not None and inn1.is_completed is True
            assert inn2 is not None and inn2.target_runs == 7

            # Innings 2: 6 followed by 4 -> chases target 7 -> match completed
            r7 = generate_next_demo_ball(
                db,
                "demo",
                outcome_generator=_seq_outcomes(DeliveryOutcome(batsman_runs=6)),
            )
            assert r7 is not None and r7.innings_completed is False
            r8 = generate_next_demo_ball(
                db,
                "demo",
                outcome_generator=_seq_outcomes(DeliveryOutcome(batsman_runs=4)),
            )
            assert r8 is not None and r8.innings_completed is True and r8.match_completed is True
            assert r8.ball.sequence_number == 8
            assert r8.innings_number == 2

            # Completed match must not generate further deliveries
            assert generate_next_demo_ball(db, "demo") is None
            assert len(db.scalars(select(Ball)).all()) == 8
    finally:
        engine.dispose()


def test_simulator_rejects_non_demo_and_missing_match() -> None:
    engine, factory = _create_test_db()
    try:
        with factory() as db:
            with pytest.raises(SimulationNotAllowedError):
                generate_next_demo_ball(db, "other-match")
            with pytest.raises(MatchNotFoundError):
                generate_next_demo_ball(db, "demo")
    finally:
        engine.dispose()


def test_worker_prevents_duplicate_tasks_and_shuts_down_cleanly() -> None:
    async def _run() -> None:
        mock_manager = MagicMock(spec=DatabaseManager)
        step_mock = MagicMock(return_value=None)
        worker = DemoSimulatorWorker(db_manager=mock_manager, step_executor=step_mock)
        mock_manager.create_session.return_value.__enter__.return_value = MagicMock()

        cfg = Settings(
            _env_file=None,
            simulator_enabled=True,
            simulator_interval_seconds=10.0,
        )
        assert await worker.start(cfg) is True
        assert worker.state == "running"
        # Second start must NOT spawn a duplicate task.
        assert await worker.start(cfg) is False

        await worker.pause()
        assert worker.state == "paused"

        await worker.stop()
        assert worker.state == "stopped"
        # Idempotent stop.
        await worker.stop()
        assert worker.state == "stopped"

    asyncio.run(_run())


def test_worker_retries_transient_db_failures_without_crashing() -> None:
    async def _run() -> None:
        attempts = 0
        mock_manager = MagicMock(spec=DatabaseManager)
        mock_session = MagicMock()
        mock_manager.create_session.return_value.__enter__.return_value = mock_session

        def _flaky_step(_session, _interval):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise OperationalError("SELECT 1", {}, Exception("transient"))
            return None

        worker = DemoSimulatorWorker(db_manager=mock_manager, step_executor=_flaky_step)
        worker._max_retries = 3
        worker._retry_delay_seconds = 0.05
        result = await worker._run_with_retries()
        assert result is None
        assert attempts == 3
        assert mock_session.rollback.call_count == 2

    asyncio.run(_run())


def test_admin_simulation_endpoint_rbac_and_match_api_integration(monkeypatch) -> None:
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET)
    get_settings.cache_clear()
    engine, factory = _create_test_db()
    _seed_demo(factory, overs_limit=1)

    with factory() as db:
        fan = User(
            name="Fan User",
            email="fan@example.com",
            password_hash=hash_password("secure-password"),
            role="fan",
            is_active=True,
        )
        admin = User(
            name="Admin User",
            email="admin@example.com",
            password_hash=hash_password("secure-password"),
            role="admin",
            is_active=True,
        )
        db.add_all([fan, admin])
        db.commit()
        fan_id, admin_id = fan.id, admin.id

    cfg = Settings(_env_file=None, secret_key=TEST_SECRET)
    fan_token = create_access_token(fan_id, "fan", settings=cfg)
    admin_token = create_access_token(admin_id, "admin", settings=cfg)

    app.dependency_overrides[get_db] = _override_db(factory)
    try:
        with (
            patch("app.api.matches.demo_simulator_worker.start", new=AsyncMock(return_value=True)),
            patch("app.api.matches.demo_simulator_worker.pause", new=AsyncMock()),
            patch("app.api.matches.demo_simulator_worker.stop", new=AsyncMock()),
            patch("app.api.dependencies.get_settings", return_value=cfg),
            patch("app.api.matches.get_settings", return_value=cfg),
        ):
            client = TestClient(app)

            # Unauthenticated -> 401
            assert client.post("/api/matches/demo/simulate", json={"action": "step"}).status_code == 401
            # Fan -> 403
            assert (
                client.post(
                    "/api/matches/demo/simulate",
                    json={"action": "step"},
                    headers={"Authorization": f"Bearer {fan_token}"},
                ).status_code
                == 403
            )
            # Admin targeting arbitrary non-demo match -> 403
            assert (
                client.post(
                    "/api/matches/custom-match/simulate",
                    json={"action": "step"},
                    headers={"Authorization": f"Bearer {admin_token}"},
                ).status_code
                == 403
            )
            # Admin stepping demo match persists ball & updates Match APIs
            step_resp = client.post(
                "/api/matches/demo/simulate",
                json={"action": "step"},
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert step_resp.status_code == 200
            step_data = step_resp.json()
            assert step_data["generated"] is True
            assert step_data["ball"]["sequence_number"] == 1
            assert step_data["ball"]["is_simulated"] is True
            assert step_data["ball"]["striker"]
            assert step_data["ball"]["bowler"]

            # Match API reflects persisted delivery immediately
            list_resp = client.get("/api/matches")
            detail_resp = client.get("/api/matches/demo")
            balls_resp = client.get("/api/matches/demo/balls?since=0")
            assert list_resp.status_code == 200
            assert detail_resp.status_code == 200
            assert balls_resp.status_code == 200
            assert list_resp.json()[0]["score"] == step_data["ball"]["total_runs"]
            assert detail_resp.json()["overs_limit"] == 1
            assert detail_resp.json()["innings"][0]["striker"] is not None
            assert len(balls_resp.json()["balls"]) == 1
            assert balls_resp.json()["balls"][0]["is_simulated"] is True
            assert balls_resp.json()["balls"][0]["striker"] == step_data["ball"]["striker"]

            # Admin control actions succeed without duplicating tasks
            for action in ("start", "pause", "stop"):
                ctrl = client.post(
                    "/api/matches/demo/simulate",
                    json={"action": action},
                    headers={"Authorization": f"Bearer {admin_token}"},
                )
                assert ctrl.status_code == 200
                assert ctrl.json()["action"] == action

            # Completed match step returns 409
            with factory() as db:
                match = db.get(Match, "demo")
                assert match is not None
                match.match_status = "completed"
                db.commit()
            assert (
                client.post(
                    "/api/matches/demo/simulate",
                    json={"action": "step"},
                    headers={"Authorization": f"Bearer {admin_token}"},
                ).status_code
                == 409
            )
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()
        engine.dispose()
