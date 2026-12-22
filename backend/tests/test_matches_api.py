"""API tests for health/readiness endpoints, match list/detail, and ball history."""

from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import DatabaseManager, get_db
from app.main import app
from app.models import Ball, Innings, Match, Team


def _create_test_session_factory():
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
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _seed_demo_match(session_factory: sessionmaker[Session]) -> tuple[Match, Innings, Innings]:
    scheduled = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    with session_factory() as db:
        home = Team(name="Krikbuzz Strikers", short_name="KBS")
        away = Team(name="Neon Titans", short_name="NTC")
        db.add_all([home, away])
        db.flush()

        match = Match(
            id="demo",
            home_team_id=home.id,
            away_team_id=away.id,
            competition_name="Krikbuzz Demo Series",
            venue="Krikbuzz Digital Arena",
            match_status="live",
            current_innings=1,
            scheduled_at=scheduled,
        )
        db.add(match)
        db.flush()

        inn1 = Innings(
            match_id="demo",
            innings_number=1,
            batting_team_id=home.id,
            bowling_team_id=away.id,
        )
        inn2 = Innings(
            match_id="demo",
            innings_number=2,
            batting_team_id=away.id,
            bowling_team_id=home.id,
        )
        db.add_all([inn1, inn2])
        db.commit()
        db.refresh(match)
        db.refresh(inn1)
        db.refresh(inn2)
        return match, inn1, inn2


def _override_db(session_factory: sessionmaker[Session]):
    def _dep():
        with session_factory() as db:
            yield db

    return _dep


def test_basic_api_health_returns_exact_ok_payload() -> None:
    client = TestClient(app)
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_returns_503_when_database_not_configured(monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    isolated_settings = Settings(_env_file=None)
    get_settings.cache_clear()
    try:
        with patch("app.api.health.get_settings", return_value=isolated_settings):
            client = TestClient(app)
            response = client.get("/api/health/ready")
    finally:
        get_settings.cache_clear()

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "database": "not_configured",
        "redis": "not_configured",
    }


def test_readiness_returns_200_when_database_connected(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:secret@host:5432/postgres")
    monkeypatch.delenv("REDIS_URL", raising=False)
    get_settings.cache_clear()
    try:
        with (
            patch("app.api.health.database_manager.initialize", return_value=True),
            patch("app.api.health.database_manager.ping", return_value=True),
            patch("app.api.health.database_manager._status", "connected"),
        ):
            client = TestClient(app)
            response = client.get("/api/health/ready")
    finally:
        get_settings.cache_clear()

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["database"] == "connected"
    assert "secret" not in response.text


def test_matches_returns_empty_list_when_no_matches_exist() -> None:
    engine, session_factory = _create_test_session_factory()
    app.dependency_overrides[get_db] = _override_db(session_factory)
    try:
        client = TestClient(app)
        response = client.get("/api/matches")
    finally:
        app.dependency_overrides.clear()
        engine.dispose()

    assert response.status_code == 200
    assert response.json() == []


def test_matches_returns_demo_match_with_honest_initial_score() -> None:
    engine, session_factory = _create_test_session_factory()
    _seed_demo_match(session_factory)
    app.dependency_overrides[get_db] = _override_db(session_factory)
    try:
        client = TestClient(app)
        response = client.get("/api/matches")
    finally:
        app.dependency_overrides.clear()
        engine.dispose()

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    match = payload[0]
    assert match["id"] == "demo"
    assert match["competition_name"] == "Krikbuzz Demo Series"
    assert match["home_team"]["short_name"] == "KBS"
    assert match["away_team"]["short_name"] == "NTC"
    assert match["batting_team"]["short_name"] == "KBS"
    assert match["match_status"] == "live"
    assert match["current_innings"] == 1
    assert match["score"] == 0
    assert match["wickets"] == 0
    assert match["legal_balls"] == 0
    assert match["extras"] == 0
    assert match["extras_breakdown"]["total"] == 0
    assert match["overs"] == "0.0"
    assert match["run_rate"] == 0.0


def test_matches_orders_live_before_scheduled_and_completed() -> None:
    engine, session_factory = _create_test_session_factory()
    with session_factory() as db:
        t1 = Team(name="Alpha XI", short_name="ALP")
        t2 = Team(name="Beta XI", short_name="BET")
        db.add_all([t1, t2])
        db.flush()
        db.add_all(
            [
                Match(
                    id="completed-1",
                    home_team_id=t1.id,
                    away_team_id=t2.id,
                    competition_name="Cup",
                    venue="Arena",
                    match_status="completed",
                    scheduled_at=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
                ),
                Match(
                    id="scheduled-1",
                    home_team_id=t1.id,
                    away_team_id=t2.id,
                    competition_name="Cup",
                    venue="Arena",
                    match_status="scheduled",
                    scheduled_at=datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc),
                ),
                Match(
                    id="demo",
                    home_team_id=t1.id,
                    away_team_id=t2.id,
                    competition_name="Cup",
                    venue="Arena",
                    match_status="live",
                    scheduled_at=datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc),
                ),
            ]
        )
        db.commit()

    app.dependency_overrides[get_db] = _override_db(session_factory)
    try:
        client = TestClient(app)
        response = client.get("/api/matches")
    finally:
        app.dependency_overrides.clear()
        engine.dispose()

    assert response.status_code == 200
    assert [m["id"] for m in response.json()] == ["demo", "scheduled-1", "completed-1"]


