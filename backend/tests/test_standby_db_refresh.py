"""Regression tests for standby PostgreSQL cache refresh, diagnostics, and leader handover."""

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import time
from unittest.mock import AsyncMock, MagicMock

from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.db.session import DatabaseUnavailableError
from app.services.cricket_data.base import (
    ExternalBattingEntry,
    ExternalBowlingEntry,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ExternalTeam,
    ProviderListResponse,
    ProviderStatusSnapshot,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.coordinator import LeaderLease, SharedScheduleSnapshot
from app.services.cricket_data.sync_service import (
    CricketDataSyncService,
    _STANDBY_DB_REFRESH_INTERVAL_SECONDS,
)
import app.services.cricket_data.sync_service as sync_mod


def _settings(*, provider: str = "sportscore") -> Settings:
    return Settings(
        _env_file=None,
        cricket_data_provider=provider,
        cricket_sync_enabled=True,
        cricket_live_refresh_interval_seconds=60,
        cricket_live_fresh_seconds=150,
        cricket_live_delayed_seconds=360,
        database_url="postgresql://user:pass@localhost:5432/krikbuzz",
    )


def _match(
    slug: str,
    *,
    provider: str = "sportscore",
    status: str = "live",
    runs: int = 80,
    wickets: int = 2,
    overs: str = "12.0",
    fetched_at: datetime,
    provider_updated_at: datetime | None = None,
) -> ExternalMatch:
    return ExternalMatch(
        id=f"{provider}:{slug}",
        provider=provider,
        provider_match_id=slug,
        name=f"India vs Sri Lanka ({slug})",
        match_status=status,  # type: ignore[arg-type]
        status_text="1st innings (home)" if status == "live" else "Not started",
        match_format="T20",
        category="international",
        is_womens=False,
        tournament_name="T20 Series India vs Sri Lanka",
        country="India",
        venue="Mumbai",
        scheduled_at=fetched_at - timedelta(hours=1),
        home_team=ExternalTeam(name="India", short_name="IND"),
        away_team=ExternalTeam(name="Sri Lanka", short_name="SL"),
        scores=(
            (ExternalInningsScore("India Inning 1", runs, wickets, overs),)
            if status == "live"
            else ()
        ),
        source_endpoint="/api/v1/cricket/live/",
        last_provider_fetch_at=fetched_at,
        provider_updated_at=provider_updated_at,
        status_confidence="verified",
    )


def _scorecard(
    match_id: str,
    *,
    provider: str = "sportscore",
    slug: str = "ind-sl",
    runs: int = 80,
    balls: int = 72,
    overs: str = "12.0",
    fetched_at: datetime,
) -> ExternalMatchScorecard:
    return ExternalMatchScorecard(
        match_id=match_id,
        provider=provider,
        provider_match_id=slug,
        innings=(
            ExternalScorecardInnings(
                inning="India Inning 1",
                batting=(
                    ExternalBattingEntry(
                        player_name="Rohit Sharma",
                        dismissal="not out",
                        runs=runs,
                        balls=balls,
                        fours=6,
                        sixes=3,
                        strike_rate=111.1,
                    ),
                ),
                bowling=(
                    ExternalBowlingEntry(
                        player_name="Wanindu Hasaranga",
                        overs=overs,
                        maidens=0,
                        runs=runs,
                        wickets=2,
                        economy=6.67,
                    ),
                ),
                extras_total=0,
                extras_detail=None,
                total_summary=f"{runs}/2 ({overs})",
                fall_of_wickets=(),
            ),
        ),
        fetched_at=fetched_at,
    )


def _make_service(
    *,
    provider_name: str = "sportscore",
    is_leader: bool = False,
) -> tuple[CricketDataSyncService, MagicMock]:
    provider = MagicMock()
    provider.provider_name = provider_name
    provider.attribution = (
        "Powered by SportScore" if provider_name == "sportscore" else "Data powered by CricketData.org"
    )
    provider.fetch_live_matches = AsyncMock(return_value=ProviderListResponse(matches=[]))
    provider.fetch_cric_score = AsyncMock(return_value=ProviderListResponse(matches=[]))
    provider.fetch_matches = AsyncMock(return_value=ProviderListResponse(matches=[]))
    provider.fetch_match_scorecard = AsyncMock(return_value=None)
    provider.fetch_match_detail = AsyncMock(return_value=None)

    redis_mgr = MagicMock()
    redis_mgr.is_connected = True
    redis_mgr.status = "connected"
    cache = CricketDataCacheService(redis_mgr=redis_mgr)
    svc = CricketDataSyncService(provider=provider, cache=cache)
    svc._coordinator.ensure_connected = AsyncMock(return_value=True)
    svc._coordinator.read_quota = AsyncMock(return_value=None)
    svc._coordinator.read_schedule = AsyncMock(return_value=None)
    svc._coordinator.update_schedule = AsyncMock(return_value=True)
    svc._coordinator.renew_leader = AsyncMock(return_value=True)
    if is_leader:
        lease = LeaderLease(owner_token="leader-1", fencing_token=101)
        svc._coordinator._lease = lease
        svc._coordinator.acquire_or_renew_leader = AsyncMock(return_value=("renewed", lease))
    else:
        svc._coordinator._lease = None
        svc._coordinator.acquire_or_renew_leader = AsyncMock(return_value=("busy", None))
    svc._db_persistence_configured = True
    svc._db_persistence_enabled = True
    svc._db_persistence_state = "database"
    svc._persistence_mode = "database"
    return svc, provider


def _patch_db(monkeypatch, *, matches: list[ExternalMatch], scorecards: dict, progress: dict, state):
    @contextmanager
    def _fake_session():
        yield MagicMock()

    monkeypatch.setattr(sync_mod.database_manager, "create_session", _fake_session)
    monkeypatch.setattr(sync_mod.database_manager, "recover", lambda _cfg=None: True)
    monkeypatch.setattr(sync_mod, "external_tables_exist", lambda _db: True)
    monkeypatch.setattr(sync_mod, "load_external_matches", lambda _db: list(matches))
    monkeypatch.setattr(
        sync_mod,
        "load_external_scorecards_with_progress",
        lambda _db: (dict(scorecards), dict(progress)),
    )
    monkeypatch.setattr(sync_mod, "load_sync_state", lambda _db, _prov: state)


def test_standby_refreshes_matches_and_scorecards_without_provider_calls(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    stale_time = now - timedelta(seconds=420)
    fresh_time = now - timedelta(seconds=20)

    old_match = _match("ind-sl", runs=40, wickets=1, overs="6.0", fetched_at=stale_time)
    new_match = _match("ind-sl", runs=92, wickets=2, overs="12.3", fetched_at=fresh_time)
    added_match = _match("aus-nz", runs=150, wickets=3, overs="40.0", fetched_at=fresh_time)
    old_sc = _scorecard("sportscore:ind-sl", runs=40, balls=36, overs="6.0", fetched_at=stale_time)
    new_sc = _scorecard("sportscore:ind-sl", runs=92, balls=75, overs="12.3", fetched_at=fresh_time)
    db_state = ProviderStatusSnapshot(
        provider="sportscore",
        is_configured=True,
        status="healthy",
        attribution="Powered by SportScore",
        last_live_sync_at=fresh_time,
        scheduler_state="running",
    )

    svc, provider = _make_service(provider_name="sportscore", is_leader=False)
    svc._matches_by_id[old_match.id] = old_match
    svc._scorecards_by_id[old_match.id] = old_sc
    svc._scorecard_progress_by_id[old_match.id] = (1, 36, 40)
    svc._coordinator.read_schedule = AsyncMock(
        return_value=SharedScheduleSnapshot(
            last_live_sync_at=fresh_time.isoformat(),
            last_attempted_fetch_at=fresh_time.isoformat(),
            next_live_refresh_at=(now + timedelta(seconds=40)).isoformat(),
            quota_key_scope="sportscore",
        )
    )
    _patch_db(
        monkeypatch,
        matches=[new_match, added_match],
        scorecards={new_match.id: new_sc},
        progress={new_match.id: (1, 75, 92)},
        state=db_state,
    )

    async def _run_once() -> None:
        task = asyncio.create_task(svc._run_loop(_settings()))
        await asyncio.sleep(0.05)
        svc._stop_event.set()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(_run_once())

    assert svc._matches_by_id["sportscore:ind-sl"].scores[0].runs == 92
    assert "sportscore:aus-nz" in svc._matches_by_id
    assert svc._scorecards_by_id["sportscore:ind-sl"].innings[0].batting[0].runs == 92
    assert svc._scorecard_progress_by_id["sportscore:ind-sl"] == (1, 75, 92)
    assert svc._standby_hydration_status == "ok"
    assert svc._standby_last_hydrated_at is not None

    diag = svc.get_diagnostics(_settings())
    assert diag["live_match_count"] == 2
    assert diag["stale_match_count"] == 0
    assert diag["local_cache_age_seconds"] is not None
    assert diag["local_cache_age_seconds"] <= 60
    assert diag["shared_last_live_sync_at"] is not None

    # Standby must never invoke external provider methods.
    provider.fetch_live_matches.assert_not_awaited()
    provider.fetch_cric_score.assert_not_awaited()
    provider.fetch_matches.assert_not_awaited()
    provider.fetch_match_scorecard.assert_not_awaited()
    provider.fetch_match_detail.assert_not_awaited()


def test_standby_diagnostics_separate_shared_timestamps_from_local_cache_age() -> None:
    now = datetime.now(timezone.utc)
    stale_local = now - timedelta(seconds=400)
    fresh_shared = now - timedelta(seconds=10)

    svc, _provider = _make_service(provider_name="sportscore", is_leader=False)
    frozen = _match("ind-sl", runs=55, wickets=1, overs="8.0", fetched_at=stale_local)
    svc._matches_by_id[frozen.id] = frozen
    svc._last_live_sync_at = stale_local

    # Mirror leader Redis schedule with mirror_to_local=False (standby path).
    svc._merge_shared_schedule(
        SharedScheduleSnapshot(
            last_live_sync_at=fresh_shared.isoformat(),
            last_attempted_fetch_at=fresh_shared.isoformat(),
            next_live_refresh_at=(now + timedelta(seconds=50)).isoformat(),
            quota_key_scope="sportscore",
        ),
        mirror_to_local=False,
    )

    diag = svc.get_diagnostics(_settings())
    assert diag["live_match_count"] == 0
    assert diag["stale_match_count"] == 1
    assert diag["local_cache_age_seconds"] is not None and diag["local_cache_age_seconds"] >= 395
    assert diag["cache_age_seconds"] is not None and diag["cache_age_seconds"] >= 395
    assert diag["last_successful_fetch_at"] == stale_local
    assert diag["local_last_live_sync_at"] == stale_local
    assert diag["shared_last_live_sync_at"] is not None
    assert (diag["shared_last_live_sync_at"] - fresh_shared).total_seconds() < 1
    assert diag["standby_hydration_status"] == "not_attempted"


def test_repeated_hydration_never_regresses_newer_in_memory_matches_or_scorecards(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    newer_ts = now - timedelta(seconds=15)
    older_ts = now - timedelta(seconds=240)
    prov_ts = now - timedelta(seconds=20)

    newer_live = _match(
        "ind-sl",
        status="live",
        runs=120,
        wickets=3,
        overs="16.2",
        fetched_at=newer_ts,
        provider_updated_at=prov_ts,
    )
    older_live = _match(
        "ind-sl",
        status="live",
        runs=88,
        wickets=2,
        overs="12.0",
        fetched_at=older_ts,
        provider_updated_at=None,
    )
    same_score_older_fetch = _match(
        "ind-sl",
        status="live",
        runs=120,
        wickets=3,
        overs="16.2",
        fetched_at=older_ts,
        provider_updated_at=None,
    )
    downgraded_upcoming = _match(
        "ind-sl",
        status="upcoming",
        fetched_at=older_ts,
    )
    newer_sc = _scorecard("sportscore:ind-sl", runs=120, balls=98, overs="16.2", fetched_at=newer_ts)
    older_sc = _scorecard("sportscore:ind-sl", runs=88, balls=72, overs="12.0", fetched_at=older_ts)
    same_prog_undated_sc = _scorecard("sportscore:ind-sl", runs=120, balls=98, overs="16.2", fetched_at=newer_ts)
    # Remove fetched_at to verify an undated DB scorecard never overwrites a timestamped local one.
    same_prog_undated_sc = ExternalMatchScorecard(
        match_id=same_prog_undated_sc.match_id,
        provider=same_prog_undated_sc.provider,
        provider_match_id=same_prog_undated_sc.provider_match_id,
        innings=same_prog_undated_sc.innings,
        fetched_at=None,
    )

    svc, _provider = _make_service(provider_name="sportscore", is_leader=False)
    svc._matches_by_id[newer_live.id] = newer_live
    svc._scorecards_by_id[newer_live.id] = newer_sc
    svc._scorecard_progress_by_id[newer_live.id] = (1, 98, 120)

    for candidate_match, candidate_sc, candidate_prog in (
        (older_live, older_sc, (1, 72, 88)),
        (same_score_older_fetch, same_prog_undated_sc, (1, 98, 120)),
        (downgraded_upcoming, older_sc, (1, 72, 88)),
    ):
        _patch_db(
            monkeypatch,
            matches=[candidate_match],
            scorecards={newer_live.id: candidate_sc},
            progress={newer_live.id: candidate_prog},
            state=None,
        )
        assert svc._refresh_standby_from_database_sync(_settings()) == "ok"
        cur = svc._matches_by_id[newer_live.id]
        assert cur.match_status == "live"
        assert cur.scores[0].runs == 120
        assert cur.scores[0].overs == "16.2"
        assert cur.last_provider_fetch_at == newer_ts
        assert cur.provider_updated_at == prov_ts
        cur_sc = svc._scorecards_by_id[newer_live.id]
        assert cur_sc.innings[0].batting[0].runs == 120
        assert cur_sc.fetched_at == newer_ts


def test_standby_triggers_refresh_when_shared_sync_advances_and_respects_30s_cadence() -> None:
    now = datetime.now(timezone.utc)
    svc, _provider = _make_service(provider_name="sportscore", is_leader=False)
    svc._matches_by_id["sportscore:ind-sl"] = _match(
        "ind-sl",
        runs=60,
        wickets=1,
        overs="8.0",
        fetched_at=now - timedelta(seconds=60),
    )
    mono_now = time.monotonic()
    svc._standby_hydration_status = "ok"
    svc._standby_next_hydration_monotonic = mono_now + _STANDBY_DB_REFRESH_INTERVAL_SECONDS
    svc._standby_last_seen_shared_sync_at = now - timedelta(seconds=60)

    # Same shared timestamp before 30s deadline -> no redundant DB query.
    same_sched = SharedScheduleSnapshot(
        last_live_sync_at=(now - timedelta(seconds=60)).isoformat(),
        quota_key_scope="sportscore",
    )
    assert svc._should_refresh_standby_db(shared_sched=same_sched, now_monotonic=mono_now + 5.0) is False

    # Leader advanced shared last_live_sync_at -> refresh immediately even before 30s.
    newer_sched = SharedScheduleSnapshot(
        last_live_sync_at=(now - timedelta(seconds=5)).isoformat(),
        quota_key_scope="sportscore",
    )
    assert svc._should_refresh_standby_db(shared_sched=newer_sched, now_monotonic=mono_now + 5.0) is True

    # Past 30s interval -> refresh even without shared schedule advancement.
    assert (
        svc._should_refresh_standby_db(
            shared_sched=same_sched,
            now_monotonic=mono_now + _STANDBY_DB_REFRESH_INTERVAL_SECONDS + 0.1,
        )
        is True
    )


def test_standby_db_error_is_handled_safely_and_recovers(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    existing = _match("ind-sl", runs=70, wickets=2, overs="10.0", fetched_at=now - timedelta(seconds=45))
    svc, provider = _make_service(provider_name="sportscore", is_leader=False)
    svc._matches_by_id[existing.id] = existing

    mark_disconnected_calls: list[str] = []
    monkeypatch.setattr(
        sync_mod.database_manager,
        "mark_disconnected",
        lambda reason="": mark_disconnected_calls.append(reason),
    )

    @contextmanager
    def _failing_session():
        raise OperationalError("SELECT 1", {}, Exception("connection dropped"))
        yield  # pragma: no cover

    monkeypatch.setattr(sync_mod.database_manager, "create_session", _failing_session)
    monkeypatch.setattr(sync_mod.database_manager, "recover", lambda _cfg=None: True)

    async def _run_failing_tick() -> None:
        task = asyncio.create_task(svc._run_loop(_settings()))
        await asyncio.sleep(0.05)
        svc._stop_event.set()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(_run_failing_tick())

    assert mark_disconnected_calls == ["OperationalError"]
    assert svc._standby_hydration_status == "error"
    assert svc._standby_hydration_error == "OperationalError"
    assert svc._matches_by_id[existing.id].scores[0].runs == 70
    diag = svc.get_diagnostics(_settings())
    assert diag["standby_hydration_status"] == "error"
    assert diag["standby_hydration_error"] == "OperationalError"
    assert any(err["category"] == "standby_db_hydration" for err in diag["recent_errors"])
    provider.fetch_live_matches.assert_not_awaited()

    # Recovery once DB comes back.
    recovered_match = _match("ind-sl", runs=85, wickets=2, overs="12.0", fetched_at=now - timedelta(seconds=5))
    _patch_db(monkeypatch, matches=[recovered_match], scorecards={}, progress={}, state=None)
    assert svc._refresh_standby_from_database_sync(_settings()) == "ok"
    assert svc._standby_hydration_status == "ok"
    assert svc._standby_hydration_error is None
    assert svc._matches_by_id[existing.id].scores[0].runs == 85


def test_standby_cricketdata_makes_zero_provider_calls_and_handles_db_unavailable(monkeypatch) -> None:
    svc, provider = _make_service(provider_name="cricketdata", is_leader=False)
    cd_cfg = _settings(provider="cricketdata")

    @contextmanager
    def _unavailable_session():
        raise DatabaseUnavailableError("db offline")
        yield  # pragma: no cover

    monkeypatch.setattr(sync_mod.database_manager, "create_session", _unavailable_session)
    monkeypatch.setattr(sync_mod.database_manager, "recover", lambda _cfg=None: False)

    async def _run_once() -> None:
        task = asyncio.create_task(svc._run_loop(cd_cfg))
        await asyncio.sleep(0.05)
        svc._stop_event.set()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(_run_once())

    assert svc._standby_hydration_status == "error"
    assert svc._standby_hydration_error == "DatabaseUnavailableError"
    provider.fetch_cric_score.assert_not_awaited()
    provider.fetch_matches.assert_not_awaited()
    provider.fetch_match_scorecard.assert_not_awaited()
    provider.fetch_live_matches.assert_not_awaited()


def test_leader_keeps_60s_interval_and_standby_handover_acquires_leadership(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    synced_match = _match("ind-sl", runs=104, wickets=3, overs="14.0", fetched_at=now)
    svc, provider = _make_service(provider_name="sportscore", is_leader=False)
    provider.fetch_live_matches = AsyncMock(return_value=ProviderListResponse(matches=[synced_match]))
    _patch_db(
        monkeypatch,
        matches=[synced_match],
        scorecards={},
        progress={},
        state=ProviderStatusSnapshot(
            provider="sportscore",
            is_configured=True,
            status="healthy",
            attribution="Powered by SportScore",
            last_live_sync_at=now - timedelta(seconds=55),
            scheduler_state="running",
        ),
    )

    lease = LeaderLease(owner_token="render-new", fencing_token=200)
    calls = 0

    async def _handover_lease():
        nonlocal calls
        calls += 1
        if calls == 1:
            svc._coordinator._lease = None
            return ("busy", None)
        svc._coordinator._lease = lease
        return ("acquired", lease)

    svc._coordinator.acquire_or_renew_leader = AsyncMock(side_effect=_handover_lease)
    svc._persist_sync_state_only_sync = MagicMock(return_value="committed")  # type: ignore[method-assign]

    async def _run_handover() -> None:
        # First pass runs as standby (hydrates DB without calling provider).
        svc._stop_event.clear()
        orig_wait = asyncio.wait_for
        waits = 0

        async def _fast_wait(coro, timeout):
            nonlocal waits
            waits += 1
            if waits >= 2:
                svc._stop_event.set()
                return await orig_wait(coro, timeout=0.05)
            coro.close()
            raise asyncio.TimeoutError()

        monkeypatch.setattr(asyncio, "wait_for", _fast_wait)
        await svc._run_loop(_settings())

    asyncio.run(_run_handover())

    assert svc._standby_hydration_status == "ok"
    assert svc._matches_by_id["sportscore:ind-sl"].scores[0].runs == 104
    assert svc._coordinator.is_leader is True
    assert svc._current_refresh_interval_seconds == 60
    assert svc.compute_next_live_interval_seconds(_settings()) == 60
    # Handover did not burst-call provider during standby or initial schedule_init.
    provider.fetch_live_matches.assert_not_awaited()


def test_standby_db_connection_failure_and_recovery_keep_health_status_honest(monkeypatch) -> None:
    """Real DatabaseManager transitions: connected -> disconnected/degraded -> connected/database without engine dispose."""
    from contextlib import nullcontext
    from app.db.session import DatabaseManager

    now = datetime.now(timezone.utc)
    cached_match = _match("ind-sl", runs=70, wickets=2, overs="10.0", fetched_at=now - timedelta(seconds=60))
    cached_sc = _scorecard("sportscore:ind-sl", runs=70, balls=60, overs="10.0", fetched_at=now - timedelta(seconds=60))
    recovered_match = _match("ind-sl", runs=95, wickets=2, overs="13.0", fetched_at=now - timedelta(seconds=5))
    recovered_sc = _scorecard("sportscore:ind-sl", runs=95, balls=78, overs="13.0", fetched_at=now - timedelta(seconds=5))

    dm = DatabaseManager()
    dispose_calls = 0
    ping_should_succeed = False
    query_should_fail = True

    class _FakeConn:
        def execute(self, _stmt):
            if not ping_should_succeed:
                raise OperationalError("SELECT 1", {}, Exception("db unreachable"))
            return 1

    class _FakeEngine:
        def connect(self):
            return nullcontext(_FakeConn())

        def dispose(self):
            nonlocal dispose_calls
            dispose_calls += 1

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc, _tb):
            return False

    dm._engine = _FakeEngine()  # type: ignore[assignment]
    dm._session_factory = lambda: _FakeSession()  # type: ignore[assignment]
    dm._endpoint = "localhost:5432/krikbuzz"
    dm._status = "connected"

    monkeypatch.setattr(sync_mod, "database_manager", dm)
    monkeypatch.setattr(sync_mod, "external_tables_exist", lambda _db: True)

    def _load_matches(_db):
        if query_should_fail:
            raise OperationalError("SELECT external_matches", {}, Exception("connection reset"))
        return [recovered_match]

    monkeypatch.setattr(sync_mod, "load_external_matches", _load_matches)
    monkeypatch.setattr(
        sync_mod,
        "load_external_scorecards_with_progress",
        lambda _db: ({recovered_match.id: recovered_sc}, {recovered_match.id: (1, 78, 95)}),
    )
    monkeypatch.setattr(sync_mod, "load_sync_state", lambda _db, _prov: None)

    svc, provider = _make_service(provider_name="sportscore", is_leader=False)
    svc._matches_by_id[cached_match.id] = cached_match
    svc._scorecards_by_id[cached_match.id] = cached_sc
    svc._scorecard_progress_by_id[cached_match.id] = (1, 60, 70)

    # 1. Connection failure marks both database_manager and sync_service degraded while retaining cache.
    assert svc._refresh_standby_from_database_sync(_settings()) == "error"
    assert dm.status == "disconnected"
    assert dm.is_connected is False
    assert svc._db_persistence_state == "degraded"
    assert svc._persistence_mode == "memory"
    assert svc._standby_hydration_status == "error"
    assert svc._standby_hydration_error == "OperationalError"
    assert svc._matches_by_id[cached_match.id].scores[0].runs == 70
    assert svc._scorecards_by_id[cached_match.id].innings[0].batting[0].runs == 70

    # 2. Failed recovery during backoff stays honestly disconnected/degraded/error and retains cache.
    assert svc._refresh_standby_from_database_sync(_settings()) == "error"
    assert dm.status == "disconnected"
    assert dm.is_connected is False
    assert svc._db_persistence_state == "degraded"
    assert svc._standby_hydration_status == "error"
    assert svc._standby_hydration_error == "DatabaseUnavailableError"
    assert svc._matches_by_id[cached_match.id].scores[0].runs == 70
    assert svc._scorecards_by_id[cached_match.id].innings[0].batting[0].runs == 70

    # 3. Once backoff elapses and DB answers SELECT 1, ping() restores connected without disposing pool.
    dm._next_reconnect_monotonic = time.monotonic() - 1.0
    ping_should_succeed = True
    query_should_fail = False
    assert svc._refresh_standby_from_database_sync(_settings()) == "ok"
    assert dispose_calls == 0
    assert dm.status == "connected"
    assert dm.is_connected is True
    assert svc._db_persistence_state == "database"
    assert svc._persistence_mode == "database"
    assert svc._standby_hydration_status == "ok"
    assert svc._standby_hydration_error is None
    assert svc._matches_by_id[cached_match.id].scores[0].runs == 95
    assert svc._scorecards_by_id[cached_match.id].innings[0].batting[0].runs == 95
    provider.fetch_live_matches.assert_not_awaited()
    provider.fetch_match_scorecard.assert_not_awaited()


def test_standby_scope_guard_blocks_mismatched_and_allows_matching_schedule_trigger() -> None:
    from app.services.cricket_data.coordinator import compute_api_key_scope

    now = datetime.now(timezone.utc)
    local_ts = now - timedelta(seconds=60)
    newer_shared_ts = now - timedelta(seconds=5)
    mono_now = time.monotonic()

    # SportScore standby ignores CricketData and unscoped schedules, accepts 'sportscore'.
    ss_cfg = _settings(provider="sportscore")
    ss_svc, _ss_provider = _make_service(provider_name="sportscore", is_leader=False)
    ss_svc._matches_by_id["sportscore:ind-sl"] = _match("ind-sl", fetched_at=local_ts)
    ss_svc._last_live_sync_at = local_ts
    ss_svc._standby_hydration_status = "ok"
    ss_svc._standby_next_hydration_monotonic = mono_now + _STANDBY_DB_REFRESH_INTERVAL_SECONDS

    cd_sched = SharedScheduleSnapshot(
        last_live_sync_at=newer_shared_ts.isoformat(),
        quota_key_scope="04bcf42feb883354",
    )
    unscoped_sched = SharedScheduleSnapshot(
        last_live_sync_at=newer_shared_ts.isoformat(),
        quota_key_scope=None,
    )
    ss_sched = SharedScheduleSnapshot(
        last_live_sync_at=newer_shared_ts.isoformat(),
        quota_key_scope="sportscore",
    )
    assert ss_svc._should_refresh_standby_db(shared_sched=cd_sched, cfg=ss_cfg, now_monotonic=mono_now + 5.0) is False
    assert ss_svc._should_refresh_standby_db(shared_sched=unscoped_sched, cfg=ss_cfg, now_monotonic=mono_now + 5.0) is False
    assert ss_svc._last_live_sync_at == local_ts
    assert ss_svc._should_refresh_standby_db(shared_sched=ss_sched, cfg=ss_cfg, now_monotonic=mono_now + 5.0) is True
    # 30s fallback still refreshes even when shared schedule is mismatched.
    assert (
        ss_svc._should_refresh_standby_db(
            shared_sched=cd_sched,
            cfg=ss_cfg,
            now_monotonic=mono_now + _STANDBY_DB_REFRESH_INTERVAL_SECONDS + 0.1,
        )
        is True
    )

    # CricketData standby (even before _active_quota_key_scope is initialized) enforces matching key scope.
    fake_key = "test-cricketdata-key-12345"
    expected_cd_scope = compute_api_key_scope(fake_key)
    cd_cfg = Settings(
        _env_file=None,
        cricket_data_provider="cricketdata",
        cricket_data_api_key=fake_key,
        cricket_sync_enabled=True,
        cricket_live_refresh_interval_seconds=60,
        database_url="postgresql://user:pass@localhost:5432/krikbuzz",
    )
    cd_svc, _cd_provider = _make_service(provider_name="cricketdata", is_leader=False)
    cd_svc._matches_by_id["cricketdata:ind-sl"] = _match("ind-sl", provider="cricketdata", fetched_at=local_ts)
    cd_svc._last_live_sync_at = local_ts
    cd_svc._standby_hydration_status = "ok"
    cd_svc._standby_next_hydration_monotonic = mono_now + _STANDBY_DB_REFRESH_INTERVAL_SECONDS

    assert cd_svc._should_refresh_standby_db(shared_sched=ss_sched, cfg=cd_cfg, now_monotonic=mono_now + 5.0) is False
    assert cd_svc._should_refresh_standby_db(shared_sched=unscoped_sched, cfg=cd_cfg, now_monotonic=mono_now + 5.0) is False
    assert cd_svc._should_refresh_standby_db(shared_sched=cd_sched, cfg=cd_cfg, now_monotonic=mono_now + 5.0) is False
    assert cd_svc._last_live_sync_at == local_ts
    matching_cd_sched = SharedScheduleSnapshot(
        last_live_sync_at=newer_shared_ts.isoformat(),
        quota_key_scope=expected_cd_scope,
    )
    assert cd_svc._should_refresh_standby_db(shared_sched=matching_cd_sched, cfg=cd_cfg, now_monotonic=mono_now + 5.0) is True
