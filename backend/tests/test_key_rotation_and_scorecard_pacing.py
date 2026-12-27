"""Tests for key-rotation-aware quota isolation, global scorecard pacing,
Scorecard-not-found negative caching, and API-key redaction hardening.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import httpx
from pydantic import SecretStr

from app.core.config import Settings
from app.services.cricket_data.base import (
    CricketDataNotFoundError,
    CricketDataTimeoutError,
    ExternalBattingEntry,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ExternalTeam,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.coordinator import (
    DistributedReservation,
    LeaderLease,
    SharedQuotaSnapshot,
    SharedScheduleSnapshot,
    compute_api_key_scope,
    quota_key_for_day,
    reservations_key_for_day,
)
from app.services.cricket_data.normalizer import strip_sensitive_envelope
from app.services.cricket_data.provider_client import CricketDataOrgClient
from app.services.cricket_data.sync_service import (
    _AUTO_SCORECARD_GLOBAL_CACHE_KEY,
    _AUTO_SCORECARD_GLOBAL_SPACING_SECONDS,
    _AUTO_SCORECARD_NOT_FOUND_LIVE_TTL_SECONDS,
    CricketDataSyncService,
)


def _cfg(key: str = "new-secret-key-example-value-123456") -> Settings:
    return Settings(
        _env_file=None,
        cricket_data_api_key=key,
        cricket_sync_enabled=True,
        cricket_min_reserve_hits=0,
        cricket_scorecard_hit_cost=10,
        cricket_scorecard_min_remaining_hits=10,
    )


def _live_match(pid: str, *, category: str = "international") -> ExternalMatch:
    now = datetime.now(timezone.utc)
    return ExternalMatch(
        id=f"cricketdata:{pid}",
        provider="cricketdata",
        provider_match_id=pid,
        name=f"Team A {pid} vs Team B {pid}",
        match_status="live",
        status_text="In progress",
        match_format="TEST" if category == "international" else "LIST_A",
        category=category,
        is_womens=False,
        tournament_name="Series",
        country=None,
        venue=None,
        scheduled_at=now - timedelta(hours=1),
        home_team=ExternalTeam("Team A"),
        away_team=ExternalTeam("Team B"),
        scores=(ExternalInningsScore("Team A Inning 1", 100, 2, "20"),),
        last_provider_fetch_at=now,
        last_successful_sync_at=now,
        status_confidence="verified",
        status_reason="cricscore_ms_live",
        raw_status={"provider_ms": "live"},
    )


def _new_service() -> CricketDataSyncService:
    provider = MagicMock()
    provider.provider_name = "cricketdata"
    provider.attribution = "Data powered by CricketData.org"
    provider.fetch_match_scorecard = AsyncMock()
    rm = MagicMock(is_connected=True, client=None)
    rm.ensure_connected = AsyncMock(return_value=True)
    cache = CricketDataCacheService(redis_mgr=rm)
    return CricketDataSyncService(provider=provider, cache=cache)


def test_compute_api_key_scope_is_deterministic_isolated_and_non_exposing() -> None:
    old_raw = "old-key-placeholder-0000000000000001"
    new_raw = "new-key-placeholder-0000000000000002"
    old_scope = compute_api_key_scope(SecretStr(old_raw))
    new_scope = compute_api_key_scope(SecretStr(new_raw))
    assert old_scope is not None and len(old_scope) == 16
    assert new_scope is not None and len(new_scope) == 16
    assert old_scope != new_scope
    assert old_scope == compute_api_key_scope(old_raw)
    assert compute_api_key_scope(None) is None
    assert compute_api_key_scope("   ") is None
    assert old_raw not in old_scope and new_raw not in new_scope

    assert quota_key_for_day("2026-12-27", old_scope) != quota_key_for_day("2026-12-27", new_scope)
    assert quota_key_for_day("2026-12-27", None) == "krikbuzz:cricket-coord:quota:2026-12-27"
    assert reservations_key_for_day("2026-12-27", new_scope).endswith(f":{new_scope}")


def test_key_rotation_skips_legacy_db_seed_and_does_not_assume_zero() -> None:
    svc = _new_service()
    cfg = _cfg("rotated-key-000000000000000000000999")
    # Simulate hydrated legacy DB row from the old key (100/100 on today's UTC day).
    svc._quota_utc_day = "2026-12-27"
    svc._cache.record_quota(100, 100)

    svc._coordinator.read_quota = AsyncMock(return_value=None)
    svc._coordinator.read_schedule = AsyncMock(
        return_value=SharedScheduleSnapshot(fence=52, quota_key_scope=None)
    )
    svc._coordinator.server_utc_day = AsyncMock(return_value="2026-12-27")
    svc._coordinator.seed_quota_if_absent = AsyncMock(return_value=True)

    active_scope = asyncio.run(svc._reconcile_quota_scope_on_init(cfg))
    assert active_scope == compute_api_key_scope(cfg.cricket_data_api_key)
    assert svc._coordinator.quota_key_scope == active_scope
    assert svc._local_db_quota_trusted is False
    # Must NOT seed Redis from legacy 100/100 and must NOT fabricate 0/100.
    svc._coordinator.seed_quota_if_absent.assert_not_awaited()
    assert svc._cache.hits_today is None
    assert svc._cache.hits_limit is None


def test_same_key_restart_still_seeds_from_local_db_when_redis_empty() -> None:
    svc = _new_service()
    cfg = _cfg("same-key-000000000000000000000000777")
    same_scope = compute_api_key_scope(cfg.cricket_data_api_key)
    svc._quota_utc_day = "2026-12-27"
    svc._cache.record_quota(14, 100)

    svc._coordinator.read_quota = AsyncMock(return_value=None)
    svc._coordinator.read_schedule = AsyncMock(
        return_value=SharedScheduleSnapshot(fence=10, quota_key_scope=same_scope)
    )
    svc._coordinator.server_utc_day = AsyncMock(return_value="2026-12-27")
    svc._coordinator.seed_quota_if_absent = AsyncMock(return_value=True)

    asyncio.run(svc._reconcile_quota_scope_on_init(cfg))
    assert svc._local_db_quota_trusted is True
    svc._coordinator.seed_quota_if_absent.assert_awaited_once_with(
        14,
        100,
        utc_day="2026-12-27",
        uncertain_hits=0,
    )


def test_auto_scorecard_global_spacing_single_flight_and_live_reserve() -> None:
    svc = _new_service()
    cfg = _cfg()
    lease = LeaderLease(owner_token="lead", fencing_token=1)
    svc._coordinator._lease = lease
    m1 = _live_match("match-1", category="international")
    m2 = _live_match("match-2", category="franchise")
    svc._matches_by_id = {m1.id: m1, m2.id: m2}
    svc._cache.get_json = AsyncMock(return_value=None)
    svc._cache.set_json = AsyncMock()
    svc.get_scorecard = AsyncMock(
        return_value=ExternalMatchScorecard(
            match_id=m1.id,
            provider="cricketdata",
            provider_match_id="match-1",
            innings=(
                ExternalScorecardInnings(
                    inning="Team A Inning 1",
                    batting=(ExternalBattingEntry(player_name="Batter", runs=50, balls=40),),
                ),
            ),
            fetched_at=datetime.now(timezone.utc),
        )
    )

    # 1. Remaining 34 < 35 (25 live reserve + 10 scorecard) -> blocked to protect live scores.
    svc._cache.record_quota(66, 100)
    asyncio.run(svc._maybe_auto_fetch_scorecards(cfg, active_lease=lease, leader_lost=asyncio.Event()))
    svc.get_scorecard.assert_not_awaited()

    # 2. Single-flight: in-flight scorecard blocks starting a second one.
    svc._cache.record_quota(10, 100)
    svc._scorecards_in_flight.add(m1.id)
    asyncio.run(svc._maybe_auto_fetch_scorecards(cfg, active_lease=lease, leader_lost=asyncio.Event()))
    svc.get_scorecard.assert_not_awaited()
    svc._scorecards_in_flight.clear()

    # 3. Healthy headroom (90 remaining >= 35) allows exactly one call and sets 900s global spacing.
    asyncio.run(svc._maybe_auto_fetch_scorecards(cfg, active_lease=lease, leader_lost=asyncio.Event()))
    assert svc.get_scorecard.await_count == 1
    assert any(
        c.args[0] == _AUTO_SCORECARD_GLOBAL_CACHE_KEY
        and c.kwargs.get("ttl_seconds") == int(_AUTO_SCORECARD_GLOBAL_SPACING_SECONDS)
        for c in svc._cache.set_json.call_args_list
    )

    # 4. Immediate second wakeup must NOT fetch match-2 due to global spacing.
    asyncio.run(svc._maybe_auto_fetch_scorecards(cfg, active_lease=lease, leader_lost=asyncio.Event()))
    assert svc.get_scorecard.await_count == 1


def test_scorecard_not_found_negative_caches_without_degrading_live_health() -> None:
    svc = _new_service()
    cfg = _cfg()
    now_utc = datetime.now(timezone.utc)
    m = _live_match("missing-sc", category="domestic")
    existing_sc = ExternalMatchScorecard(
        match_id=m.id,
        provider="cricketdata",
        provider_match_id="missing-sc",
        innings=(
            ExternalScorecardInnings(
                inning="Team A Inning 1",
                batting=(ExternalBattingEntry(player_name="Cached Batter", runs=12, balls=10),),
            ),
        ),
        fetched_at=now_utc - timedelta(hours=1),
    )
    svc._matches_by_id[m.id] = m
    svc._scorecards_by_id[m.id] = existing_sc
    svc._scorecard_progress_by_id[m.id] = (1, 10, 12)
    svc._cache.record_quota(10, 100)
    svc._cache.get_json = AsyncMock(return_value=None)
    svc._cache.set_json = AsyncMock()
    svc._provider.fetch_match_scorecard = AsyncMock(
        side_effect=CricketDataNotFoundError(
            "Cricket data provider scorecard not found.",
            attempts_made=1,
            uncertain_attempts=1,
        )
    )
    svc._coordinator.acquire_scorecard_lock = AsyncMock(
        return_value=MagicMock(lock_token="tok", fencing_token=1)
    )
    svc._coordinator.renew_scorecard_lock = AsyncMock(return_value=True)
    svc._coordinator.release_scorecard_lock = AsyncMock()
    svc._coordinator.reserve_quota = AsyncMock(
        return_value=(
            "ok",
            DistributedReservation(
                reservation_id="r1",
                utc_day=now_utc.strftime("%Y-%m-%d"),
                kind="scorecard",
                hits=10,
                op_generation=1,
                owner_token="own",
                key_scope=compute_api_key_scope(cfg.cricket_data_api_key),
            ),
            SharedQuotaSnapshot(
                hits_today=10,
                hits_limit=100,
                telemetry_valid=True,
                utc_day=now_utc.strftime("%Y-%m-%d"),
            ),
        )
    )
    svc._coordinator.release_reservation = AsyncMock(return_value=None)
    svc._coordinator.set_cooldown = AsyncMock()

    res = asyncio.run(svc.get_scorecard(m.id, settings=cfg, allow_provider_fetch=True))
    assert res is existing_sc
    assert svc._consecutive_errors == 0
    svc._coordinator.set_cooldown.assert_not_awaited()
    assert any(
        c.args[0] == "scorecard-empty:missing-sc"
        and c.kwargs.get("ttl_seconds") == _AUTO_SCORECARD_NOT_FOUND_LIVE_TTL_SECONDS
        for c in svc._cache.set_json.call_args_list
    )


def test_provider_client_redacts_secrets_and_classifies_scorecard_not_found() -> None:
    secret = "super-secret-apikey-999999999999"
    cfg = _cfg(secret)

    # 1. Timeout must NOT chain httpx exception holding ?apikey=... in __cause__.
    def _timeout_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    client_timeout = CricketDataOrgClient(
        transport=httpx.MockTransport(_timeout_handler),
        max_retries=0,
    )
    try:
        asyncio.run(client_timeout.fetch_cric_score(settings=cfg, single_attempt=True))
        raise AssertionError("Expected CricketDataTimeoutError")
    except CricketDataTimeoutError as exc:
        assert exc.__cause__ is None
        assert secret not in str(exc)

    # 2. HTTP 200 status=failure with "Scorecard not found." raises CricketDataNotFoundError.
    def _not_found_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"apikey": secret, "status": "failure", "reason": "Scorecard not found."},
        )

    client_nf = CricketDataOrgClient(
        transport=httpx.MockTransport(_not_found_handler),
        max_retries=0,
    )
    try:
        asyncio.run(client_nf.fetch_match_scorecard("bad-id", settings=cfg, single_attempt=True))
        raise AssertionError("Expected CricketDataNotFoundError")
    except CricketDataNotFoundError as exc:
        assert exc.uncertain_attempts == 1
        assert secret not in str(exc)

    # 3. strip_sensitive_envelope removes case-insensitive apikey/api_key variants.
    cleaned = strip_sensitive_envelope(
        {"apikey": secret, "apiKey": secret, "api_key": secret, "status": "success"}
    )
    assert cleaned == {"status": "success"}


def test_select_auto_scorecard_prefers_active_play_over_stumps_pause() -> None:
    svc = _new_service()
    now_utc = datetime.now(timezone.utc)
    stumps_intl = ExternalMatch(
        id="cricketdata:stumps-1",
        provider="cricketdata",
        provider_match_id="stumps-1",
        name="England vs South Africa",
        match_status="live",
        status_text="Day 1: Stumps - England trail by 239 runs",
        match_format="TEST",
        category="international",
        is_womens=False,
        tournament_name="Series",
        country=None,
        venue=None,
        scheduled_at=now_utc - timedelta(hours=8),
        home_team=ExternalTeam("England"),
        away_team=ExternalTeam("South Africa"),
        scores=(ExternalInningsScore("South Africa Inning 1", 247, 10, "75.4"),),
        last_provider_fetch_at=now_utc,
        last_successful_sync_at=now_utc,
        status_confidence="verified",
        status_reason="cricscore_ms_live",
        raw_status={"provider_ms": "live"},
    )
    active_intl = ExternalMatch(
        id="cricketdata:active-1",
        provider="cricketdata",
        provider_match_id="active-1",
        name="Australia vs New Zealand",
        match_status="live",
        status_text="Day 2: 2nd Session - New Zealand trail by 180 runs",
        match_format="TEST",
        category="international",
        is_womens=False,
        tournament_name="Series",
        country=None,
        venue=None,
        scheduled_at=now_utc - timedelta(hours=4),
        home_team=ExternalTeam("Australia"),
        away_team=ExternalTeam("New Zealand"),
        scores=(ExternalInningsScore("New Zealand Inning 1", 48, 1, "14.2"),),
        last_provider_fetch_at=now_utc,
        last_successful_sync_at=now_utc,
        status_confidence="verified",
        status_reason="cricscore_ms_live",
        raw_status={"provider_ms": "live"},
    )
    svc._matches_by_id = {stumps_intl.id: stumps_intl, active_intl.id: active_intl}
    # Both scorecards are severely outdated (>1h), with stumps even older than active.
    svc._scorecards_by_id[stumps_intl.id] = ExternalMatchScorecard(
        match_id=stumps_intl.id,
        provider="cricketdata",
        provider_match_id="stumps-1",
        innings=(ExternalScorecardInnings(inning="South Africa Inning 1"),),
        fetched_at=now_utc - timedelta(hours=16),
    )
    svc._scorecard_progress_by_id[stumps_intl.id] = (1, 200, 100)
    svc._scorecards_by_id[active_intl.id] = ExternalMatchScorecard(
        match_id=active_intl.id,
        provider="cricketdata",
        provider_match_id="active-1",
        innings=(ExternalScorecardInnings(inning="New Zealand Inning 1"),),
        fetched_at=now_utc - timedelta(hours=2),
    )
    svc._scorecard_progress_by_id[active_intl.id] = (1, 30, 15)

    chosen = svc._select_auto_scorecard_candidate(100.0, now_utc=now_utc)
    assert chosen is not None
    assert chosen.id == active_intl.id


def test_sync_state_sql_allows_lower_hits_today_on_higher_leader_fence() -> None:
    from app.services.cricket_data.persistence import (
        _UPSERT_SYNC_STATE_SQL_WITH_QUOTA_DAY_AND_FENCE,
    )

    sql_text = str(_UPSERT_SYNC_STATE_SQL_WITH_QUOTA_DAY_AND_FENCE)
    assert "EXCLUDED.leader_fence > public.cricket_sync_state.leader_fence" in sql_text
    assert "WHERE EXCLUDED.leader_fence >= public.cricket_sync_state.leader_fence" in sql_text


def test_scorecard_progress_key_bounds_lagging_player_lines_and_no_store_header(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import app.api.global_cricket as global_cricket_api
    import app.main as app_main
    from app.main import app
    from app.services.cricket_data.base import ExternalBowlingEntry
    from app.services.cricket_data.sync_service import _scorecard_progress_key

    now_utc = datetime.now(timezone.utc)
    match = ExternalMatch(
        id="cricketdata:aus-nz-lag",
        provider="cricketdata",
        provider_match_id="aus-nz-lag",
        name="Australia vs New Zealand",
        match_status="live",
        status_text="Day 2: 3rd Session",
        match_format="TEST",
        category="international",
        is_womens=False,
        tournament_name="Series",
        country=None,
        venue=None,
        scheduled_at=now_utc - timedelta(hours=6),
        home_team=ExternalTeam("Australia"),
        away_team=ExternalTeam("New Zealand"),
        scores=(
            ExternalInningsScore("Australia Inning 1", 228, 10, "75.4"),
            ExternalInningsScore("New Zealand Inning 1", 61, 1, "28"),
        ),
        last_provider_fetch_at=now_utc,
        last_successful_sync_at=now_utc,
        status_confidence="verified",
        status_reason="cricscore_ms_live",
        raw_status={"provider_ms": "live"},
    )
    lagging_sc = ExternalMatchScorecard(
        match_id=match.id,
        provider="cricketdata",
        provider_match_id=match.provider_match_id,
        innings=(
            ExternalScorecardInnings(
                inning="Australia Inning 1",
                bowling=(ExternalBowlingEntry(player_name="Bowler A", overs="75.4", wickets=10, runs=228),),
            ),
            ExternalScorecardInnings(
                inning="New Zealand Inning 1",
                bowling=(ExternalBowlingEntry(player_name="Bowler B", overs="10.1", wickets=0, runs=26),),
            ),
        ),
        fetched_at=now_utc,
    )
    # 75.4 (454) + 10.1 (61) = 515 balls < 75.4 (454) + 28 (168) = 622 balls.
    assert _scorecard_progress_key(lagging_sc, match) == (2, 515, 289)

    svc = _new_service()
    cfg = _cfg()
    svc._matches_by_id[match.id] = match
    svc._scorecards_by_id[match.id] = lagging_sc
    svc._scorecard_progress_by_id[match.id] = _scorecard_progress_key(lagging_sc, match)
    assert svc.is_scorecard_behind_live(match.id) is True

    monkeypatch.setattr(global_cricket_api, "cricket_data_sync_service", svc)
    monkeypatch.setattr(global_cricket_api, "get_settings", lambda: cfg)
    monkeypatch.setattr(app_main, "get_settings", lambda: Settings(_env_file=None, cricket_data_api_key=None))
    with TestClient(app) as client:
        resp = client.get(f"/api/matches/{match.id}/scorecard")
        assert resp.status_code == 200
        assert resp.headers.get("cache-control") == "no-store"
        assert resp.json()["scorecard_behind_live"] is True


def _aus_nz_legacy_fixture(now_utc: datetime) -> tuple[ExternalMatch, ExternalMatchScorecard]:
    from app.services.cricket_data.base import ExternalBattingEntry, ExternalBowlingEntry

    match = ExternalMatch(
        id="cricketdata:5a984dfc-39ac-4833-9d0b-5b080533c12e",
        provider="cricketdata",
        provider_match_id="5a984dfc-39ac-4833-9d0b-5b080533c12e",
        name="Australia vs New Zealand, New Zealand tour of Australia, 2026-27",
        match_status="live",
        status_text="Day 2: 3rd Session - New Zealand trail by 167 runs",
        match_format="TEST",
        category="international",
        is_womens=False,
        tournament_name="New Zealand tour of Australia, 2026-27",
        country=None,
        venue=None,
        scheduled_at=now_utc - timedelta(hours=18),
        home_team=ExternalTeam("Australia"),
        away_team=ExternalTeam("New Zealand"),
        scores=(
            ExternalInningsScore("Australia Inning 1", 228, 10, "75.4"),
            ExternalInningsScore("New Zealand Inning 1", 61, 1, "28"),
        ),
        last_provider_fetch_at=now_utc,
        last_successful_sync_at=now_utc,
        status_confidence="verified",
        status_reason="cricscore_ms_live",
        raw_status={"provider_ms": "live"},
    )
    scorecard = ExternalMatchScorecard(
        match_id=match.id,
        provider="cricketdata",
        provider_match_id=match.provider_match_id,
        innings=(
            ExternalScorecardInnings(
                inning="Australia Inning 1",
                bowling=(
                    ExternalBowlingEntry(player_name="Bowler 1", overs="17", wickets=2, runs=50),
                    ExternalBowlingEntry(player_name="Bowler 2", overs="19", wickets=3, runs=60),
                    ExternalBowlingEntry(player_name="Bowler 3", overs="13", wickets=2, runs=40),
                    ExternalBowlingEntry(player_name="Bowler 4", overs="15", wickets=1, runs=38),
                    ExternalBowlingEntry(player_name="Bowler 5", overs="9.4", wickets=2, runs=30),
                    ExternalBowlingEntry(player_name="Bowler 6", overs="2", wickets=0, runs=10),
                ),
            ),
            ExternalScorecardInnings(
                inning="New Zealand Inning 1",
                batting=(
                    ExternalBattingEntry(player_name="Tom Latham", runs=12, balls=27),
                    ExternalBattingEntry(player_name="Devon Conway", runs=14, balls=34),
                ),
                bowling=(
                    ExternalBowlingEntry(player_name="Josh Hazlewood", overs="4", wickets=0, runs=13),
                    ExternalBowlingEntry(player_name="Scott Boland", overs="5", wickets=0, runs=11),
                    ExternalBowlingEntry(player_name="Pat Cummins", overs="1.1", wickets=0, runs=2),
                ),
            ),
        ),
        fetched_at=now_utc - timedelta(minutes=10),
    )
    return match, scorecard


def test_hydrate_reconciles_legacy_aus_nz_progress_consistently_across_restarts() -> None:
    now_utc = datetime.now(timezone.utc)
    match, legacy_sc = _aus_nz_legacy_fixture(now_utc)
    legacy_progress = (2, 622, 289)  # Pre-fix progress_json written before _scorecard_progress_key()

    svc = _new_service()
    cfg = _cfg()
    for _ in range(2):  # Repeated restarts must produce identical bounded progress
        svc.hydrate_from_records(
            [match],
            scorecards={match.id: legacy_sc},
            scorecard_progress={match.id: legacy_progress},
        )
        # AUS (75.4 = 454) + NZ (10.1 = 61) = 515 balls < legacy 622 balls.
        assert svc._scorecard_progress_by_id[match.id] == (2, 515, 289)
        assert svc._scorecards_by_id[match.id] == legacy_sc
        assert svc.is_scorecard_behind_live(match.id) is True

        diag = svc.get_diagnostics(cfg)
        entry = next(item for item in diag["active_matches"] if item["match_id"] == match.id)
        assert entry["scorecard_behind_live"] is True
        assert entry["scorecard_cached"] is True

        candidate = svc._select_auto_scorecard_candidate(100.0, now_utc=now_utc)
        assert candidate is not None and candidate.id == match.id


def test_reconcile_restored_progress_never_inflates_and_preserves_caught_up_and_missing_bowling() -> None:
    from dataclasses import replace

    from app.services.cricket_data.base import ExternalBattingEntry, ExternalBowlingEntry
    from app.services.cricket_data.sync_service import _reconcile_restored_scorecard_progress

    now_utc = datetime.now(timezone.utc)
    match, _ = _aus_nz_legacy_fixture(now_utc)

    # Caught-up ENG vs SA shape: 75.4 (454) + 4 (24) = 478 balls.
    eng_sa_match = replace(
        match,
        id="cricketdata:549686c8-e049-479d-8832-a253a3438830",
        provider_match_id="549686c8-e049-479d-8832-a253a3438830",
        name="England vs South Africa",
        scores=(
            ExternalInningsScore("England Inning 1", 8, 0, "4"),
            ExternalInningsScore("South Africa Inning 1", 247, 10, "75.4"),
        ),
    )
    eng_sa_sc = ExternalMatchScorecard(
        match_id=eng_sa_match.id,
        provider="cricketdata",
        provider_match_id=eng_sa_match.provider_match_id,
        innings=(
            ExternalScorecardInnings(
                inning="South Africa Inning 1",
                bowling=(
                    ExternalBowlingEntry(player_name="A", overs="18", wickets=2, runs=50),
                    ExternalBowlingEntry(player_name="B", overs="15", wickets=2, runs=50),
                    ExternalBowlingEntry(player_name="C", overs="17", wickets=2, runs=50),
                    ExternalBowlingEntry(player_name="D", overs="15", wickets=2, runs=50),
                    ExternalBowlingEntry(player_name="E", overs="1", wickets=0, runs=5),
                    ExternalBowlingEntry(player_name="F", overs="9.4", wickets=2, runs=42),
                ),
            ),
            ExternalScorecardInnings(
                inning="England Inning 1",
                bowling=(
                    ExternalBowlingEntry(player_name="G", overs="2", wickets=0, runs=4),
                    ExternalBowlingEntry(player_name="H", overs="2", wickets=0, runs=4),
                ),
            ),
        ),
        fetched_at=now_utc,
    )
    svc = _new_service()
    svc.hydrate_from_records(
        [eng_sa_match],
        scorecards={eng_sa_match.id: eng_sa_sc},
        scorecard_progress={eng_sa_match.id: (2, 478, 255)},
    )
    assert svc._scorecard_progress_by_id[eng_sa_match.id] == (2, 478, 255)
    assert svc.is_scorecard_behind_live(eng_sa_match.id) is False

    # Older caught-up scorecard must NOT inflate to a newer live match total.
    newer_eng_sa = replace(
        eng_sa_match,
        scores=(
            ExternalInningsScore("England Inning 1", 40, 1, "12"),
            ExternalInningsScore("South Africa Inning 1", 247, 10, "75.4"),
        ),
    )
    svc.hydrate_from_records(
        [newer_eng_sa],
        scorecards={eng_sa_match.id: eng_sa_sc},
        scorecard_progress={eng_sa_match.id: (2, 478, 255)},
    )
    assert svc._scorecard_progress_by_id[eng_sa_match.id] == (2, 478, 255)
    assert svc.is_scorecard_behind_live(eng_sa_match.id) is True

    # Missing bowling lines preserve stored_progress (never fabricate 0); None stays None.
    batting_only_sc = ExternalMatchScorecard(
        match_id="cricketdata:bat-only",
        provider="cricketdata",
        provider_match_id="bat-only",
        innings=(
            ExternalScorecardInnings(
                inning="Team Inning 1",
                batting=(ExternalBattingEntry(player_name="Opener", runs=10, balls=12),),
            ),
        ),
    )
    assert _reconcile_restored_scorecard_progress(batting_only_sc, (1, 12, 10)) == (1, 12, 10)
    assert _reconcile_restored_scorecard_progress(batting_only_sc, None) is None
    assert _reconcile_restored_scorecard_progress(eng_sa_sc, (2, 450, 240)) == (2, 450, 240)


def test_merge_recovery_and_lazy_db_restore_reconcile_legacy_progress(monkeypatch) -> None:
    import app.services.cricket_data.sync_service as sync_mod

    now_utc = datetime.now(timezone.utc)
    match, legacy_sc = _aus_nz_legacy_fixture(now_utc)
    legacy_progress = (2, 622, 289)

    # 1. _merge_recovered_database_state path
    svc_merge = _new_service()
    svc_merge._matches_by_id[match.id] = match
    monkeypatch.setattr(sync_mod, "load_external_matches", lambda _db: [match])
    monkeypatch.setattr(
        sync_mod,
        "load_external_scorecards_with_progress",
        lambda _db: ({match.id: legacy_sc}, {match.id: legacy_progress}),
    )
    monkeypatch.setattr(sync_mod, "load_sync_state", lambda _db, _prov: None)
    svc_merge._merge_recovered_database_state(MagicMock())
    assert svc_merge._scorecard_progress_by_id[match.id] == (2, 515, 289)
    assert svc_merge.is_scorecard_behind_live(match.id) is True

    # 2. Lazy DB restore path inside get_scorecard(allow_provider_fetch=False)
    svc_lazy = _new_service()
    svc_lazy._matches_by_id[match.id] = match
    svc_lazy._db_persistence_enabled = True
    monkeypatch.setattr(
        svc_lazy,
        "_load_scorecard_from_db_sync",
        lambda _mid: (legacy_sc, legacy_progress),
    )
    restored = asyncio.run(
        svc_lazy.get_scorecard(match.id, settings=_cfg(), allow_provider_fetch=False)
    )
    assert restored == legacy_sc
    assert svc_lazy._scorecard_progress_by_id[match.id] == (2, 515, 289)
    assert svc_lazy.is_scorecard_behind_live(match.id) is True


