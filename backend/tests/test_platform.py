"""Tests for Phase 10 platform APIs, provider registry, AI grounding, and migration runner fix."""

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import platform as platform_api
from app.core.config import Settings, get_settings
from app.core.security import create_access_token
from app.db.base import Base
from app.db.migrations import _exec_raw_sql
from app.db.session import get_db
from app.main import app
from app.models import User
from app.services.cricket_data.base import (
    ExternalBattingEntry,
    ExternalBowlingEntry,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.normalizer import normalize_cricketdata_cricscore, normalize_cricketdata_match
from app.services.cricket_data.registry import (
    ProviderRegistry,
    build_canonical_match_identity,
    detect_match_conflict,
)
from app.services.cricket_data.sync_service import CricketDataSyncService

TEST_SECRET = "krikbuzz-phase10-test-secret-key-at-least-32-chars!"


def _make_settings() -> Settings:
    return Settings(
        _env_file=None,
        secret_key=TEST_SECRET,
        cricket_data_api_key="fake_cd_key_phase10",
        cricket_sync_enabled=False,
        simulator_enabled=False,
        database_url=None,
    )


def _make_seeded_service() -> tuple[CricketDataSyncService, MagicMock]:
    fake_provider = MagicMock()
    fake_provider.provider_name = "cricketdata"
    fake_provider.attribution = "Data powered by CricketData.org"
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    service = CricketDataSyncService(provider=fake_provider, cache=cache)
    now = datetime.now(timezone.utc)

    ind_sl = normalize_cricketdata_cricscore(
        {
            "id": "ind-sl-1",
            "dateTimeGMT": "2026-12-22T13:30:00",
            "matchType": "t20",
            "status": "India won by 5 wkts",
            "ms": "result",
            "t1": "India [IND]",
            "t2": "Sri Lanka [SL]",
            "t1s": "169/5 (16.3)",
            "t2s": "168/8 (20)",
            "t1img": "https://cdn.example.com/ind.png",
            "t2img": "https://cdn.example.com/sl.png",
            "series": "Sri Lanka tour of India, 2026",
        },
        fetched_at=now,
    )
    ind_sl_up = normalize_cricketdata_cricscore(
        {
            "id": "ind-sl-2",
            "dateTimeGMT": "2026-12-24T13:30:00",
            "matchType": "t20",
            "status": "Match starts at Dec 24, 13:30 GMT",
            "ms": "fixture",
            "t1": "India [IND]",
            "t2": "Sri Lanka [SL]",
            "series": "Sri Lanka tour of India, 2026",
        },
        fetched_at=now,
    )
    assert ind_sl is not None and ind_sl_up is not None
    service._upsert_matches([ind_sl, ind_sl_up])
    service._scorecards_by_id["cricketdata:ind-sl-1"] = ExternalMatchScorecard(
        match_id="cricketdata:ind-sl-1",
        provider="cricketdata",
        provider_match_id="ind-sl-1",
        innings=(
            ExternalScorecardInnings(
                inning="Sri Lanka Inning 1",
                batting=(ExternalBattingEntry("Kamindu Mendis", "c & b Axar", 58, 26, 6, 3, 223.1),),
                bowling=(ExternalBowlingEntry("Axar Patel", "4", 0, 26, 4, 6.5),),
            ),
            ExternalScorecardInnings(
                inning="India Inning 1",
                batting=(ExternalBattingEntry("Abhishek Sharma", "not out", 48, 19, 5, 3, 252.6),),
                bowling=(),
            ),
        ),
        ball_by_ball_available=False,
    )
    return service, fake_provider


def test_registry_identity_and_conflict_detection() -> None:
    assert build_canonical_match_identity("CricketData", "abc-1") == "cricketdata:abc-1"
    with pytest.raises(ValueError):
        build_canonical_match_identity("demo", "demo")

    now = datetime.now(timezone.utc)
    completed = normalize_cricketdata_cricscore(
        {
            "id": "m-1",
            "ms": "result",
            "status": "India won by 5 wkts",
            "t1": "India [IND]",
            "t2": "Sri Lanka [SL]",
            "series": "Sri Lanka tour of India, 2026",
        },
        fetched_at=now,
    )
    contradictory = normalize_cricketdata_match(
        {
            "id": "m-1",
            "name": "India vs Sri Lanka",
            "matchStarted": False,
            "matchEnded": False,
            "teams": ["India", "Sri Lanka"],
            "score": [{"r": 120, "w": 2, "o": 15, "inning": "India Inning 1"}],
        },
        source_endpoint="matches",
        fetched_at=now,
    )
    assert completed is not None and contradictory is not None
    conflict = detect_match_conflict(completed, contradictory)
    assert conflict is not None
    assert conflict.resolution == "retained_terminal_state"

    reg = ProviderRegistry()
    reg.record_conflict(conflict)
    assert len(reg.list_conflicts()) == 1


def test_platform_endpoints_series_teams_players_stats_search_and_honest_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, fake_provider = _make_seeded_service()
    cfg = _make_settings()
    import app.main as app_main

    monkeypatch.setattr(platform_api, "cricket_data_sync_service", service)
    monkeypatch.setattr(platform_api, "get_settings", lambda: cfg)
    monkeypatch.setattr(app_main, "get_settings", lambda: _make_settings())

    with TestClient(app) as client:
        caps = client.get("/api/platform/capabilities")
        assert caps.status_code == 200
        assert caps.json()["capabilities"]["official_rankings"] is False
        assert caps.json()["capabilities"]["news"] is False
        assert caps.json()["capabilities"]["videos"] is False
        assert caps.json()["capabilities"]["ball_by_ball_commentary"] is False

        series = client.get("/api/platform/series")
        assert series.status_code == 200
        assert series.json()["total"] == 1
        s_id = series.json()["series"][0]["id"]
        detail = client.get(f"/api/platform/series/{s_id}")
        assert detail.status_code == 200
        assert detail.json()["points_table_available"] is False
        assert detail.json()["squads_available"] is False
        assert client.get("/api/platform/series/missing-series").status_code == 404

        teams = client.get("/api/platform/teams")
        assert teams.status_code == 200
        assert teams.json()["total"] == 2
        ind = client.get("/api/platform/teams/india")
        assert ind.status_code == 200
        assert ind.json()["wins_in_synced"] == 1
        assert ind.json()["rankings_available"] is False

        players = client.get("/api/platform/players")
        assert players.status_code == 200
        assert players.json()["cached_scorecards_count"] == 1
        assert players.json()["total"] == 3
        kamindu = client.get("/api/platform/players/kamindu-mendis")
        assert kamindu.status_code == 200
        assert kamindu.json()["runs"] == 58

        stats = client.get("/api/platform/statistics")
        assert stats.status_code == 200
        assert stats.json()["top_run_scorers"][0]["player_name"] == "Kamindu Mendis"
        assert stats.json()["top_wicket_takers"][0]["player_name"] == "Axar Patel"
        assert "NOT official" in stats.json()["disclaimer"]

        for endpoint in ("/api/platform/rankings", "/api/platform/news", "/api/platform/videos"):
            r = client.get(endpoint)
            assert r.status_code == 200
            assert r.json()["available"] is False
            assert r.json()["items"] == []

        # Unified search triggers ZERO upstream provider calls
        search = client.get("/api/platform/search?q=Kamindu")
        assert search.status_code == 200
        assert search.json()["players"][0]["name"] == "Kamindu Mendis"
        fake_provider.fetch_match_scorecard.assert_not_called()


def test_platform_ai_requires_auth_and_uses_grounded_cached_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, _ = _make_seeded_service()
    cfg = _make_settings()
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _fk(conn, _rec) -> None:
        cur = conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with factory() as db:
        user = User(name="Fan", email="fan@example.com", password_hash="hashed", role="fan", is_active=True)
        db.add(user)
        db.commit()
        db.refresh(user)
        token = create_access_token(user_id=user.id, role=user.role, settings=cfg)

    def _override_db():
        with factory() as session:
            yield session

    import app.api.dependencies as api_deps
    import app.main as app_main

    monkeypatch.setattr(platform_api, "cricket_data_sync_service", service)
    monkeypatch.setattr(platform_api, "get_settings", lambda: cfg)
    monkeypatch.setattr(api_deps, "get_settings", lambda: cfg)
    monkeypatch.setattr(app_main, "get_settings", lambda: cfg)
    monkeypatch.setattr(platform_api.gemini_client, "generate_text", AsyncMock(return_value=("India won by 5 wkts.", "gemini-3.5-flash-lite")))
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: cfg
    try:
        with TestClient(app) as client:
            unauth = client.post("/api/platform/ai/ask", json={"question": "Who won?"})
            assert unauth.status_code == 401

            auth_res = client.post(
                "/api/platform/ai/ask",
                json={"question": "Who won India vs Sri Lanka?"},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert auth_res.status_code == 200
            assert auth_res.json()["answer"] == "India won by 5 wkts."
            assert auth_res.json()["grounded_records_used"] >= 1
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_exec_raw_sql_uses_raw_dbapi_cursor_for_postgresql_percent_safety() -> None:
    sql_with_percent = "DO $$ BEGIN RAISE EXCEPTION 'Invalid seq %', 1; END $$;"
    fake_cursor = MagicMock()
    fake_driver_conn = MagicMock()
    fake_driver_conn.cursor.return_value = fake_cursor

    fake_conn = MagicMock()
    fake_conn.dialect.name = "postgresql"
    fake_conn.connection.driver_connection = fake_driver_conn

    _exec_raw_sql(fake_conn, sql_with_percent)
    fake_cursor.execute.assert_called_once_with(sql_with_percent)
    fake_cursor.close.assert_called_once()
    fake_conn.exec_driver_sql.assert_not_called()
