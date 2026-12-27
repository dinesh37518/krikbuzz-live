"""Phase 10.3 regression tests: strict verified-only quarantine, SL-W vs AUS-W root cause, identity, provenance, restart safety."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from app.api import global_cricket as global_cricket_api
from app.api import platform as platform_api
from app.core.config import Settings
from app.main import app
from app.services.cricket_data.base import (
    ExternalBattingEntry,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ExternalTeam,
    ProviderStatusSnapshot,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.normalizer import (
    normalize_cricketdata_cricscore,
    normalize_cricketdata_match,
    normalize_cricketdata_scorecard,
)
from app.services.cricket_data.platform_service import (
    get_platform_statistics,
    list_players,
    list_series,
    list_teams,
)
from app.services.cricket_data.status_validator import validate_match_for_public_display
from app.services.cricket_data.sync_service import CricketDataSyncService


def _cfg(**overrides) -> Settings:
    defaults: dict = {
        "cricket_data_api_key": "cd_p103_fake_key",
        "cricket_sync_enabled": False,
        "simulator_enabled": False,
        "database_url": None,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


class _NoCallProvider:
    provider_name = "cricketdata"
    attribution = "Data powered by CricketData.org"

    def __init__(self) -> None:
        self.scorecard_calls: list[str] = []

    async def fetch_current_matches(self):
        raise AssertionError("No external provider call allowed in Phase 10.3 tests")

    async def fetch_fixtures(self):
        raise AssertionError("No external provider call allowed in Phase 10.3 tests")

    async def fetch_match_scorecard(self, pid: str):
        self.scorecard_calls.append(pid)
        raise AssertionError("Must NOT burn 10-hit scorecard quota on quarantined/unknown IDs")


def _new_service() -> tuple[CricketDataSyncService, _NoCallProvider]:
    provider = _NoCallProvider()
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    return CricketDataSyncService(provider=provider, cache=cache), provider


def _slw_ausw_problematic_record(fetched_at: datetime | None = None) -> ExternalMatch:
    m = normalize_cricketdata_match(
        {
            "id": "be888eef-e0b8-49c5-b0f5-807257e312b7",
            "name": "Sri Lanka Women vs Australia Women, 1st ODI, Australia Women tour of Sri Lanka, 2026",
            "matchType": "odi",
            "status": "Match reduced to 45 overs due to rain - Australia Women opt to bowl",
            "venue": "Rangiri Dambulla International Stadium, Dambulla",
            "matchStarted": False,
            "matchEnded": False,
            "teams": ["Australia Women", "Sri Lanka Women"],
            "score": [{"r": 92, "w": 5, "o": 21, "inning": "Sri Lanka Women Inning 1"}],
            "tossWinner": "australia women",
            "tossChoice": "bowl",
        },
        source_endpoint="currentMatches",
        fetched_at=fetched_at or datetime.now(timezone.utc),
    )
    assert m is not None
    return m


def _valid_verified_match(pid: str = "valid-1", *, status: str = "completed") -> ExternalMatch:
    now = datetime.now(timezone.utc)
    if status == "completed":
        raw = {
            "id": pid,
            "dateTimeGMT": "2026-12-22T13:30:00",
            "matchType": "t20",
            "status": "India won by 5 wkts",
            "ms": "result",
            "t1": "India [IND]",
            "t2": "Sri Lanka [SL]",
            "t1s": "169/5 (16.3)",
            "t2s": "168/8 (20)",
            "series": "Sri Lanka tour of India, 2026",
        }
    elif status == "live":
        raw = {
            "id": pid,
            "dateTimeGMT": "2026-12-23T08:15:00",
            "matchType": "t20",
            "status": "Sydney Thunder need 10 runs in 12 balls",
            "ms": "live",
            "t1": "Sydney Thunder [SYT]",
            "t2": "Adelaide Strikers [ADS]",
            "t1s": "125/4 (18)",
            "t2s": "134/9 (20)",
            "series": "Big Bash League 2026-27",
        }
    else:
        raw = {
            "id": pid,
            "dateTimeGMT": "2026-12-28T08:15:00",
            "matchType": "odi",
            "status": "Match starts at Dec 28, 08:15 GMT",
            "ms": "fixture",
            "t1": "Canada [CAN]",
            "t2": "Nepal [NEP]",
            "series": "Associate Series 2026",
        }
    m = normalize_cricketdata_cricscore(raw, fetched_at=now)
    assert m is not None
    return m


def test_slw_ausw_unverified_record_is_quarantined_and_blocked_from_all_public_apis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, provider = _new_service()
    bad = _slw_ausw_problematic_record()
    good = _valid_verified_match("ind-sl-1", status="completed")

    assert bad.match_status == "unknown"
    assert bad.status_confidence == "unverified"
    assert bad.status_reason == "contradictory_scores_with_not_started"

    service._upsert_matches([bad, good])
    # Even if a scorecard was previously attached for the quarantined match ID,
    # it must NOT leak into /players, /statistics, /series, /teams, or /search!
    service._scorecards_by_id[bad.id] = ExternalMatchScorecard(
        match_id=bad.id,
        provider="cricketdata",
        provider_match_id=bad.provider_match_id,
        innings=(
            ExternalScorecardInnings(
                inning="Sri Lanka Women Inning 1",
                batting=(ExternalBattingEntry(player_name="Quarantined Batter", runs=44, balls=50),),
            ),
        ),
        fetched_at=datetime.now(timezone.utc),
    )

    import app.main as app_main

    monkeypatch.setattr(global_cricket_api, "cricket_data_sync_service", service)
    monkeypatch.setattr(global_cricket_api, "get_settings", lambda: _cfg())
    monkeypatch.setattr(platform_api, "cricket_data_sync_service", service)
    monkeypatch.setattr(platform_api, "get_settings", lambda: _cfg())
    monkeypatch.setattr(app_main, "get_settings", lambda: _cfg(cricket_data_api_key=None))

    with TestClient(app) as client:
        for st in ("all", "live", "upcoming", "recent", "unverified"):
            res = client.get(f"/api/global/matches?status={st}&page_size=200")
            assert res.status_code == 200
            ids = [m["id"] for m in res.json()["matches"]]
            assert bad.id not in ids
            if st == "unverified":
                assert ids == [] and res.json()["total"] == 0
            elif st in ("all", "recent"):
                assert ids == [good.id] and res.json()["total"] == 1

        # Direct detail and scorecard endpoints reject quarantined ID with 404 and 0 upstream hits
        assert client.get(f"/api/global/matches/{bad.id}").status_code == 404
        assert client.get(f"/api/matches/{bad.id}/scorecard").status_code == 404
        assert provider.scorecard_calls == []

        # Series, teams, players, statistics, and search exclude quarantined match and scorecard
        series_names = [s["name"] for s in client.get("/api/platform/series").json()["series"]]
        assert "Australia Women tour of Sri Lanka, 2026" not in series_names
        assert "Sri Lanka tour of India, 2026" in series_names

        team_names = [t["name"] for t in client.get("/api/platform/teams").json()["teams"]]
        assert "Australia Women" not in team_names

        search = client.get("/api/platform/search?q=Australia+Women").json()
        assert search["matches_total"] == 0 and search["teams"] == [] and search["series"] == []

        players = client.get("/api/platform/players").json()
        assert players["total"] == 0 and players["cached_scorecards_count"] == 0

        stats = client.get("/api/platform/statistics").json()
        assert stats["cached_scorecards_count"] == 0 and stats["top_run_scorers"] == []

        # Internal diagnostics still reports quarantined count for operators
        diag = client.get("/api/global/diagnostics").json()
        assert diag["cached_match_count"] == 1
        assert diag["quarantined_match_count"] == 1


def test_validation_gate_rejects_missing_id_ambiguous_teams_missing_date_stale_and_contradictory() -> None:
    now = datetime.now(timezone.utc)
    service, _ = _new_service()
    valid = service._apply_freshness(_valid_verified_match("ok-1", status="live"), settings=_cfg(), now=now)
    assert validate_match_for_public_display(valid) == (True, None)

    # Missing provider ID
    assert normalize_cricketdata_match({"name": "No ID"}) is None
    assert validate_match_for_public_display(replace(valid, provider_match_id=""))[0] is False
    assert validate_match_for_public_display(replace(valid, id="demo"))[0] is False

    # Ambiguous duplicate teams
    dup_teams = replace(valid, away_team=ExternalTeam(name="Sydney Thunder", short_name="SYT"))
    assert validate_match_for_public_display(dup_teams) == (False, "ambiguous_duplicate_teams")

    # Missing scheduled_at on live / upcoming
    assert validate_match_for_public_display(replace(valid, scheduled_at=None)) == (False, "missing_scheduled_at")
    upcoming_no_date = replace(_valid_verified_match("up-1", status="upcoming"), scheduled_at=None)
    assert validate_match_for_public_display(upcoming_no_date) == (False, "missing_scheduled_at")

    # Unknown status / unverified confidence
    assert validate_match_for_public_display(replace(valid, match_status="unknown"))[0] is False
    assert validate_match_for_public_display(replace(valid, status_confidence="unverified"))[0] is False

    # Stale live record & future clock-skew timestamp
    service, _ = _new_service()
    stale_live = replace(valid, id="cricketdata:stale-1", provider_match_id="stale-1", last_provider_fetch_at=now - timedelta(hours=1))
    future_live = replace(valid, id="cricketdata:fut-1", provider_match_id="fut-1", last_provider_fetch_at=now + timedelta(minutes=15))
    service._upsert_matches([stale_live, future_live])
    assert service.get_match("cricketdata:stale-1", settings=_cfg()) is None
    assert service.get_match("cricketdata:fut-1", settings=_cfg()) is None

    # Contradictory incoming payload MUST NOT overwrite already-verified completed match
    done = _valid_verified_match("done-1", status="completed")
    service._upsert_matches([done])
    contradictory_same_id = replace(_slw_ausw_problematic_record(), id=done.id, provider_match_id=done.provider_match_id)
    service._upsert_matches([contradictory_same_id])
    kept = service.get_match(done.id, settings=_cfg())
    assert kept is not None and kept.match_status == "completed"

    # Manually injected corrupt cached record is still filtered by query_matches() & get_match()
    corrupt = replace(_slw_ausw_problematic_record(), id="cricketdata:corrupt", provider_match_id="corrupt")
    service._matches_by_id[corrupt.id] = corrupt
    listed, total, _ = service.query_matches(settings=_cfg())
    assert all(m.id != corrupt.id for m in listed)
    assert service.get_match(corrupt.id, settings=_cfg()) is None
    assert total == 1


def test_scorecard_provenance_team_identity_classification_and_restart_hydration() -> None:
    # Scorecard normalizer stamps source_endpoint='match_scorecard' (NOT 'currentMatches').
    sc, norm_match = normalize_cricketdata_scorecard(
        {
            "id": "sc-provenance-1",
            "name": "India vs Australia, 1st T20I",
            "matchType": "t20",
            "status": "India won by 4 wkts",
            "dateTimeGMT": "2026-12-22T12:00:00Z",
            "matchStarted": True,
            "matchEnded": True,
            "teams": ["India", "Australia"],
            "scorecard": [],
        },
        fallback_match_id="sc-provenance-1",
    )
    assert sc.match_id == "cricketdata:sc-provenance-1"
    assert norm_match is not None and norm_match.source_endpoint == "match_scorecard"

    # National vs domestic vs franchise classification + no short_name collision
    service, _ = _new_service()
    m_can = _valid_verified_match("can-1", status="upcoming")
    m_cant = normalize_cricketdata_cricscore(
        {
            "id": "cant-1",
            "dateTimeGMT": "2026-12-28T05:00:00",
            "matchType": "list a",
            "status": "Match starts at Dec 28, 05:00 GMT",
            "ms": "fixture",
            "t1": "Canterbury [CAN]",
            "t2": "Otago [OTA]",
            "series": "Ford Trophy 2026",
        },
        fetched_at=datetime.now(timezone.utc),
    )
    m_bbl = _valid_verified_match("bbl-1", status="live")
    assert m_cant is not None
    service._upsert_matches([m_can, m_cant, m_bbl, _slw_ausw_problematic_record()])

    teams = {t["id"]: t for t in list_teams(service, settings=_cfg())}
    assert teams["canada"]["entity_type"] == "national_team" and teams["canada"]["country"] == "Canada"
    assert teams["canterbury"]["entity_type"] == "domestic_team" and teams["canterbury"]["country"] is None
    assert teams["sydney-thunder"]["entity_type"] == "franchise_team" and teams["sydney-thunder"]["country"] == "Australia"

    # Restart hydration keeps SL-W vs AUS-W quarantined and preserves sync/quota metadata
    exported = service.export_all_records()
    assert len(exported) == 4
    restarted, _ = _new_service()
    sync_ts = datetime(2026, 12, 23, 11, 45, tzinfo=timezone.utc)
    verified_n, quarantined_n = restarted.hydrate_from_records(
        exported,
        sync_state=ProviderStatusSnapshot(
            provider="cricketdata",
            is_configured=True,
            status="healthy",
            attribution="Data powered by CricketData.org",
            last_live_sync_at=sync_ts,
            hits_today=92,
            hits_limit=100,
            scheduler_state="running",
            persistence_mode="database",
        ),
    )
    assert verified_n == 3 and quarantined_n == 1
    assert restarted.get_match("cricketdata:be888eef-e0b8-49c5-b0f5-807257e312b7", settings=_cfg()) is None
    diag = restarted.get_diagnostics(_cfg())
    assert diag["hits_today"] == 92 and diag["last_successful_fetch_at"] == sync_ts
    assert diag["quarantined_match_count"] == 1
    assert len(list_series(restarted, settings=_cfg())) == 3
    assert list_players(restarted, settings=_cfg())[0] == []
    assert get_platform_statistics(restarted, settings=_cfg())["cached_scorecards_count"] == 0
