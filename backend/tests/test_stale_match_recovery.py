"""Regression tests for stale-match root causes, dropped-live reconciliation, Redis recovery, and strict live visibility."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import app
from app.services.ask_match_retrieval import retrieve_and_answer
from app.services.cricket_data.base import (
    CricketDataNotFoundError,
    CricketDataRateLimitError,
    CricketDataTimeoutError,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchScorecard,
    ExternalTeam,
    ProviderListResponse,
    ProviderQuotaInfo,
    ProviderScorecardResponse,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.coordinator import LeaderLease
from app.services.cricket_data.sync_service import (
    CricketDataSyncService,
    is_regressive_live_snapshot,
)


def _match(
    mid: str,
    *,
    provider: str = "sportscore",
    home: str = "Home",
    away: str = "Away",
    status: str = "live",
    status_text: str = "In progress",
    fmt: str = "OTHER",
    tournament: str = "Vijay Hazare Trophy",
    scheduled_at: datetime | None = None,
    fetched_at: datetime | None = None,
    provider_updated_at: datetime | None = None,
    scores: tuple[ExternalInningsScore, ...] = (ExternalInningsScore("Home Inning 1", 120, 3, "25"),),
    result_summary: str | None = None,
) -> ExternalMatch:
    ref = scheduled_at or datetime.now(timezone.utc) - timedelta(hours=3)
    return ExternalMatch(
        id=f"{provider}:{mid}",
        provider=provider,
        provider_match_id=mid,
        name=f"{home} vs {away}",
        match_status=status,
        status_text=status_text,
        match_format=fmt,
        category="domestic",
        is_womens=False,
        tournament_name=tournament,
        country="India",
        venue=None,
        scheduled_at=ref,
        home_team=ExternalTeam(home),
        away_team=ExternalTeam(away),
        scores=scores,
        result_summary=result_summary,
        last_provider_fetch_at=fetched_at,
        last_successful_sync_at=fetched_at,
        provider_updated_at=provider_updated_at,
        status_confidence="verified",
        status_reason="sportscore_status_live" if status == "live" else "sportscore_finished",
        raw_status={},
    )


def _sportscore_svc(provider: MagicMock | None = None) -> CricketDataSyncService:
    prov = provider or MagicMock(
        spec=["provider_name", "attribution", "fetch_current_matches", "fetch_match_scorecard"]
    )
    prov.provider_name = "sportscore"
    prov.attribution = "Powered by SportScore"
    rm = MagicMock(is_connected=True, client=None)
    rm.ensure_connected = AsyncMock(return_value=True)
    cache = CricketDataCacheService(redis_mgr=rm)
    cache.get_json = AsyncMock(return_value=None)
    cache.set_json = AsyncMock(return_value=True)
    svc = CricketDataSyncService(provider=prov, cache=cache)
    svc._coordinator._lease = LeaderLease(owner_token="leader-1", fencing_token=10)
    svc._coordinator.ensure_connected = AsyncMock(return_value=True)
    svc._coordinator.renew_leader = AsyncMock(return_value=True)
    svc._coordinator.update_schedule = AsyncMock(return_value=True)
    svc._coordinator.set_cooldown = AsyncMock(return_value=120)
    return svc


def test_unstarted_zero_placeholder_accepts_empty_live_refresh_but_protects_real_scores() -> None:
    now = datetime.now(timezone.utc)
    # Exact CSA 4-Day Franchise Series pattern: stored 0/0 (0) placeholders frozen by empty /live/ scores.
    placeholder = _match(
        "knights-vs-titans",
        home="Knights",
        away="Titans",
        status_text="In progress",
        scores=(
            ExternalInningsScore("Knights Inning 1", 0, 0, "0"),
            ExternalInningsScore("Titans Inning 1", 0, 0, "0"),
        ),
        fetched_at=now - timedelta(hours=3),
    )
    incoming_empty = _match(
        "knights-vs-titans",
        home="Knights",
        away="Titans",
        status_text="In progress",
        scores=(),
        fetched_at=now,
    )
    assert is_regressive_live_snapshot(placeholder, incoming_empty) is False

    svc = _sportscore_svc()
    svc._matches_by_id[placeholder.id] = placeholder
    svc._upsert_matches([incoming_empty])
    updated = svc._apply_freshness(svc._matches_by_id[placeholder.id], now=now)
    assert updated.freshness_status == "FRESH"
    assert updated.is_stale is False
    assert updated.last_provider_fetch_at == now

    # Real play MUST remain protected against empty incoming payloads.
    active_scored = _match(
        "active-scored",
        home="Australia",
        away="New Zealand",
        scores=(ExternalInningsScore("Australia Inning 1", 228, 10, "75.4"),),
        fetched_at=now - timedelta(minutes=2),
    )
    active_empty = _match(
        "active-scored",
        home="Australia",
        away="New Zealand",
        scores=(),
        fetched_at=now,
    )
    assert is_regressive_live_snapshot(active_scored, active_empty) is True


def test_dropped_live_match_reconciles_to_completed_and_respects_404_and_429() -> None:
    now = datetime.now(timezone.utc)
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore", cricket_sync_enabled=True)
    lease = LeaderLease(owner_token="leader-1", fencing_token=10)
    lost = asyncio.Event()

    dropped = _match(
        "odisha-vs-kerala",
        home="Kerala",
        away="Odisha",
        status="live",
        fetched_at=now - timedelta(hours=3),
    )
    finished = _match(
        "odisha-vs-kerala",
        home="Kerala",
        away="Odisha",
        status="completed",
        status_text="Finished",
        result_summary="Odisha won by 7 wickets",
        fetched_at=now,
        provider_updated_at=now,
    )
    provider = MagicMock(
        spec=["provider_name", "attribution", "fetch_current_matches", "fetch_match_scorecard"]
    )
    provider.fetch_match_scorecard = AsyncMock(
        return_value=ProviderScorecardResponse(
            scorecard=ExternalMatchScorecard(
                match_id=dropped.id,
                provider="sportscore",
                provider_match_id=dropped.provider_match_id,
                fetched_at=now,
            ),
            match=finished,
            quota=ProviderQuotaInfo(None, None),
        )
    )
    svc = _sportscore_svc(provider)
    svc._last_live_sync_at = now - timedelta(seconds=20)
    svc._matches_by_id[dropped.id] = dropped

    # 1. Dropped live match reconciles honestly to completed from provider detail.
    did_reconcile = asyncio.run(
        svc._maybe_reconcile_dropped_live_matches(cfg, active_lease=lease, leader_lost=lost)
    )
    assert did_reconcile is True
    assert svc._matches_by_id[dropped.id].match_status == "completed"
    assert svc._matches_by_id[dropped.id].result_summary == "Odisha won by 7 wickets"

    # 2. 404 preserves live record (never fabricates completion) and negative-caches cleanly.
    missing = _match("missing-slug", fetched_at=now - timedelta(hours=4))
    provider.fetch_match_scorecard = AsyncMock(side_effect=CricketDataNotFoundError("not found"))
    svc2 = _sportscore_svc(provider)
    svc2._last_live_sync_at = now - timedelta(seconds=10)
    svc2._matches_by_id[missing.id] = missing
    did_404 = asyncio.run(
        svc2._maybe_reconcile_dropped_live_matches(cfg, active_lease=lease, leader_lost=lost)
    )
    assert did_404 is False
    assert svc2._matches_by_id[missing.id].match_status == "live"
    assert svc2._consecutive_errors == 0

    # 3. HTTP 429 sets provider cooldown honoring Retry-After.
    rl_match = _match("rl-slug", fetched_at=now - timedelta(hours=4))
    provider.fetch_match_scorecard = AsyncMock(
        side_effect=CricketDataRateLimitError("rate limited", retry_after_seconds=180)
    )
    svc3 = _sportscore_svc(provider)
    svc3._last_live_sync_at = now - timedelta(seconds=10)
    svc3._matches_by_id[rl_match.id] = rl_match
    did_429 = asyncio.run(
        svc3._maybe_reconcile_dropped_live_matches(cfg, active_lease=lease, leader_lost=lost)
    )
    assert did_429 is False
    assert svc3._cache.is_in_cooldown() is True
    svc3._coordinator.set_cooldown.assert_awaited_once()
    assert svc3._matches_by_id[rl_match.id].match_status == "live"

    # 4. Metered provider (CricketData) never runs automatic dropped-live detail polling.
    cd_prov = MagicMock(
        spec=["provider_name", "attribution", "fetch_current_matches", "fetch_match_scorecard"]
    )
    cd_prov.provider_name = "cricketdata"
    cd_prov.attribution = "Data powered by CricketData.org"
    cd_prov.fetch_match_scorecard = AsyncMock()
    cd_svc = CricketDataSyncService(provider=cd_prov)
    cd_svc._last_live_sync_at = now - timedelta(seconds=10)
    cd_svc._matches_by_id["cricketdata:abc"] = _match("abc", provider="cricketdata", fetched_at=now - timedelta(hours=4))
    cd_svc._coordinator._lease = lease
    assert asyncio.run(cd_svc._maybe_reconcile_dropped_live_matches(cfg, active_lease=lease, leader_lost=lost)) is False
    cd_prov.fetch_match_scorecard.assert_not_awaited()


def test_recurring_refresh_out_of_order_rejection_and_timeout_recovery() -> None:
    now = datetime.now(timezone.utc)
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore", cricket_sync_enabled=True)
    m_v1 = _match("aus-nz", home="Australia", away="New Zealand", scores=(ExternalInningsScore("Australia Inning 1", 100, 2, "20"),), fetched_at=now - timedelta(seconds=120))
    m_v2 = _match("aus-nz", home="Australia", away="New Zealand", scores=(ExternalInningsScore("Australia Inning 1", 112, 2, "22"),), fetched_at=now)
    m_old = _match("aus-nz", home="Australia", away="New Zealand", scores=(ExternalInningsScore("Australia Inning 1", 90, 2, "18"),), fetched_at=now + timedelta(seconds=5))

    provider = MagicMock(spec=["provider_name", "attribution", "fetch_current_matches"])
    provider.fetch_current_matches = AsyncMock(
        side_effect=[
            ProviderListResponse(matches=[m_v2], quota=ProviderQuotaInfo(None, None)),
            CricketDataTimeoutError("timeout"),
            ProviderListResponse(matches=[m_old], quota=ProviderQuotaInfo(None, None)),
        ]
    )
    svc = _sportscore_svc(provider)
    svc._matches_by_id[m_v1.id] = m_v1

    assert asyncio.run(svc.sync_live(settings=cfg, require_leader=True)) == 1
    assert svc._matches_by_id[m_v1.id].scores[0].runs == 112

    # Timeout preserves last known good score and marks backing_off cleanly.
    assert asyncio.run(svc.sync_live(settings=cfg, require_leader=True)) == 0
    assert svc._matches_by_id[m_v1.id].scores[0].runs == 112
    assert svc._consecutive_errors == 1

    # Out-of-order regressive payload cannot overwrite 112/2 (22) with 90/2 (18).
    assert asyncio.run(svc.sync_live(settings=cfg, require_leader=True)) == 1
    assert svc._matches_by_id[m_v1.id].scores[0].runs == 112


def test_redis_loss_is_observable_and_recovers_without_permanently_stopping_sync() -> None:
    now = datetime.now(timezone.utc)
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore", cricket_sync_enabled=True)
    provider = MagicMock(spec=["provider_name", "attribution", "fetch_current_matches"])
    provider.fetch_current_matches = AsyncMock(
        return_value=ProviderListResponse(
            matches=[_match("live-ok", fetched_at=now)],
            quota=ProviderQuotaInfo(None, None),
        )
    )
    svc = _sportscore_svc(provider)
    svc._coordinator.ensure_connected = AsyncMock(side_effect=[False, True])
    svc._coordinator.acquire_or_renew_leader = AsyncMock(
        return_value=("acquired", LeaderLease(owner_token="leader-1", fencing_token=11))
    )

    assert asyncio.run(svc.sync_live(settings=cfg, require_leader=True)) == 0
    assert svc._coordination_unavailable is True

    svc._coordinator._lease = LeaderLease(owner_token="leader-1", fencing_token=11)
    assert asyncio.run(svc.sync_live(settings=cfg, require_leader=True)) == 1
    assert svc._coordination_unavailable is False
    assert svc._status == "healthy"


def test_public_endpoints_and_ask_ai_live_filtering_stay_consistent() -> None:
    import app.api.global_cricket as global_mod
    import app.api.platform as platform_mod

    now = datetime.now(timezone.utc)
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore", cricket_sync_enabled=True)
    fresh = _match("fresh-live", home="India", away="England", status="live", fetched_at=now - timedelta(seconds=20), scheduled_at=now - timedelta(hours=2))
    stale = _match("stale-live", home="Kerala", away="Odisha", status="live", fetched_at=now - timedelta(hours=3), scheduled_at=now - timedelta(hours=4))
    unknown = _match("unknown-live", home="Team U1", away="Team U2", status="live", fetched_at=None, scheduled_at=now - timedelta(hours=2))
    inactive_stale = _match("cd-old", provider="cricketdata", home="Auckland", away="Otago", status="live", fetched_at=now - timedelta(hours=4), scheduled_at=now - timedelta(hours=5))
    completed = _match("done-1", home="Australia", away="India", status="completed", result_summary="Australia won", fetched_at=now - timedelta(hours=2), scheduled_at=now - timedelta(hours=2))

    svc = _sportscore_svc()
    svc._matches_by_id = {m.id: m for m in (fresh, stale, unknown, inactive_stale, completed)}

    # Ask AI "Show today's live matches." returns ONLY fresh active-provider live match.
    ask_today_live = retrieve_and_answer(
        question="Show today's live matches.",
        sync_service=svc,
        settings=cfg,
        now=now,
    )
    assert [m["id"] for m in ask_today_live.candidate_matches] == [fresh.id]

    ask_live_now = retrieve_and_answer(
        question="What matches are live right now?",
        sync_service=svc,
        settings=cfg,
        now=now,
    )
    assert [m["id"] for m in ask_live_now.candidate_matches] == [fresh.id]

    with (
        patch.object(global_mod, "cricket_data_sync_service", svc),
        patch.object(global_mod, "get_settings", return_value=cfg),
        patch.object(platform_mod, "cricket_data_sync_service", svc),
        patch.object(platform_mod, "get_settings", return_value=cfg),
    ):
        client = TestClient(app)
        all_resp = client.get("/api/global/matches")
        assert all_resp.status_code == 200
        all_ids = {m["id"] for m in all_resp.json()["matches"]}
        assert all_ids == {fresh.id, completed.id}

        live_resp = client.get("/api/global/matches?status=live")
        assert live_resp.status_code == 200
        assert [m["id"] for m in live_resp.json()["matches"]] == [fresh.id]

        search_stale = client.get("/api/platform/search?q=Kerala")
        assert search_stale.status_code == 200
        assert search_stale.json()["matches_total"] == 0

        # Direct historical match-detail access remains preserved for stale & inactive rows.
        assert client.get(f"/api/global/matches/{stale.id}").status_code == 200
        assert client.get(f"/api/global/matches/{inactive_stale.id}").status_code == 200
