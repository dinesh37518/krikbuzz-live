"""Regression tests for live freshness, innings-break unfreezing, and diagnostics accuracy."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

from app.core.config import Settings
from app.services.cricket_data.base import (
    CricketDataTimeoutError,
    ExternalInningsScore,
    ExternalMatch,
    ExternalTeam,
    ProviderListResponse,
    ProviderQuotaInfo,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.coordinator import LeaderLease
from app.services.cricket_data.status_validator import compute_freshness
from app.services.cricket_data.sync_service import (
    CricketDataSyncService,
    _match_phase,
    is_regressive_live_snapshot,
)


def _match(
    mid: str,
    *,
    provider: str = "sportscore",
    status: str = "live",
    status_text: str = "1st innings (home)",
    scores: tuple[ExternalInningsScore, ...] = (ExternalInningsScore("Team A Inning 1", 100, 2, "20"),),
    fetched_at: datetime | None = None,
    provider_updated_at: datetime | None = None,
) -> ExternalMatch:
    return ExternalMatch(
        id=f"{provider}:{mid}",
        provider=provider,
        provider_match_id=mid,
        name=f"Home {mid} vs Away {mid}",
        match_status=status,
        status_text=status_text,
        match_format="OTHER",
        category="domestic",
        is_womens=False,
        tournament_name="Vijay Hazare Trophy",
        country="India",
        venue=None,
        scheduled_at=datetime(2026, 12, 27, 3, 30, tzinfo=timezone.utc),
        home_team=ExternalTeam("Home"),
        away_team=ExternalTeam("Away"),
        scores=scores,
        last_provider_fetch_at=fetched_at,
        last_successful_sync_at=fetched_at,
        provider_updated_at=provider_updated_at,
        status_confidence="verified",
        status_reason="sportscore_status_live",
        raw_status={},
    )


def test_haryana_unstarted_second_innings_placeholder_accepts_innings_break() -> None:
    now = datetime(2026, 12, 27, 7, 30, tzinfo=timezone.utc)
    # Exact pattern observed on sportscore:haryana-vs-saurashtra:
    # /match/ briefly tagged "1st innings (away)" with Haryana 0/0 (0), freezing subsequent
    # /live/ "Innings break" updates (provider_updated_at=None) for 17+ minutes.
    existing = _match(
        "haryana-vs-saurashtra",
        status_text="1st innings (away)",
        scores=(
            ExternalInningsScore("Saurashtra Inning 1", 289, 8, "50"),
            ExternalInningsScore("Haryana Inning 1", 0, 0, "0"),
        ),
        fetched_at=now - timedelta(minutes=18),
        provider_updated_at=now - timedelta(minutes=24),
    )
    incoming_break = _match(
        "haryana-vs-saurashtra",
        status_text="Innings break",
        scores=(
            ExternalInningsScore("Saurashtra Inning 1", 289, 8, "50"),
            ExternalInningsScore("Haryana Inning 1", 0, 0, "0"),
        ),
        fetched_at=now,
        provider_updated_at=None,
    )
    incoming_break_single = _match(
        "haryana-vs-saurashtra",
        status_text="Innings break",
        scores=(ExternalInningsScore("Saurashtra Inning 1", 289, 8, "50"),),
        fetched_at=now,
        provider_updated_at=None,
    )

    assert _match_phase(existing) == "first_innings"
    assert is_regressive_live_snapshot(existing, incoming_break) is False
    assert is_regressive_live_snapshot(existing, incoming_break_single) is False

    # End-to-end cache upsert unfreezes last_provider_fetch_at and clears STALE status.
    svc = CricketDataSyncService(provider=MagicMock(provider_name="sportscore", attribution="Powered by SportScore"))
    svc._matches_by_id[existing.id] = existing
    assert svc._apply_freshness(existing, now=now).is_stale is True
    svc._upsert_matches([incoming_break])
    updated = svc._apply_freshness(svc._matches_by_id[existing.id], now=now)
    assert updated.is_stale is False
    assert updated.freshness_status == "FRESH"
    assert updated.status_text == "Innings break"
    assert updated.last_provider_fetch_at == now

    # Monotonic guard MUST STILL reject reverting REAL 2nd-innings play back to innings break.
    active_second = _match(
        "haryana-vs-saurashtra",
        status_text="1st innings (away)",
        scores=(
            ExternalInningsScore("Saurashtra Inning 1", 289, 8, "50"),
            ExternalInningsScore("Haryana Inning 1", 14, 1, "2.3"),
        ),
        fetched_at=now + timedelta(minutes=5),
    )
    assert _match_phase(active_second) == "second_innings"
    assert is_regressive_live_snapshot(active_second, incoming_break) is True
    assert is_regressive_live_snapshot(active_second, incoming_break_single) is True


def test_freshness_policy_uses_fetch_time_not_provider_timestamp() -> None:
    now = datetime(2026, 12, 27, 7, 30, tzinfo=timezone.utc)
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore")
    svc = CricketDataSyncService(provider=MagicMock(provider_name="sportscore", attribution="Powered by SportScore"))

    # 1. Missing provider_updated_at with recent successful fetch -> FRESH.
    fresh_no_prov = svc._apply_freshness(
        _match("m1", fetched_at=now - timedelta(seconds=45), provider_updated_at=None),
        settings=cfg,
        now=now,
    )
    assert fresh_no_prov.freshness_status == "FRESH" and fresh_no_prov.is_stale is False

    # 2. Old provider_updated_at (2 hours ago) with recent successful fetch -> FRESH (never falsely stale).
    fresh_old_prov = svc._apply_freshness(
        _match(
            "m2",
            fetched_at=now - timedelta(seconds=30),
            provider_updated_at=now - timedelta(hours=2),
        ),
        settings=cfg,
        now=now,
    )
    assert fresh_old_prov.freshness_status == "FRESH" and fresh_old_prov.is_stale is False

    # 3. Missing last_provider_fetch_at -> UNKNOWN (never fabricated FRESH or falsely STALE).
    age, status, stale = compute_freshness(match_status="live", last_provider_fetch_at=None, now=now)
    assert age is None and status == "UNKNOWN" and stale is False

    # 4. Genuinely old last_provider_fetch_at (>900s) -> STALE.
    stale_m = svc._apply_freshness(
        _match("m3", fetched_at=now - timedelta(seconds=1050)),
        settings=cfg,
        now=now,
    )
    assert stale_m.freshness_status == "STALE" and stale_m.is_stale is True


def test_failed_refresh_preserves_data_and_multiple_live_matches_sync_fairly() -> None:
    now = datetime.now(timezone.utc)
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore", cricket_sync_enabled=True)
    m1 = _match("live-1", fetched_at=now - timedelta(seconds=60))
    m2 = _match("live-2", fetched_at=now - timedelta(seconds=60))
    m1_next = _match(
        "live-1",
        scores=(ExternalInningsScore("Team A Inning 1", 108, 2, "21.1"),),
        fetched_at=now,
    )
    m2_next = _match(
        "live-2",
        scores=(ExternalInningsScore("Team A Inning 1", 112, 3, "22.0"),),
        fetched_at=now,
    )
    provider = MagicMock(spec=["provider_name", "attribution", "fetch_current_matches"])
    provider.provider_name = "sportscore"
    provider.attribution = "Powered by SportScore"
    provider.fetch_current_matches = AsyncMock(
        side_effect=[
            CricketDataTimeoutError("timeout"),
            ProviderListResponse(matches=[m1_next, m2_next], quota=ProviderQuotaInfo(None, None)),
        ]
    )
    rm = MagicMock(is_connected=True, client=None)
    rm.ensure_connected = AsyncMock(return_value=True)
    cache = CricketDataCacheService(redis_mgr=rm)
    cache.get_json = AsyncMock(return_value=None)  # simulates expired Redis cache
    svc = CricketDataSyncService(provider=provider, cache=cache)
    svc._coordinator._lease = LeaderLease(owner_token="lead", fencing_token=1)
    svc._coordinator.ensure_connected = AsyncMock(return_value=True)
    svc._coordinator.renew_leader = AsyncMock(return_value=True)
    svc._coordinator.update_schedule = AsyncMock(return_value=True)
    svc._matches_by_id = {m1.id: m1, m2.id: m2}

    # First refresh fails -> existing scores preserved intact, no crash.
    synced_fail = asyncio.run(svc.sync_live(settings=cfg, require_leader=True))
    assert synced_fail == 0
    assert svc._matches_by_id[m1.id].scores[0].runs == 100
    assert svc._matches_by_id[m2.id].scores[0].runs == 100

    # Recovery refresh after cache expiry advances both live matches fairly.
    svc._cache._cooldown_until_monotonic = 0.0
    synced_ok = asyncio.run(svc.sync_live(settings=cfg, require_leader=True))
    assert synced_ok == 2
    assert svc._matches_by_id[m1.id].scores[0].runs == 108
    assert svc._matches_by_id[m2.id].scores[0].runs == 112


def test_diagnostics_separates_active_and_inactive_provider_stale_counts() -> None:
    now = datetime.now(timezone.utc)
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore", cricket_sync_enabled=True)
    ss_fresh = _match("ss-fresh", provider="sportscore", fetched_at=now - timedelta(seconds=30))
    ss_stale = _match("ss-stale", provider="sportscore", fetched_at=now - timedelta(seconds=1200))
    cd_stale = _match("cd-old", provider="cricketdata", fetched_at=now - timedelta(seconds=3600))

    svc = CricketDataSyncService(provider=MagicMock(provider_name="sportscore", attribution="Powered by SportScore"))
    svc._matches_by_id = {
        cd_stale.id: cd_stale,
        ss_fresh.id: ss_fresh,
        ss_stale.id: ss_stale,
    }
    diag = svc.get_diagnostics(cfg)
    assert diag["stale_match_count"] == 1
    assert diag["active_provider_fresh_count"] == 1
    assert diag["active_provider_stale_count"] == 1
    assert diag["active_provider_unknown_count"] == 0
    assert diag["inactive_provider_stale_count"] == 1
    assert diag["inactive_provider_excluded_count"] == 1
    assert all(a["match_id"].startswith("sportscore:") for a in diag["active_matches"])