def test_matches_derives_live_scorecard_and_detail_with_separated_innings() -> None:
    engine, session_factory = _create_test_session_factory()
    _, inn1, inn2 = _seed_demo_match(session_factory)

    with session_factory() as db:
        match = db.get(Match, "demo")
        assert match is not None
        match.current_innings = 2
        inn1_db = db.get(Innings, inn1.id)
        assert inn1_db is not None
        inn1_db.is_completed = True

        db.add_all(
            [
                # Innings 1: 4 + wide(1) + leg_bye(2) + wicket(0) = 7/1 in 0.3 ov (RR 14.0)
                Ball(
                    match_id="demo",
                    innings_id=inn1.id,
                    sequence_number=1,
                    over_number=0,
                    ball_in_over=1,
                    batsman_runs=4,
                    extras=0,
                    total_runs=4,
                    is_legal_delivery=True,
                ),
                Ball(
                    match_id="demo",
                    innings_id=inn1.id,
                    sequence_number=2,
                    over_number=0,
                    ball_in_over=2,
                    batsman_runs=0,
                    extras=1,
                    total_runs=1,
                    extra_type="wide",
                    is_legal_delivery=False,
                ),
                Ball(
                    match_id="demo",
                    innings_id=inn1.id,
                    sequence_number=3,
                    over_number=0,
                    ball_in_over=3,
                    batsman_runs=0,
                    extras=2,
                    total_runs=2,
                    extra_type="leg_bye",
                    is_legal_delivery=True,
                ),
                Ball(
                    match_id="demo",
                    innings_id=inn1.id,
                    sequence_number=4,
                    over_number=0,
                    ball_in_over=4,
                    batsman_runs=0,
                    extras=0,
                    total_runs=0,
                    is_wicket=True,
                    wicket_type="bowled",
                    is_legal_delivery=True,
                ),
                # Innings 2: no_ball(bat 4 + extra 1) + bye(2) + dot(0) = 7/0 in 0.2 ov (RR 21.0)
                Ball(
                    match_id="demo",
                    innings_id=inn2.id,
                    sequence_number=5,
                    over_number=0,
                    ball_in_over=1,
                    batsman_runs=4,
                    extras=1,
                    total_runs=5,
                    extra_type="no_ball",
                    is_legal_delivery=False,
                ),
                Ball(
                    match_id="demo",
                    innings_id=inn2.id,
                    sequence_number=6,
                    over_number=0,
                    ball_in_over=2,
                    batsman_runs=0,
                    extras=2,
                    total_runs=2,
                    extra_type="bye",
                    is_legal_delivery=True,
                ),
                Ball(
                    match_id="demo",
                    innings_id=inn2.id,
                    sequence_number=7,
                    over_number=0,
                    ball_in_over=3,
                    batsman_runs=0,
                    extras=0,
                    total_runs=0,
                    is_legal_delivery=True,
                ),
            ]
        )
        db.commit()

    app.dependency_overrides[get_db] = _override_db(session_factory)
    try:
        client = TestClient(app)

        list_resp = client.get("/api/matches")
        assert list_resp.status_code == 200
        summary = list_resp.json()[0]
        assert summary["current_innings"] == 2
        assert summary["batting_team"]["short_name"] == "NTC"
        assert summary["score"] == 7
        assert summary["wickets"] == 0
        assert summary["legal_balls"] == 2
        assert summary["extras"] == 3
        assert summary["extras_breakdown"]["no_ball"] == 1
        assert summary["extras_breakdown"]["bye"] == 2
        assert summary["overs"] == "0.2"
        assert summary["run_rate"] == 21.0

        detail_resp = client.get("/api/matches/demo")
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        assert detail["id"] == "demo"
        assert detail["batting_team"]["short_name"] == "NTC"
        assert detail["bowling_team"]["short_name"] == "KBS"
        assert detail["current_scorecard"]["total_runs"] == 7
        assert len(detail["innings"]) == 2

        inn1_sc = detail["innings"][0]["scorecard"]
        assert detail["innings"][0]["is_completed"] is True
        assert inn1_sc["total_runs"] == 7
        assert inn1_sc["wickets"] == 1
        assert inn1_sc["legal_balls"] == 3
        assert inn1_sc["overs"] == "0.3"
        assert inn1_sc["run_rate"] == 14.0
        assert inn1_sc["extras_breakdown"]["wide"] == 1
        assert inn1_sc["extras_breakdown"]["leg_bye"] == 2

        inn2_sc = detail["innings"][1]["scorecard"]
        assert detail["innings"][1]["is_completed"] is False
        assert inn2_sc["total_runs"] == 7
        assert inn2_sc["batsman_runs"] == 4
        assert inn2_sc["wickets"] == 0
        assert inn2_sc["legal_balls"] == 2
        assert inn2_sc["overs"] == "0.2"
        assert inn2_sc["run_rate"] == 21.0
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_match_detail_and_balls_return_404_for_unknown_match() -> None:
    engine, session_factory = _create_test_session_factory()
    app.dependency_overrides[get_db] = _override_db(session_factory)
    try:
        client = TestClient(app)
        assert client.get("/api/matches/does-not-exist").status_code == 404
        assert client.get("/api/matches/does-not-exist/balls").status_code == 404
        assert client.get("/api/matches/UNKNOWN/balls?since=0").status_code == 404
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_match_balls_empty_history_and_since_filtering_and_validation() -> None:
    engine, session_factory = _create_test_session_factory()
    _, inn1, inn2 = _seed_demo_match(session_factory)
    app.dependency_overrides[get_db] = _override_db(session_factory)
    try:
        client = TestClient(app)

        # Empty history for seeded demo match
        empty_resp = client.get("/api/matches/demo/balls?since=0")
        assert empty_resp.status_code == 200
        assert empty_resp.json() == {"balls": []}

        # Insert balls out of insertion order to confirm explicit ascending seq ordering
        with session_factory() as db:
            db.add_all(
                [
                    Ball(
                        match_id="demo",
                        innings_id=inn2.id,
                        sequence_number=3,
                        over_number=0,
                        ball_in_over=1,
                        batsman_runs=6,
                        extras=0,
                        total_runs=6,
                        is_legal_delivery=True,
                    ),
                    Ball(
                        match_id="demo",
                        innings_id=inn1.id,
                        sequence_number=1,
                        over_number=0,
                        ball_in_over=1,
                        batsman_runs=1,
                        extras=0,
                        total_runs=1,
                        is_legal_delivery=True,
                    ),
                    Ball(
                        match_id="demo",
                        innings_id=inn1.id,
                        sequence_number=2,
                        over_number=0,
                        ball_in_over=2,
                        batsman_runs=0,
                        extras=1,
                        total_runs=1,
                        extra_type="wide",
                        is_legal_delivery=False,
                    ),
                ]
            )
            db.commit()

        all_resp = client.get("/api/matches/demo/balls?since=0")
        assert all_resp.status_code == 200
        balls = all_resp.json()["balls"]
        assert [b["sequence_number"] for b in balls] == [1, 2, 3]
        assert [b["innings_number"] for b in balls] == [1, 1, 2]
        assert balls[0]["batter"] is None
        assert balls[0]["bowler"] is None
        assert balls[0]["created_at"]

        since_1 = client.get("/api/matches/demo/balls?since=1")
        assert since_1.status_code == 200
        assert [b["sequence_number"] for b in since_1.json()["balls"]] == [2, 3]

        since_3 = client.get("/api/matches/demo/balls?since=3")
        assert since_3.status_code == 200
        assert since_3.json() == {"balls": []}

        # Invalid since values rejected with 422
        assert client.get("/api/matches/demo/balls?since=-1").status_code == 422
        assert client.get("/api/matches/demo/balls?since=abc").status_code == 422
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_matches_returns_503_when_database_unavailable(monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    isolated_settings = Settings(_env_file=None)
    fresh_manager = DatabaseManager()
    get_settings.cache_clear()
    try:
        with (
            patch("app.db.session.get_settings", return_value=isolated_settings),
            patch("app.db.session.database_manager", fresh_manager),
        ):
            client = TestClient(app)
            for path in ("/api/matches", "/api/matches/demo", "/api/matches/demo/balls"):
                response = client.get(path)
                assert response.status_code == 503
                assert response.json() == {"detail": "Database is unavailable."}
    finally:
        get_settings.cache_clear()


def test_matches_handles_sqlalchemy_error_without_leaking_details() -> None:
    def _failing_get_db():
        raise OperationalError("SELECT * FROM matches", {}, Exception("super-secret-host"))

    app.dependency_overrides[get_db] = _failing_get_db
    try:
        client = TestClient(app)
        for path in ("/api/matches", "/api/matches/demo", "/api/matches/demo/balls"):
            response = client.get(path)
            assert response.status_code == 503
            assert response.json() == {"detail": "Database is unavailable."}
            assert "super-secret-host" not in response.text
            assert "SELECT" not in response.text
    finally:
        app.dependency_overrides.clear()
