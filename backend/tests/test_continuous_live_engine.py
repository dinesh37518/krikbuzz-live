"""Deterministic tests covering scenarios A-O and Q of the continuous live cricket engine.

No external provider, Redis, or PostgreSQL connections are used.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

from app.core.config import Settings
from app.services.cricket_data.base import (
    CricketDataNotFoundError,
    CricketDataTimeoutError,
    ExternalBattingEntry,
    ExternalBowlingEntry,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ExternalTeam,
    ProviderListResponse,
    ProviderQuotaInfo,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.coordinator import (
    DistributedReservation,
    LeaderLease,
    SharedQuotaSnapshot,
)
from app.services.cricket_data.normalizer import (
    normalize_cricketdata_cricscore,
    normalize_cricketdata_scorecard,
)
from app.services.cricket_data.status_validator import (
    is_eligible_live_match,
    validate_match_status,
)
from app.services.cricket_data.sync_service import (
    CricketDataSyncService,
    _scorecard_progress_key,
    is_regressive_live_snapshot,
    overs_to_balls,
)


def _cfg() -> Settings:
    return Settings(
        _env_file=None,
        cricket_data_api_key="test-key-never-real-value-12345678",
        cricket_sync_enabled=True,
        cricket_min_reserve_hits=0,
        cricket_live_refresh_interval_seconds=60,
        cricket_scorecard_hit_cost=10,
        cricket_scorecard_min_remaining_hits=10,
    )


def _make_match(
    pid: str,
    *,
    status: str = "live",
    status_text: str = "In progress",
    scores: tuple[ExternalInningsScore, ...] = (),
    fetched_at: datetime | None = None,
    match_format: str = "T20",
    category: str = "international",
    provider_updated_at: datetime | None = None,
) -> ExternalMatch:
    now = fetched_at or datetime.now(timezone.utc)
    return ExternalMatch(
        id=f"cricketdata:{pid}",
        provider="cricketdata",
        provider_match_id=pid,
        name=f"Team {pid} A vs Team {pid} B",
        match_status=status,
        status_text=status_text,
        match_format=match_format,
        category=category,
        is_womens=False,
        tournament_name="Series 2026",
        country=None,
        venue=None,
        scheduled_at=now - timedelta(hours=2),
        home_team=ExternalTeam(f"Team {pid} A"),
        away_team=ExternalTeam(f"Team {pid} B"),
        scores=scores,
        last_provider_fetch_at=now,
        last_successful_sync_at=now,
        provider_updated_at=provider_updated_at,
        status_confidence="verified",
        status_reason="cricscore_ms_live" if status == "live" else "cricscore_ms_result",
        raw_status={"provider_ms": "live" if status == "live" else "result"},
    )


def _new_wired_service(
    *,
    provider: MagicMock | None = None,
    is_leader: bool = True,
    fencing_token: int = 1,
    hits_today: int = 10,
) -> CricketDataSyncService:
    prov = provider or MagicMock()
    prov.provider_name = "cricketdata"
    prov.attribution = "Data powered by CricketData.org"
    if not hasattr(prov, "fetch_cric_score") or isinstance(prov.fetch_cric_score, MagicMock):
        prov.fetch_cric_score = AsyncMock()
    rm = MagicMock(is_connected=True, client=None)
    rm.ensure_connected = AsyncMock(return_value=True)
    cache = CricketDataCacheService(redis_mgr=rm)
    svc = CricketDataSyncService(provider=prov, cache=cache)
    lease = LeaderLease(owner_token=f"owner-{fencing_token}", fencing_token=fencing_token)
    svc._coordinator.ensure_connected = AsyncMock(return_value=True)
    svc._coordinator.acquire_or_renew_leader = AsyncMock(
        return_value=("acquired", lease) if is_leader else ("busy", None)
    )
    svc._coordinator.renew_leader = AsyncMock(return_value=is_leader)
    svc._coordinator._lease = lease if is_leader else None
    svc._coordinator.read_quota = AsyncMock(
        return_value=SharedQuotaSnapshot(
            hits_today=hits_today,
            hits_limit=100,
            uncertain_hits=0,
            quota_uncertain=False,
            cooldown_remaining_seconds=0,
            utc_day="2026-12-27",
        )
    )
    svc._coordinator.update_schedule = AsyncMock(return_value=True)
    svc._coordinator.reserve_quota = AsyncMock(
        return_value=(
            "ok",
            DistributedReservation(
                reservation_id="r1",
                utc_day="2026-12-27",
                kind="live",
                hits=1,
                op_generation=1,
                owner_token=lease.owner_token,
            ),
            SharedQuotaSnapshot(
                hits_today=hits_today,
                hits_limit=100,
                uncertain_hits=0,
                quota_uncertain=False,
                cooldown_remaining_seconds=0,
                utc_day="2026-12-27",
            ),
        )
    )
    svc._coordinator.reconcile_and_release = AsyncMock(
        return_value=SharedQuotaSnapshot(
            hits_today=hits_today + 1,
            hits_limit=100,
            uncertain_hits=0,
            quota_uncertain=False,
            cooldown_remaining_seconds=0,
            utc_day="2026-12-27",
        )
    )
    svc._coordinator.release_reservation = AsyncMock(
        return_value=SharedQuotaSnapshot(
            hits_today=hits_today,
            hits_limit=100,
            uncertain_hits=0,
            quota_uncertain=False,
            cooldown_remaining_seconds=0,
            utc_day="2026-12-27",
        )
    )
    svc._coordinator.set_cooldown = AsyncMock(return_value=None)
    return svc


def test_not_found_error_category_and_strict_overs_parsing() -> None:
    # Duplicate class attribute bug fix verification.
    assert CricketDataNotFoundError.category == "not_found"

    # Legal balls parsing (never treats 10.1 as decimal 10.1; rejects malformed strings).
    assert overs_to_balls("0.5") == 5
    assert overs_to_balls("10.1") == 61
    assert overs_to_balls("49.6") == 300
    assert overs_to_balls("10.9") == 0
    assert overs_to_balls("10.20") == 0
    assert overs_to_balls("-1.2") == 0
    assert overs_to_balls("nan") == 0

    # Blank format senior intl with >50 overs -> TEST; unknown blank short game stays OTHER.
    test_m = normalize_cricketdata_cricscore(
        {
            "id": "eng-sa-test",
            "dateTimeGMT": "2026-12-26T08:00:00",
            "matchType": "",
            "status": "Day 1: Stumps",
            "ms": "live",
            "t1": "England [ENG]",
            "t2": "South Africa [RSA]",
            "t1s": "8/0 (4)",
            "t2s": "247/10 (75.4)",
            "series": "England tour of South Africa, 2026-27",
        },
        fetched_at=datetime.now(timezone.utc),
    )
    assert test_m is not None and test_m.match_format == "TEST"

    unknown_m = normalize_cricketdata_cricscore(
        {
            "id": "unk-1",
            "dateTimeGMT": "2026-12-27T08:00:00",
            "matchType": "",
            "status": "In progress",
            "ms": "live",
            "t1": "Club A [CLA]",
            "t2": "Club B [CLB]",
            "t1s": "32/1 (5.2)",
            "t2s": "",
            "series": "Local Cup",
        },
        fetched_at=datetime.now(timezone.utc),
    )
    assert unknown_m is not None and unknown_m.match_format == "OTHER"

    # Never infer LIVE from scores alone when flags/ms are missing.
    res = validate_match_status(
        status_text="",
        match_started=None,
        match_ended=None,
        provider_ms=None,
        has_scores=True,
        has_scheduled_at=False,
        both_teams_placeholder=False,
    )
    assert res.status == "unknown" and res.confidence == "unverified"


def test_scenarios_a_b_c_h_day1_to_day4_discovery_and_ghost_live_retirement() -> None:
    day1 = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    day4 = day1 + timedelta(days=3)
    cfg = _cfg()

    day1_old_live = _make_match(
        "day1-ghost",
        status="live",
        status_text="In progress",
        scores=(ExternalInningsScore("Team A Inning 1", 80, 2, "10.1"),),
        fetched_at=day1,
    )
    day1_finished = _make_match(
        "day1-done",
        status="live",
        status_text="In progress",
        scores=(ExternalInningsScore("Team A Inning 1", 150, 7, "19.2"),),
        fetched_at=day1,
    )
    svc = _new_wired_service()
    svc.hydrate_from_records([day1_old_live, day1_finished])
    svc._last_live_sync_at = day1

    # On Day 4: day1-done reports completed, day1-ghost disappears from feed, day4-new starts live.
    day1_done_now = _make_match(
        "day1-done",
        status="completed",
        status_text="Team B won by 4 wkts",
        scores=(
            ExternalInningsScore("Team A Inning 1", 158, 8, "20"),
            ExternalInningsScore("Team B Inning 1", 159, 6, "19.3"),
        ),
        fetched_at=day4,
    )
    day4_new = _make_match(
        "day4-new",
        status="live",
        status_text="Team A batting",
        scores=(ExternalInningsScore("Team A Inning 1", 44, 1, "5.3"),),
        fetched_at=day4,
    )
    svc._upsert_matches([day1_done_now, day4_new])
    svc._last_live_sync_at = day4

    live_matches, total_live, _ = svc.query_matches(status="live", settings=cfg, now=day4)
    live_ids = [m.id for m in live_matches]
    assert total_live == 1 and live_ids == [day4_new.id]

    recent_matches, _total_recent, _ = svc.query_matches(status="recent", settings=cfg, now=day4)
    assert any(m.id == day1_done_now.id for m in recent_matches)
    assert not is_eligible_live_match(svc._apply_freshness(day1_old_live, settings=cfg, now=day4))

    # Ghost Day 1 match must never be chosen for automatic scorecard refresh over Day 4 live match.
    candidate = svc._select_auto_scorecard_candidate(100.0, now_utc=day4)
    assert candidate is not None and candidate.id == day4_new.id

    # If Day 4 match also finishes, has_active_live_matches() must become False despite ghost row.
    day4_done = _make_match(
        "day4-new",
        status="completed",
        status_text="Team A won by 10 runs",
        scores=(
            ExternalInningsScore("Team A Inning 1", 160, 5, "20"),
            ExternalInningsScore("Team B Inning 1", 150, 9, "20"),
        ),
        fetched_at=day4 + timedelta(hours=3),
    )
    svc._upsert_matches([day4_done])
    svc._last_live_sync_at = day4 + timedelta(hours=3)
    assert svc.has_active_live_matches() is False


def test_scenarios_d_e_f_g_i_progression_innings_scorecard_and_stale_rejection() -> None:
    now = datetime.now(timezone.utc)
    # D, E, F: batting runs, wicket, bowling overs update cleanly while preserving zeros vs None.
    sc_raw_1 = {
        "id": "m-prog",
        "name": "India vs Australia, 1st T20I",
        "matchType": "t20",
        "status": "India batting",
        "dateTimeGMT": now.isoformat(),
        "matchStarted": True,
        "matchEnded": False,
        "teams": ["India", "Australia"],
        "score": [{"inning": "India Inning 1", "r": 42, "w": 1, "o": 5.2}],
        "scorecard": [
            {
                "inning": "India Inning 1",
                "batting": [{"batsman": {"id": "p1", "name": "Batter 1"}, "r": 20, "b": 14, "4s": 0, "6s": 2, "sr": 142.86, "dismissal-text": "batting"}],
                "bowling": [{"bowler": {"id": "b1", "name": "Bowler 1"}, "o": "3.2", "m": 0, "r": 24, "w": 1, "eco": 7.2, "wd": 0, "nb": 0}],
            }
        ],
    }
    sc1, m1 = normalize_cricketdata_scorecard(sc_raw_1, fallback_match_id="m-prog")
    assert m1 is not None
    assert sc1.innings[0].batting[0].fours == 0
    assert sc1.innings[0].bowling[0].maidens == 0
    assert sc1.innings[0].bowling[0].wides == 0
    assert sc1.innings[0].batting[0].provider_player_id == "p1"

    # G: innings break -> second innings transition accepted; reverse break rejected.
    inn_break = _make_match(
        "m-inn",
        status="live",
        status_text="Innings Break",
        scores=(ExternalInningsScore("Team A Inning 1", 170, 6, "20"),),
        fetched_at=now,
    )
    second_inn = _make_match(
        "m-inn",
        status="live",
        status_text="Team B need 160 runs",
        scores=(
            ExternalInningsScore("Team A Inning 1", 170, 6, "20"),
            ExternalInningsScore("Team B Inning 1", 11, 0, "1.2"),
        ),
        fetched_at=now + timedelta(minutes=2),
    )
    assert is_regressive_live_snapshot(inn_break, second_inn) is False
    assert is_regressive_live_snapshot(second_inn, inn_break) is True

    # I: stale same-ball wicket regression (100/3 vs 100/4) is rejected.
    m_w4 = _make_match(
        "m-wkt",
        scores=(ExternalInningsScore("Team A Inning 1", 100, 4, "15"),),
        fetched_at=now,
    )
    m_w3 = _make_match(
        "m-wkt",
        scores=(ExternalInningsScore("Team A Inning 1", 100, 3, "15"),),
        fetched_at=now + timedelta(seconds=30),
    )
    assert is_regressive_live_snapshot(m_w4, m_w3) is True


def test_scenario_j_k_l_m_n_failure_recovery_takeover_db_outage_and_contention() -> None:
    cfg = _cfg()
    # J: temporary provider failure preserves cached live data and recovers on next sync.
    provider = MagicMock()
    provider.provider_name = "cricketdata"
    provider.attribution = "Data powered by CricketData.org"
    existing = _make_match(
        "live-j",
        scores=(ExternalInningsScore("Team A Inning 1", 60, 1, "8"),),
    )
    updated = _make_match(
        "live-j",
        scores=(ExternalInningsScore("Team A Inning 1", 72, 1, "9.2"),),
    )
    provider.fetch_cric_score = AsyncMock(
        side_effect=[
            CricketDataTimeoutError("timeout", attempts_made=1, uncertain_attempts=1),
            ProviderListResponse(matches=[updated], quota=ProviderQuotaInfo(hits_today=12, hits_limit=100)),
        ]
    )
    svc = _new_wired_service(provider=provider, is_leader=True, fencing_token=10, hits_today=10)
    svc._upsert_matches([existing])
    assert asyncio.run(svc.sync_live(settings=cfg, require_leader=True)) == 0
    assert svc._matches_by_id[existing.id].scores[0].runs == 60
    assert asyncio.run(svc.sync_live(settings=cfg, require_leader=True)) == 1
    assert svc._matches_by_id[existing.id].scores[0].runs == 72

    # K & M: temporary DB outage marks service degraded (not memory mode) while keeping cached scores.
    svc.mark_database_unavailable(
        Settings(_env_file=None, database_url="postgresql://user:pass@localhost:5432/krikbuzz"),
        reason="OperationalError",
    )
    assert svc._db_persistence_state == "degraded"
    assert svc._matches_by_id[existing.id].scores[0].runs == 72

    # L & N: two instances — standby cannot sync while leader holds lease; after lease expiry new fence wins.
    standby_provider = MagicMock()
    standby_provider.provider_name = "cricketdata"
    standby_provider.fetch_cric_score = AsyncMock(
        return_value=ProviderListResponse(matches=[updated], quota=ProviderQuotaInfo(hits_today=13, hits_limit=100))
    )
    standby = _new_wired_service(provider=standby_provider, is_leader=False, fencing_token=11, hits_today=12)
    assert asyncio.run(standby.sync_live(settings=cfg, require_leader=True)) == 0
    assert standby_provider.fetch_cric_score.await_count == 0

    # Lease takeover: standby acquires new leader fence 11 and successfully syncs.
    new_lease = LeaderLease(owner_token="owner-11", fencing_token=11)
    standby._coordinator._lease = new_lease
    standby._coordinator.renew_leader = AsyncMock(return_value=True)
    standby._coordinator.acquire_or_renew_leader = AsyncMock(return_value=("acquired", new_lease))
    assert asyncio.run(standby.sync_live(settings=cfg, require_leader=True)) == 1
    assert standby_provider.fetch_cric_score.await_count == 1


def test_scenario_o_scorecard_team_vs_player_discrepancy_detected() -> None:
    now = datetime.now(timezone.utc)
    match = _make_match(
        "aus-nz-o",
        match_format="TEST",
        scores=(
            ExternalInningsScore("Australia Inning 1", 228, 10, "75.4"),
            ExternalInningsScore("New Zealand Inning 1", 61, 1, "28"),
        ),
        fetched_at=now,
    )
    sc = ExternalMatchScorecard(
        match_id=match.id,
        provider="cricketdata",
        provider_match_id=match.provider_match_id,
        innings=(
            ExternalScorecardInnings(
                inning="Australia Inning 1",
                bowling=(ExternalBowlingEntry(player_name="B1", overs="75.4", wickets=10, runs=228),),
            ),
            ExternalScorecardInnings(
                inning="New Zealand Inning 1",
                batting=(ExternalBattingEntry(player_name="Tom Latham", runs=12, balls=27),),
                bowling=(ExternalBowlingEntry(player_name="B2", overs="10.1", wickets=0, runs=26),),
            ),
        ),
        fetched_at=now,
    )
    svc = _new_wired_service()
    svc.hydrate_from_records(
        [match],
        scorecards={match.id: sc},
        scorecard_progress={match.id: (2, 622, 289)},
    )
    assert _scorecard_progress_key(sc, match) == (2, 515, 289)
    assert svc._scorecard_progress_by_id[match.id] == (2, 515, 289)
    assert svc.is_scorecard_behind_live(match.id) is True


def test_scenario_q_50_concurrent_viewers_trigger_zero_provider_calls(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import app.api.global_cricket as global_cricket_api
    import app.main as app_main
    from app.main import app

    now = datetime.now(timezone.utc)
    match = _make_match(
        "live-50",
        scores=(ExternalInningsScore("Team A Inning 1", 112, 3, "13.4"),),
        fetched_at=now,
    )
    sc = ExternalMatchScorecard(
        match_id=match.id,
        provider="cricketdata",
        provider_match_id=match.provider_match_id,
        innings=(
            ExternalScorecardInnings(
                inning="Team A Inning 1",
                batting=(ExternalBattingEntry(player_name="Opener", runs=55, balls=38),),
                bowling=(ExternalBowlingEntry(player_name="Pacer", overs="13.4", wickets=3, runs=112),),
            ),
        ),
        fetched_at=now,
    )
    provider = MagicMock()
    provider.provider_name = "cricketdata"
    provider.attribution = "Data powered by CricketData.org"
    provider.fetch_cric_score = AsyncMock()
    provider.fetch_match_scorecard = AsyncMock()
    svc = _new_wired_service(provider=provider)
    svc._matches_by_id[match.id] = match
    svc._scorecards_by_id[match.id] = sc
    svc._scorecard_progress_by_id[match.id] = _scorecard_progress_key(sc, match)
    cfg = _cfg()

    monkeypatch.setattr(global_cricket_api, "cricket_data_sync_service", svc)
    monkeypatch.setattr(global_cricket_api, "get_settings", lambda: cfg)
    monkeypatch.setattr(app_main, "get_settings", lambda: Settings(_env_file=None, cricket_data_api_key=None))

    async def _run_50_viewers() -> None:
        with TestClient(app) as client:
            for _ in range(50):
                r_list = client.get("/api/global/matches?status=live")
                r_detail = client.get(f"/api/global/matches/{match.id}")
                r_sc = client.get(f"/api/matches/{match.id}/scorecard")
                assert r_list.status_code == 200 and r_list.headers.get("cache-control") == "no-store"
                assert r_detail.status_code == 200 and r_detail.headers.get("cache-control") == "no-store"
                assert r_sc.status_code == 200 and r_sc.headers.get("cache-control") == "no-store"

    asyncio.run(_run_50_viewers())
    assert provider.fetch_cric_score.await_count == 0
    assert provider.fetch_match_scorecard.await_count == 0
