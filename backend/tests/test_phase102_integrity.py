"""Phase 10.2 backend tests: migration safety, persistence guards, pagination, series grouping, identities, timestamps."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from app.api import global_cricket as global_cricket_api
from app.core.config import Settings
from app.db.migrations import _db_error_types
from app.main import app
from app.services.cricket_data.base import (
    ExternalBattingEntry,
    ExternalBowlingEntry,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ExternalTeam,
    ProviderStatusSnapshot,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.normalizer import (
    clean_tournament_name,
    normalize_cricketdata_cricscore,
    normalize_series_name,
)
from app.services.cricket_data.persistence import (
    _match_to_params,
    _UPSERT_MATCH_SQL,
    upsert_external_matches,
)
from app.services.cricket_data.platform_service import (
    _is_valid_player_name,
    get_player_profile,
    get_team_profile,
    list_players,
    list_series,
    list_teams,
)
from app.services.cricket_data.status_validator import compute_freshness
from app.services.cricket_data.sync_service import CricketDataSyncService

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_0007 = REPO_ROOT / "database" / "migrations" / "0007_external_cricket_matches.sql"


def _cfg(**overrides) -> Settings:
    defaults: dict = {
        "cricket_data_api_key": "cd_p102_fake_key",
        "cricket_sync_enabled": False,
        "simulator_enabled": False,
        "database_url": None,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


class _DummyProvider:
    provider_name = "cricketdata"
    attribution = "Data powered by CricketData.org"

    async def fetch_current_matches(self):
        raise AssertionError("Must not call external provider")

    async def fetch_fixtures(self):
        raise AssertionError("Must not call external provider")

    async def fetch_match_scorecard(self, _pid: str):
        raise AssertionError("Must not call external provider")


def _new_service() -> CricketDataSyncService:
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    return CricketDataSyncService(provider=_DummyProvider(), cache=cache)


def test_migration_0007_sql_hardening_and_dbapi_error_types() -> None:
    sql = MIGRATION_0007.read_text(encoding="utf-8")
    assert "chk_external_matches_not_demo" in sql
    assert "chk_external_matches_canonical_id" in sql
    assert "uq_external_matches_provider_id" in sql
    assert "ON DELETE RESTRICT" in sql
    assert "idx_external_matches_home_team_lower" in sql
    assert "idx_external_matches_away_team_lower" in sql
    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "scheduler_state" in sql
    assert "last_attempted_fetch_at" in sql
    assert "next_live_refresh_at" in sql

    class _FakeDbApiError(Exception):
        pass

    class _FakeDialect:
        class dbapi:
            Error = _FakeDbApiError

    class _FakeEngine:
        dialect = _FakeDialect()

    errs = _db_error_types(_FakeEngine())  # type: ignore[arg-type]
    assert _FakeDbApiError in errs

    upsert_text = str(_UPSERT_MATCH_SQL)
    assert "public.external_matches.match_status IN ('completed', 'abandoned')" in upsert_text
    assert "scores_json = CASE" in upsert_text
    assert "public.matches" not in upsert_text


def test_persistence_guards_skip_demo_and_mismatched_ids() -> None:
    now = datetime(2026, 12, 23, 11, 0, tzinfo=timezone.utc)
    demo = ExternalMatch(
        id="demo",
        provider="cricketdata",
        provider_match_id="demo",
        name="Demo",
        match_status="live",
        status_text="Live",
        match_format="T20",
        category="other",
        is_womens=False,
        tournament_name=None,
        country=None,
        venue=None,
        scheduled_at=now,
        home_team=ExternalTeam(name="A"),
        away_team=ExternalTeam(name="B"),
        last_provider_fetch_at=now,
    )
    mismatch = ExternalMatch(
        id="wrong:123",
        provider="cricketdata",
        provider_match_id="123",
        name="Mismatch",
        match_status="live",
        status_text="Live",
        match_format="T20",
        category="other",
        is_womens=False,
        tournament_name=None,
        country=None,
        venue=None,
        scheduled_at=now,
        home_team=ExternalTeam(name="A"),
        away_team=ExternalTeam(name="B"),
        last_provider_fetch_at=now,
    )
    valid = ExternalMatch(
        id="cricketdata:123",
        provider="cricketdata",
        provider_match_id="123",
        name="A vs B",
        match_status="completed",
        status_text="A won",
        match_format="T20",
        category="international",
        is_womens=False,
        tournament_name="Test Series",
        country="India",
        venue="Mumbai, India",
        scheduled_at=now,
        home_team=ExternalTeam(name="A"),
        away_team=ExternalTeam(name="B"),
        scores=(ExternalInningsScore(inning="A Inning 1", runs=150, wickets=4, overs="20"),),
        last_provider_fetch_at=now,
    )
    session = MagicMock()
    written = upsert_external_matches(session, [demo, mismatch, valid])
    assert written == 1
    assert session.execute.call_count == 1
    assert session.commit.call_count == 1
    params = _match_to_params(valid)
    assert params["id"] == "cricketdata:123"
    assert '"runs": 150' in params["scores_json"]


def test_pagination_over_200_matches_has_zero_gaps_or_duplicates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _new_service()
    base = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(235):
        m = normalize_cricketdata_cricscore(
            {
                "id": f"hist-{i:03d}",
                "dateTimeGMT": (base + timedelta(hours=i % 48)).isoformat(),
                "matchType": "odi" if i % 2 == 0 else "t20",
                "status": "Team A won by 10 runs",
                "ms": "result",
                "t1": "Team A [TMA]",
                "t2": "Team B [TMB]",
                "t1s": "250/5 (50)",
                "t2s": "240/9 (50)",
                "series": "Historical Trophy 2026",
            },
            fetched_at=datetime.now(timezone.utc),
        )
        assert m is not None
        rows.append(m)
    service._upsert_matches(rows)

    import app.main as app_main

    monkeypatch.setattr(global_cricket_api, "cricket_data_sync_service", service)
    monkeypatch.setattr(global_cricket_api, "get_settings", lambda: _cfg())
    monkeypatch.setattr(app_main, "get_settings", lambda: _cfg(cricket_data_api_key=None))

    with TestClient(app) as client:
        p1 = client.get("/api/global/matches?status=recent&page=1&page_size=200")
        p2 = client.get("/api/global/matches?status=recent&page=2&page_size=200")
        assert p1.status_code == 200 and p2.status_code == 200
        b1, b2 = p1.json(), p2.json()
        assert b1["total"] == 235 and b2["total"] == 235
        ids1 = [m["id"] for m in b1["matches"]]
        ids2 = [m["id"] for m in b2["matches"]]
        assert len(ids1) == 200 and len(ids2) == 35
        assert len(set(ids1) & set(ids2)) == 0
        assert len(set(ids1) | set(ids2)) == 235


def test_vijay_hazare_knockout_series_grouping_preserves_plate_division() -> None:
    service = _new_service()
    raw_series_samples = [
        "Vijay Hazare Trophy Elite 2026-27",
        "1st Quarter-Final (A1 v C2), Vijay Hazare Trophy Elite 2026-27",
        "2nd Quarter-Final (B1 v D2), Vijay Hazare Trophy Elite 2026-27",
        "3rd Quarter-Final (C1 v A2), Vijay Hazare Trophy Elite 2026-27",
        "4th Quarter-Final (D1 v B2), Vijay Hazare Trophy Elite 2026-27",
        "1st Semi Final Winner of (Q1 v Q4), Vijay Hazare Trophy Elite 2026-27",
        "2nd Semi Final Winner of (Q2 v Q3), Vijay Hazare Trophy Elite 2026-27",
        "Vijay Hazare Trophy Plate 2026",
    ]
    for s in raw_series_samples[:-1]:
        assert normalize_series_name(s) == "Vijay Hazare Trophy Elite 2026-27"
    assert normalize_series_name(raw_series_samples[-1]) == "Vijay Hazare Trophy Plate 2026"
    assert (
        clean_tournament_name("Group A, Vijay Hazare Trophy Elite 2026-27", "Gujarat vs Services")
        == "Vijay Hazare Trophy Elite 2026-27 (Group A)"
    )
    assert (
        normalize_series_name("Vijay Hazare Trophy Elite 2026-27 (Group A)")
        == "Vijay Hazare Trophy Elite 2026-27"
    )

    now = datetime.now(timezone.utc)
    for idx, series in enumerate(raw_series_samples):
        m = normalize_cricketdata_cricscore(
            {
                "id": f"vh-{idx}",
                "dateTimeGMT": "2026-12-23T03:30:00",
                "matchType": "list a",
                "status": "Match starts at 09:00 IST",
                "ms": "fixture",
                "t1": "Gujarat [GUJ]",
                "t2": "Hyderabad [HYD]",
                "series": series,
            },
            fetched_at=now,
        )
        assert m is not None
        service._upsert_matches([m])

    grouped = list_series(service, settings=_cfg())
    by_name = {s["name"]: s["match_count"] for s in grouped}
    assert by_name == {
        "Vijay Hazare Trophy Elite 2026-27": 7,
        "Vijay Hazare Trophy Plate 2026": 1,
    }


def test_canonical_team_no_short_name_collision_and_placeholder_player_filter() -> None:
    service = _new_service()
    now = datetime.now(timezone.utc)
    m_can = normalize_cricketdata_cricscore(
        {
            "id": "t-can",
            "dateTimeGMT": "2026-12-22T10:00:00",
            "matchType": "odi",
            "status": "Canada won by 20 runs",
            "ms": "result",
            "t1": "Canada [CAN]",
            "t2": "Nepal [NEP]",
            "series": "Associate Series",
        },
        fetched_at=now,
    )
    m_cant = normalize_cricketdata_cricscore(
        {
            "id": "t-cant",
            "dateTimeGMT": "2026-12-22T10:00:00",
            "matchType": "list a",
            "status": "Canterbury won by 5 wickets",
            "ms": "result",
            "t1": "Canterbury [CAN]",
            "t2": "Otago [OTA]",
            "series": "Ford Trophy 2026",
        },
        fetched_at=now,
    )
    m_tbd = normalize_cricketdata_cricscore(
        {
            "id": "t-tbd",
            "dateTimeGMT": "2026-12-25T10:00:00",
            "matchType": "t20",
            "status": "Match scheduled",
            "ms": "fixture",
            "t1": "TBD",
            "t2": "TBC",
            "series": "Future Knockout",
        },
        fetched_at=now,
    )
    assert m_can and m_cant and m_tbd
    service._upsert_matches([m_can, m_cant, m_tbd])

    teams = list_teams(service, settings=_cfg())
    team_names = {t["name"] for t in teams}
    assert "Canada" in team_names and "Canterbury" in team_names
    assert "TBD" not in team_names and "TBC" not in team_names

    # Attach cached scorecard containing real + placeholder/summary names
    service._scorecards_by_id[m_can.id] = ExternalMatchScorecard(
        match_id=m_can.id,
        provider="cricketdata",
        provider_match_id="t-can",
        innings=(
            ExternalScorecardInnings(
                inning="Canada Inning 1",
                batting=(
                    ExternalBattingEntry(player_name="Aaron Johnson", runs=62, balls=54),
                    ExternalBattingEntry(player_name="Extras", runs=12, balls=0),
                    ExternalBattingEntry(player_name="TBD", runs=0, balls=0),
                    ExternalBattingEntry(player_name="sub (Fielder)", runs=0, balls=0),
                ),
                bowling=(
                    ExternalBowlingEntry(player_name="Sandeep Lamichhane", overs="10", runs=35, wickets=3),
                    ExternalBowlingEntry(player_name="Unknown", overs="1", runs=5, wickets=0),
                ),
            ),
        ),
        fetched_at=now,
    )

    assert _is_valid_player_name("Aaron Johnson") is True
    assert _is_valid_player_name("Extras") is False
    assert _is_valid_player_name("sub (John)") is False
    assert _is_valid_player_name("TBD") is False

    players, sc_count = list_players(service)
    assert sc_count == 1
    pnames = {p["name"] for p in players}
    assert pnames == {"Aaron Johnson", "Sandeep Lamichhane"}
    assert get_player_profile(service, "extras") is None

    can_profile = get_team_profile(service, "canada", settings=_cfg())
    assert can_profile is not None
    assert [p["name"] for p in can_profile["observed_players"]] == ["Aaron Johnson"]
    assert "NOT official career statistics" in can_profile["stats_scope_note"] or "not official career statistics" in can_profile["stats_scope_note"]


def test_future_clock_skew_timestamp_is_rejected_as_unknown_stale() -> None:
    now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    # Slight drift (30s) is tolerated cleanly
    age_ok, state_ok, stale_ok = compute_freshness(
        match_status="live",
        last_provider_fetch_at=now + timedelta(seconds=30),
        now=now,
    )
    assert age_ok == 0 and state_ok == "FRESH" and stale_ok is False

    # Future timestamp (>60s ahead) must NEVER masquerade as 0s FRESH
    age_bad, state_bad, stale_bad = compute_freshness(
        match_status="live",
        last_provider_fetch_at=now + timedelta(minutes=10),
        now=now,
    )
    assert age_bad is None and state_bad == "UNKNOWN" and stale_bad is True
