"""Regression tests for Bug 1 (scorecard starvation & honest refresh status)
and Bug 2 (live status normalization & consistent Live filtering).
"""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

import app.api.global_cricket as global_cricket_api
import app.main as app_main
from app.core.config import Settings
from app.main import app
from app.services.cricket_data.base import (
    CricketDataUnavailableError,
    ExternalBattingEntry,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ExternalTeam,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.coordinator import LeaderLease
from app.services.cricket_data.status_validator import validate_match_status
from app.services.cricket_data.sync_service import CricketDataSyncService


def _cfg(**overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "_env_file": None,
        "cricket_data_api_key": "test-key-value",
        "cricket_sync_enabled": True,
        "cricket_live_fresh_seconds": 150,
        "cricket_live_delayed_seconds": 360,
        "cricket_min_reserve_hits": 0,
        "cricket_scorecard_hit_cost": 10,
        "cricket_scorecard_min_remaining_hits": 10,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _live_match(
    pid: str,
    *,
    category: str = "international",
    runs: int = 120,
    wickets: int = 3,
    overs: str = "20",
    fetched_at: datetime | None = None,
    status: str = "live",
    confidence: str = "verified",
) -> ExternalMatch:
    now = datetime.now(timezone.utc)
    return ExternalMatch(
        id=f"cricketdata:{pid}",
        provider="cricketdata",
        provider_match_id=pid,
        name=f"Team A {pid} vs Team B {pid}",
        match_status=status,
        status_text="In progress" if status == "live" else status.title(),
        match_format="TEST" if category == "international" else "LIST_A",
        category=category,
        is_womens=False,
        tournament_name="Series",
        country=None,
        venue=None,
        scheduled_at=now - timedelta(hours=2),
        home_team=ExternalTeam("Team A"),
        away_team=ExternalTeam("Team B"),
        scores=(ExternalInningsScore("Team A Inning 1", runs, wickets, overs),),
        last_provider_fetch_at=fetched_at or now,
        last_successful_sync_at=fetched_at or now,
        status_confidence=confidence,
        status_reason="cricscore_ms_live" if status == "live" else "test_fixture",
        raw_status={"provider_ms": "live" if status == "live" else status},
    )


def _scorecard(match_id: str, pid: str, *, fetched_at: datetime) -> ExternalMatchScorecard:
    return ExternalMatchScorecard(
        match_id=match_id,
        provider="cricketdata",
        provider_match_id=pid,
        innings=(
            ExternalScorecardInnings(
                inning="Team A Inning 1",
                batting=(ExternalBattingEntry(player_name="Batter One", runs=45, balls=60),),
            ),
        ),
        fetched_at=fetched_at,
    )


def _new_service(*, redis_connected: bool = True) -> CricketDataSyncService:
    provider = MagicMock()
    provider.provider_name = "cricketdata"
    provider.attribution = "Data powered by CricketData.org"
    provider.fetch_match_scorecard = AsyncMock()
    rm = MagicMock(is_connected=redis_connected, client=None)
    rm.ensure_connected = AsyncMock(return_value=redis_connected)
    cache = CricketDataCacheService(redis_mgr=rm)
    return CricketDataSyncService(provider=provider, cache=cache)


def test_auto_scorecard_prioritizes_severely_stale_live_over_missing_domestic() -> None:
    svc = _new_service()
    now_utc = datetime.now(timezone.utc)
    eng_sa = _live_match("eng-sa", category="international", runs=255, overs="79.4", fetched_at=now_utc)
    dom_missing = _live_match("dom-1", category="domestic", runs=50, overs="10", fetched_at=now_utc)
    svc._matches_by_id = {eng_sa.id: eng_sa, dom_missing.id: dom_missing}
    # Eng vs SA scorecard is 16 hours behind live progress.
    svc._scorecards_by_id[eng_sa.id] = _scorecard(
        eng_sa.id,
        "eng-sa",
        fetched_at=now_utc - timedelta(hours=16),
    )
    svc._scorecard_progress_by_id[eng_sa.id] = (1, 238, 117)

    chosen = svc._select_auto_scorecard_candidate(100.0, now_utc=now_utc)
    assert chosen is not None
    assert chosen.id == eng_sa.id


def test_auto_scorecard_prioritizes_international_missing_over_domestic_missing() -> None:
    svc = _new_service()
    shared_ts = datetime.now(timezone.utc)
    dom_missing = _live_match("dom-1", category="domestic", runs=40, overs="8", fetched_at=shared_ts)
    intl_missing = _live_match("intl-1", category="international", runs=40, overs="8", fetched_at=shared_ts)
    svc._matches_by_id = {dom_missing.id: dom_missing, intl_missing.id: intl_missing}

    chosen = svc._select_auto_scorecard_candidate(100.0, now_utc=shared_ts)
    assert chosen is not None
    assert chosen.id == intl_missing.id


def test_scorecard_refresh_status_honest_when_exhausted_vs_scheduled(monkeypatch) -> None:
    svc = _new_service(redis_connected=True)
    cfg = _cfg()
    now_utc = datetime.now(timezone.utc)
    eng_sa = _live_match("eng-sa", category="international", runs=255, overs="79.4", fetched_at=now_utc)
    svc._matches_by_id[eng_sa.id] = eng_sa
    svc._scorecards_by_id[eng_sa.id] = _scorecard(
        eng_sa.id,
        "eng-sa",
        fetched_at=now_utc - timedelta(hours=16),
    )
    svc._scorecard_progress_by_id[eng_sa.id] = (1, 238, 117)
    svc._is_scheduler_task_active = lambda: True  # type: ignore[method-assign]
    svc._coordinator._lease = None

    # Standby instance (not Redis leader) must report refresh_scheduled=False even with quota.
    svc._cache.record_quota(20, 100)
    sched, next_at = svc.get_scorecard_refresh_status(eng_sa.id, settings=cfg)
    assert sched is False and next_at is None

    svc._coordinator._lease = LeaderLease(owner_token="leader-1", fencing_token=1)

    # Exhausted quota (100/100) must report refresh_scheduled=False.
    svc._cache.record_quota(100, 100)
    sched, next_at = svc.get_scorecard_refresh_status(eng_sa.id, settings=cfg)
    assert sched is False and next_at is None

    # Below 12-hit live floor (7 remaining) must report refresh_scheduled=False.
    svc._cache.record_quota(93, 100)
    sched, next_at = svc.get_scorecard_refresh_status(eng_sa.id, settings=cfg)
    assert sched is False and next_at is None

    # Healthy headroom (80 remaining) must report refresh_scheduled=True with next timestamp.
    svc._cache.record_quota(20, 100)
    svc._next_live_refresh_at = now_utc + timedelta(seconds=60)
    sched, next_at = svc.get_scorecard_refresh_status(eng_sa.id, settings=cfg)
    assert sched is True and next_at is not None

    monkeypatch.setattr(global_cricket_api, "cricket_data_sync_service", svc)
    monkeypatch.setattr(global_cricket_api, "get_settings", lambda: cfg)
    monkeypatch.setattr(app_main, "get_settings", lambda: _cfg(cricket_data_api_key=None))
    with TestClient(app) as client:
        resp = client.get(f"/api/matches/{eng_sa.id}/scorecard")
        assert resp.status_code == 200
        body = resp.json()
        assert body["scorecard_behind_live"] is True
        assert body["refresh_scheduled"] is True
        assert body["next_refresh_at"] is not None

        svc._cache.record_quota(100, 100)
        resp2 = client.get(f"/api/matches/{eng_sa.id}/scorecard")
        assert resp2.status_code == 200
        body2 = resp2.json()
        assert body2["scorecard_behind_live"] is True
        assert body2["refresh_scheduled"] is False
        assert body2["next_refresh_at"] is None


def test_failed_scorecard_refresh_preserves_existing_valid_scorecard() -> None:
    svc = _new_service(redis_connected=True)
    cfg = _cfg()
    now_utc = datetime.now(timezone.utc)
    m = _live_match("keep-sc", runs=180, overs="25", fetched_at=now_utc)
    old_sc = _scorecard(m.id, "keep-sc", fetched_at=now_utc - timedelta(hours=2))
    svc._matches_by_id[m.id] = m
    svc._scorecards_by_id[m.id] = old_sc
    svc._scorecard_progress_by_id[m.id] = (1, 60, 50)
    svc._cache.record_quota(20, 100)
    svc._provider.fetch_match_scorecard = AsyncMock(
        side_effect=CricketDataUnavailableError("upstream failure")
    )
    svc._coordinator.acquire_scorecard_lock = AsyncMock(
        return_value=MagicMock(lock_token="tok", fencing_token=1)
    )
    svc._coordinator.renew_scorecard_lock = AsyncMock(return_value=True)
    svc._coordinator.release_scorecard_lock = AsyncMock()
    svc._coordinator.reserve_quota = AsyncMock(
        return_value=(
            "ok",
            MagicMock(),
            MagicMock(
                utc_day=now_utc.strftime("%Y-%m-%d"),
                telemetry_valid=True,
                hits_today=20,
                hits_limit=100,
                uncertain_hits=0,
                quota_uncertain=False,
                cooldown_remaining_seconds=0,
            ),
        )
    )
    svc._coordinator.release_reservation = AsyncMock(return_value=None)
    svc._cache.get_json = AsyncMock(return_value=None)

    result = asyncio.run(svc.get_scorecard(m.id, settings=cfg, allow_provider_fetch=True))
    assert result is not None
    assert result.fetched_at == old_sc.fetched_at
    assert result.innings[0].batting[0].player_name == "Batter One"


def test_validate_match_status_normalizes_live_aliases_without_promoting_other() -> None:
    for alias in ("LIVE", "IN_PROGRESS", "in progress", "in-progress", "first_innings", "second_innings"):
        res = validate_match_status(
            status_text=None,
            match_started=None,
            match_ended=None,
            provider_ms=alias,
            has_scores=True,
            has_scheduled_at=True,
            both_teams_placeholder=False,
            source_endpoint="cricScore",
        )
        assert res.status == "live" and res.confidence == "verified", alias

    other_res = validate_match_status(
        status_text=None,
        match_started=None,
        match_ended=None,
        provider_ms="other",
        has_scores=False,
        has_scheduled_at=False,
        both_teams_placeholder=False,
        source_endpoint="cricScore",
    )
    assert other_res.status != "live"


def test_query_matches_live_aliases_and_include_stale_live_api(monkeypatch) -> None:
    svc = _new_service(redis_connected=True)
    cfg = _cfg()
    now_utc = datetime.now(timezone.utc)
    fresh_live = _live_match("fresh-1", fetched_at=now_utc - timedelta(seconds=20))
    stale_live = _live_match("stale-1", fetched_at=now_utc - timedelta(hours=2))
    upcoming = _live_match("up-1", status="upcoming", fetched_at=now_utc)
    completed = _live_match("done-1", status="completed", fetched_at=now_utc)
    svc._matches_by_id = {
        fresh_live.id: fresh_live,
        stale_live.id: stale_live,
        upcoming.id: upcoming,
        completed.id: completed,
    }

    # Strict default returns only fresh verified live matches.
    strict_rows, strict_total, _ = svc.query_matches(status="live", settings=cfg, now=now_utc)
    assert strict_total == 1
    assert [m.id for m in strict_rows] == [fresh_live.id]

    # include_stale_live=True returns fresh first, then stale verified live, excluding upcoming/completed.
    for alias in ("live", "LIVE", "IN_PROGRESS", "first_innings", "second_innings"):
        rows, total, _ = svc.query_matches(
            status=alias,
            include_stale_live=True,
            settings=cfg,
            now=now_utc,
        )
        assert total == 2, alias
        assert [m.id for m in rows] == [fresh_live.id, stale_live.id], alias

    # Upcoming and recent filters stay isolated.
    up_rows, up_total, _ = svc.query_matches(status="upcoming", settings=cfg, now=now_utc)
    assert up_total == 1 and up_rows[0].id == upcoming.id
    rec_rows, rec_total, _ = svc.query_matches(status="recent", settings=cfg, now=now_utc)
    assert rec_total == 1 and rec_rows[0].id == completed.id

    # Fresh live count badge remains strictly fresh-only (1, not 2).
    assert svc.get_status(cfg).live_match_count == 1

    monkeypatch.setattr(global_cricket_api, "cricket_data_sync_service", svc)
    monkeypatch.setattr(global_cricket_api, "get_settings", lambda: cfg)
    monkeypatch.setattr(app_main, "get_settings", lambda: _cfg(cricket_data_api_key=None))
    with TestClient(app) as client:
        r_strict = client.get("/api/global/matches?status=live")
        assert r_strict.status_code == 200
        assert r_strict.json()["total"] == 1

        r_all_live = client.get("/api/global/matches?status=live&include_stale_live=true")
        assert r_all_live.status_code == 200
        body = r_all_live.json()
        assert body["total"] == 2
        assert [m["id"] for m in body["matches"]] == [fresh_live.id, stale_live.id]
        assert body["matches"][1]["is_stale"] is True
        assert body["provider_status"]["live_match_count"] == 1
