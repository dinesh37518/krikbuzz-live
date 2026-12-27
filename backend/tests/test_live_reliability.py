"""Phase 10.1 regression tests for live-score freshness, adaptive refresh, snapshot guard, and diagnostics."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from app.api import global_cricket as global_cricket_api
from app.core.config import Settings
from app.main import app
from app.services.cricket_data.base import (
    CricketDataRateLimitError,
    CricketDataTimeoutError,
    ProviderListResponse,
    ProviderQuotaInfo,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.normalizer import normalize_cricketdata_cricscore
from app.services.cricket_data.status_validator import compute_freshness
from app.services.cricket_data.sync_service import (
    CricketDataSyncService,
    is_regressive_live_snapshot,
    overs_to_balls,
)

FAKE_KEY = "cd_phase101_never_leak_key"


def _cfg(**overrides) -> Settings:
    defaults: dict = {
        "cricket_data_api_key": FAKE_KEY,
        "cricket_sync_enabled": False,
        "simulator_enabled": False,
        "database_url": None,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


def _bbl_match(
    *,
    t1s: str,
    t2s: str = "133/9 (20)",
    status: str = "Adelaide Strikers need 79 runs in 70 balls",
    fetched_at: datetime | None = None,
):
    return normalize_cricketdata_cricscore(
        {
            "id": "3d5b1a9a-e75e-4492-8950-cfe97cca0d08",
            "dateTimeGMT": "2026-12-23T08:15:00",
            "matchType": "t20",
            "status": status,
            "ms": "live",
            "t1": "Adelaide Strikers [ADS]",
            "t2": "Sydney Thunder [SYT]",
            "t1s": t1s,
            "t2s": t2s,
            "series": "Big Bash League 2026-27",
        },
        fetched_at=fetched_at or datetime.now(timezone.utc),
    )


class _AsyncFakeProvider:
    provider_name = "cricketdata"
    attribution = "Data powered by CricketData.org"

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.response: ProviderListResponse | Exception = ProviderListResponse()
        self.delay: float = 0.0

    async def fetch_cric_score(self) -> ProviderListResponse:
        self.calls.append("cricScore")
        if self.delay:
            await asyncio.sleep(self.delay)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    async def fetch_current_matches(self) -> ProviderListResponse:
        self.calls.append("currentMatches")
        return ProviderListResponse()

    async def fetch_fixtures(self) -> ProviderListResponse:
        self.calls.append("matches")
        return ProviderListResponse()

    async def fetch_match_scorecard(self, provider_match_id: str):
        self.calls.append(f"scorecard:{provider_match_id}")
        raise AssertionError("Ordinary refresh must NEVER call match_scorecard!")


def test_overs_to_balls_and_freshness_tiers() -> None:
    assert overs_to_balls("0.5") == 5
    assert overs_to_balls("3.5") == 23
    assert overs_to_balls("8.2") == 50
    assert overs_to_balls("20") == 120
    assert overs_to_balls(None) == 0

    now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    # Missing timestamp -> UNKNOWN & stale for live
    age, state, stale = compute_freshness(
        match_status="live",
        last_provider_fetch_at=None,
        now=now,
    )
    assert age is None and state == "UNKNOWN" and stale is True

    # 2 min old -> FRESH
    age, state, stale = compute_freshness(
        match_status="live",
        last_provider_fetch_at=now - timedelta(minutes=2),
        fresh_seconds=360,
        delayed_seconds=900,
        now=now,
    )
    assert age == 120 and state == "FRESH" and stale is False

    # 10 min old -> DELAYED (not stale yet, UI warns delayed!)
    age, state, stale = compute_freshness(
        match_status="live",
        last_provider_fetch_at=now - timedelta(minutes=10),
        fresh_seconds=360,
        delayed_seconds=900,
        now=now,
    )
    assert age == 600 and state == "DELAYED" and stale is False

    # 19 min old (exact BBL incident!) -> STALE
    age, state, stale = compute_freshness(
        match_status="live",
        last_provider_fetch_at=now - timedelta(minutes=19),
        fresh_seconds=360,
        delayed_seconds=900,
        now=now,
    )
    assert age == 1140 and state == "STALE" and stale is True

    # Completed historical match stays FRESH
    _, c_state, c_stale = compute_freshness(
        match_status="completed",
        last_provider_fetch_at=now - timedelta(days=5),
        now=now,
    )
    assert c_state == "FRESH" and c_stale is False


def test_regressive_out_of_order_bbl_snapshot_is_rejected() -> None:
    newer = _bbl_match(t1s="55/3 (8.2)", status="Adelaide Strikers need 79 runs in 70 balls")
    older = _bbl_match(t1s="0/0 (0.5)", status="Adelaide Strikers need 134 runs")
    empty = _bbl_match(t1s="", t2s="", status="Adelaide Strikers need 134 runs")
    assert newer is not None and older is not None and empty is not None

    assert is_regressive_live_snapshot(newer, older) is True
    assert is_regressive_live_snapshot(newer, empty) is True
    assert is_regressive_live_snapshot(older, newer) is False

    provider = _AsyncFakeProvider()
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    service = CricketDataSyncService(provider=provider, cache=cache)
    service._upsert_matches([newer])
    service._upsert_matches([older])
    kept = service.get_match(newer.id, settings=_cfg())
    assert kept is not None
    assert kept.scores[0].runs == 55
    assert kept.scores[0].overs == "8.2"
    assert kept.scores[0].wickets == 3


def test_adaptive_quota_intervals_backoff_and_no_scorecard_calls() -> None:
    provider = _AsyncFakeProvider()
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    service = CricketDataSyncService(provider=provider, cache=cache)
    cfg = _cfg()

    # No live matches -> idle 1800s
    assert service.compute_next_live_interval_seconds(cfg) == 1800

    bbl = _bbl_match(t1s="22/1 (3.5)")
    assert bbl is not None
    service._upsert_matches([bbl])
    cache.record_quota(50, 100)  # 50 remaining -> 300s (5 min)
    assert service.compute_next_live_interval_seconds(cfg) == 300

    cache.record_quota(80, 100)  # 20 remaining -> 900s (15 min)
    assert service.compute_next_live_interval_seconds(cfg) == 900

    cache.record_quota(88, 100)  # 12 remaining -> 1800s (30 min)
    assert service.compute_next_live_interval_seconds(cfg) == 1800

    cache.record_quota(96, 100)  # 4 remaining <= reserve 5 -> pause
    assert service.compute_next_live_interval_seconds(cfg) is None

    # Timeout triggers backoff & logs sanitized error; subsequent success clears backoff
    cache.record_quota(50, 100)
    provider.response = CricketDataTimeoutError("timed out")
    assert asyncio.run(service.sync_live(settings=cfg)) == 0
    assert service._consecutive_errors == 1
    assert service.compute_next_live_interval_seconds(cfg) == 600
    assert provider.calls == ["cricScore"]

    provider.response = ProviderListResponse(
        matches=[bbl],
        quota=ProviderQuotaInfo(hits_today=51, hits_limit=100),
    )
    assert asyncio.run(service.sync_live(settings=cfg)) == 1
    assert service._consecutive_errors == 0
    assert service.compute_next_live_interval_seconds(cfg) == 300


def test_rate_limit_manual_refresh_cooldown_and_diagnostics_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _AsyncFakeProvider()
    bbl = _bbl_match(t1s="55/3 (8.2)")
    assert bbl is not None
    provider.response = ProviderListResponse(
        matches=[bbl],
        quota=ProviderQuotaInfo(hits_today=60, hits_limit=100),
    )
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    service = CricketDataSyncService(provider=provider, cache=cache)
    cfg = _cfg(cricket_manual_refresh_cooldown_seconds=120)

    import app.main as app_main

    monkeypatch.setattr(global_cricket_api, "cricket_data_sync_service", service)
    monkeypatch.setattr(global_cricket_api, "get_settings", lambda: cfg)
    monkeypatch.setattr(app_main, "get_settings", lambda: _cfg(cricket_data_api_key=None))

    with TestClient(app) as client:
        # First manual refresh succeeds (1 cricScore call, zero scorecard calls)
        r1 = client.post("/api/global/refresh")
        assert r1.status_code == 200
        assert r1.json()["refreshed"] is True
        assert provider.calls == ["cricScore"]

        # Immediate second manual refresh is cooldown-blocked (0 extra calls!)
        r2 = client.post("/api/global/refresh")
        assert r2.status_code == 200
        assert r2.json()["refreshed"] is False
        assert r2.json()["retry_after_seconds"] > 0
        assert provider.calls == ["cricScore"]

        # Diagnostics exposes sanitized observability metrics (zero API keys)
        diag = client.get("/api/global/diagnostics")
        assert diag.status_code == 200
        body = diag.json()
        assert body["connectivity"] == "healthy"
        assert body["live_match_count"] == 1
        assert body["hits_today"] == 60
        assert body["hits_remaining"] == 40
        assert body["manual_refresh_cooldown_remaining_seconds"] > 0
        assert FAKE_KEY not in str(body)

    # Rate-limit error transitions scheduler to paused_quota cleanly
    provider.response = CricketDataRateLimitError("429 hit", retry_after_seconds=600)
    assert asyncio.run(service.sync_live(settings=cfg)) == 0
    diag_after = service.get_diagnostics(cfg)
    assert diag_after["scheduler_state"] == "paused_quota"
    assert len(diag_after["recent_errors"]) == 1
