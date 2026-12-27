"""Deterministic backend tests for live-score/scorecard progress synchronization."""

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import app.services.cricket_data.sync_service as sync_module
from app.core.config import Settings
from app.services.cricket_data.base import (
    ExternalBattingEntry,
    ExternalBowlingEntry,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ExternalTeam,
    ProviderScorecardResponse,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.coordinator import LeaderLease
from app.services.cricket_data.persistence import ScorecardBundlePersistResult
from app.services.cricket_data.sportscore_normalizer import normalize_sportscore_scorecard
from app.services.cricket_data.sync_service import CricketDataSyncService


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        cricket_data_provider="sportscore",
        cricket_sync_enabled=True,
        cricket_live_refresh_interval_seconds=60,
    )


def _ind_sl_match(
    *,
    runs: int = 200,
    wickets: int = 4,
    overs: str = "15.2",
    status: str = "live",
    scores: tuple[ExternalInningsScore, ...] | None = None,
    fetched_at: datetime,
    provider_updated_at: datetime | None = None,
) -> ExternalMatch:
    return ExternalMatch(
        id="sportscore:india-vs-sri-lanka",
        provider="sportscore",
        provider_match_id="india-vs-sri-lanka",
        name="India vs Sri Lanka, T20 Series",
        match_status=status,  # type: ignore[arg-type]
        status_text="1st innings (home)" if status == "live" else "Completed",
        match_format="T20",
        category="international",
        is_womens=False,
        tournament_name="T20 Series India vs Sri Lanka",
        country="India",
        venue="Mumbai",
        scheduled_at=fetched_at - timedelta(hours=1),
        home_team=ExternalTeam(name="India", short_name="IND"),
        away_team=ExternalTeam(name="Sri Lanka", short_name="SL"),
        scores=scores
        if scores is not None
        else (ExternalInningsScore("India Inning 1", runs, wickets, overs),),
        last_provider_fetch_at=fetched_at,
        provider_updated_at=provider_updated_at,
        status_confidence="verified",
    )


def _scorecard(
    *,
    overs: str = "15.2",
    runs: int = 200,
    dismissed: int = 4,
    bowler_wickets: int = 4,
    second_inning: bool = False,
    fetched_at: datetime,
) -> ExternalMatchScorecard:
    batting = [
        ExternalBattingEntry(
            player_name=f"Batter {i}",
            dismissal="c Fielder b Bowler" if i <= dismissed else "not out",
            runs=20,
            balls=15,
            fours=2,
            sixes=1,
            strike_rate=133.3,
        )
        for i in range(1, max(dismissed + 2, 6) + 1)
    ]
    inns = [
        ExternalScorecardInnings(
            inning="India Inning 1",
            batting=tuple(batting),
            bowling=(
                ExternalBowlingEntry(
                    player_name="Bowler A",
                    overs=overs,
                    maidens=0,
                    runs=runs,
                    wickets=bowler_wickets,
                    economy=12.0,
                ),
            ),
            extras_total=6,
            extras_detail=None,
            total_summary=f"{runs} ({overs} ov)",
            fall_of_wickets=(),
        )
    ]
    if second_inning:
        inns.append(
            ExternalScorecardInnings(
                inning="Sri Lanka Inning 1",
                batting=(
                    ExternalBattingEntry(
                        player_name="Pathum Nissanka",
                        dismissal="not out",
                        runs=12,
                        balls=8,
                        fours=2,
                        sixes=0,
                        strike_rate=150.0,
                    ),
                ),
                bowling=(
                    ExternalBowlingEntry(
                        player_name="Jasprit Bumrah",
                        overs="1.2",
                        maidens=0,
                        runs=12,
                        wickets=0,
                        economy=9.0,
                    ),
                ),
                extras_total=0,
                extras_detail=None,
                total_summary="12 (1.2 ov)",
                fall_of_wickets=(),
            )
        )
    return ExternalMatchScorecard(
        match_id="sportscore:india-vs-sri-lanka",
        provider="sportscore",
        provider_match_id="india-vs-sri-lanka",
        innings=tuple(inns),
        fetched_at=fetched_at,
    )


def _wired_service(provider: MagicMock) -> CricketDataSyncService:
    redis_mgr = MagicMock()
    redis_mgr.is_connected = True
    redis_mgr.status = "connected"
    cache = CricketDataCacheService(redis_mgr=redis_mgr)
    cache.get_json = AsyncMock(return_value=None)  # type: ignore[method-assign]
    cache.set_json = AsyncMock(return_value=True)  # type: ignore[method-assign]
    svc = CricketDataSyncService(provider=provider, cache=cache)
    lease = LeaderLease(owner_token="leader-1", fencing_token=1)
    svc._coordinator.ensure_connected = AsyncMock(return_value=True)
    svc._coordinator.acquire_scorecard_lock = AsyncMock(
        return_value=MagicMock(owner_token="sc-1", match_id="sportscore:india-vs-sri-lanka")
    )
    svc._coordinator.renew_scorecard_lock = AsyncMock(return_value=True)
    svc._coordinator.release_scorecard_lock = AsyncMock(return_value=None)
    svc._coordinator._lease = lease
    svc._db_persistence_state = "memory_mode"
    svc._db_persistence_enabled = False
    svc._persistence_mode = "memory"
    return svc


def test_sportscore_total_summary_uses_legal_bowling_overs_not_batting_balls() -> None:
    payload = {
        "updated": "2026-12-27T14:49:04Z",
        "match": {
            "url": "/cricket/match/india-vs-sri-lanka/",
            "home": "India",
            "away": "Sri Lanka",
            "status": "live",
            "status_text": "1st innings (home)",
            "home_innings": [{"runs": 200, "wickets": 5, "overs": "15.4", "super_over": False}],
            "away_innings": [{"runs": 0, "wickets": 0, "overs": "0", "super_over": False}],
            "scorecard": {
                "innings": [
                    {
                        "inning": 1,
                        "batting_runs": 200,
                        "batting_balls": 96,  # includes 2 wides/no-balls
                        "extras": 6,
                        "batting": [{"name": "Batter 1", "runs": 66, "balls": 25, "out": False}],
                        "bowling": [
                            {"name": "Bowler 1", "overs": "10", "runs": 120, "wickets": 3, "econ": 12.0},
                            {"name": "Bowler 2", "overs": "5.4", "runs": 80, "wickets": 2, "econ": 14.1},
                        ],
                    }
                ]
            },
        },
    }
    sc, match = normalize_sportscore_scorecard(payload, fallback_slug="india-vs-sri-lanka")
    assert match is not None and match.scores[0].overs == "15.4"
    assert sc.innings[0].total_summary == "200 (15.4 ov)"


def test_live_score_15_2_vs_scorecard_15_3_detected_ahead_and_innings_transition() -> None:
    now = datetime.now(timezone.utc)
    provider = MagicMock()
    provider.provider_name = "sportscore"
    svc = _wired_service(provider)

    live_15_2 = _ind_sl_match(runs=200, wickets=4, overs="15.2", fetched_at=now)
    sc_15_3 = _scorecard(overs="15.3", runs=200, dismissed=4, bowler_wickets=4, fetched_at=now)
    svc._matches_by_id[live_15_2.id] = live_15_2
    svc._scorecards_by_id[live_15_2.id] = sc_15_3
    svc._scorecard_progress_by_id[live_15_2.id] = (1, 93, 200)

    assert svc.is_scorecard_ahead_of_live(live_15_2.id) is True
    assert svc.is_scorecard_behind_live(live_15_2.id) is False

    # Once live score advances to 15.3, scorecard is aligned.
    svc._matches_by_id[live_15_2.id] = _ind_sl_match(runs=200, wickets=4, overs="15.3", fetched_at=now)
    assert svc.is_scorecard_ahead_of_live(live_15_2.id) is False

    # Same balls/runs but wicket advanced on live score (4 -> 5) marks scorecard behind.
    svc._matches_by_id[live_15_2.id] = _ind_sl_match(runs=200, wickets=5, overs="15.3", fetched_at=now)
    assert svc.is_scorecard_behind_live(live_15_2.id) is True

    # Completed match never flags scorecard_ahead_of_live.
    svc._matches_by_id[live_15_2.id] = _ind_sl_match(
        runs=200,
        wickets=4,
        overs="15.2",
        status="completed",
        fetched_at=now,
    )
    assert svc.is_scorecard_ahead_of_live(live_15_2.id) is False

    # Innings transition: 2nd innings in scorecard while live summary still lists 1 innings -> ahead.
    svc._matches_by_id[live_15_2.id] = _ind_sl_match(runs=200, wickets=4, overs="20", fetched_at=now)
    svc._scorecards_by_id[live_15_2.id] = _scorecard(
        overs="20",
        runs=200,
        dismissed=4,
        bowler_wickets=4,
        second_inning=True,
        fetched_at=now,
    )
    assert svc.is_scorecard_ahead_of_live(live_15_2.id) is True


def test_get_scorecard_rejects_regressive_wickets_fewer_innings_and_incomplete_payload() -> None:
    now = datetime.now(timezone.utc)
    older_ts = now - timedelta(seconds=60)
    newer_ts = now

    live_match = _ind_sl_match(
        runs=220,
        wickets=5,
        overs="20",
        scores=(
            ExternalInningsScore("India Inning 1", 200, 5, "20"),
            ExternalInningsScore("Sri Lanka Inning 1", 20, 1, "2"),
        ),
        fetched_at=newer_ts,
    )
    cur_sc = _scorecard(
        overs="20",
        runs=200,
        dismissed=5,
        bowler_wickets=5,
        second_inning=True,
        fetched_at=older_ts,
    )

    provider = MagicMock()
    provider.provider_name = "sportscore"
    provider.attribution = "Powered by SportScore"

    # Case 1: Regressive snapshot dropping back to 1 innings must be rejected.
    regressive_one_inn = _scorecard(
        overs="20",
        runs=200,
        dismissed=5,
        bowler_wickets=5,
        second_inning=False,
        fetched_at=newer_ts,
    )
    provider.fetch_match_scorecard = AsyncMock(
        return_value=ProviderScorecardResponse(scorecard=regressive_one_inn, match=live_match)
    )
    svc = _wired_service(provider)
    svc._matches_by_id[live_match.id] = live_match
    svc._scorecards_by_id[live_match.id] = cur_sc
    svc._scorecard_progress_by_id[live_match.id] = (2, 128, 212)

    kept = asyncio.run(svc.get_scorecard(live_match.id, settings=_settings(), allow_provider_fetch=True))
    assert kept is not None and len(kept.innings) == 2

    # Case 2: Incomplete empty scorecard must preserve existing populated scorecard.
    empty_sc = ExternalMatchScorecard(
        match_id=live_match.id,
        provider="sportscore",
        provider_match_id="india-vs-sri-lanka",
        innings=(),
        fetched_at=newer_ts,
    )
    provider.fetch_match_scorecard = AsyncMock(
        return_value=ProviderScorecardResponse(scorecard=empty_sc, match=live_match)
    )
    kept2 = asyncio.run(svc.get_scorecard(live_match.id, settings=_settings(), allow_provider_fetch=True))
    assert kept2 is not None and len(kept2.innings) == 2


def test_missing_dismissal_text_does_not_cause_false_behind_live() -> None:
    now = datetime.now(timezone.utc)
    provider = MagicMock()
    provider.provider_name = "sportscore"
    svc = _wired_service(provider)

    live_match = _ind_sl_match(runs=200, wickets=4, overs="15.2", fetched_at=now)
    sc_with_missing_dismissal = ExternalMatchScorecard(
        match_id=live_match.id,
        provider="sportscore",
        provider_match_id="india-vs-sri-lanka",
        innings=(
            ExternalScorecardInnings(
                inning="India Inning 1",
                batting=(
                    ExternalBattingEntry("Batter 1", "b Bowler", 40, 20, 4, 2, 200.0),
                    ExternalBattingEntry("Batter 2", "b Bowler", 40, 20, 4, 2, 200.0),
                    ExternalBattingEntry("Batter 3", "b Bowler", 40, 20, 4, 2, 200.0),
                    ExternalBattingEntry("Batter 4", None, 40, 20, 4, 2, 200.0),  # omitted dismissal text
                    ExternalBattingEntry("Batter 5", "not out", 40, 12, 4, 2, 333.3),
                ),
                bowling=(
                    ExternalBowlingEntry("Bowler A", "15.2", 0, 200, 4, 13.0),
                ),
                extras_total=0,
                extras_detail=None,
                total_summary="200 (15.2 ov)",
                fall_of_wickets=(),
            ),
        ),
        fetched_at=now,
    )
    svc._matches_by_id[live_match.id] = live_match
    svc._scorecards_by_id[live_match.id] = sc_with_missing_dismissal
    svc._scorecard_progress_by_id[live_match.id] = (1, 92, 200)

    assert svc.is_scorecard_behind_live(live_match.id) is False


def test_stale_skipped_merges_newer_db_match_read_only_without_dirtying(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    older_ts = now - timedelta(seconds=30)

    mem_match = _ind_sl_match(runs=200, wickets=4, overs="15.2", fetched_at=older_ts)
    db_newer_match = _ind_sl_match(runs=204, wickets=5, overs="15.4", fetched_at=now)
    fetched_sc = _scorecard(overs="15.3", runs=201, dismissed=4, bowler_wickets=4, fetched_at=older_ts)
    auth_sc = _scorecard(overs="15.4", runs=204, dismissed=5, bowler_wickets=5, fetched_at=now)

    @contextmanager
    def _fake_session():
        yield MagicMock()

    bundle_calls = 0
    load_calls = 0
    search_calls = 0

    def _fake_bundle(*_a, **_kw):
        nonlocal bundle_calls
        bundle_calls += 1
        return ScorecardBundlePersistResult(status="stale_fence", match_written=0, scorecard_written=False)

    def _fake_load(*_a, **_kw):
        nonlocal load_calls
        load_calls += 1
        return (auth_sc, (1, 94, 204))

    def _fake_search(*_a, **_kw):
        nonlocal search_calls
        search_calls += 1
        return [db_newer_match]

    provider = MagicMock()
    provider.provider_name = "sportscore"
    provider.attribution = "Powered by SportScore"
    provider.fetch_match_scorecard = AsyncMock(
        return_value=ProviderScorecardResponse(scorecard=fetched_sc, match=mem_match)
    )

    svc = _wired_service(provider)
    svc._db_persistence_state = "database"
    svc._db_persistence_enabled = True
    svc._persistence_mode = "database"
    svc._matches_by_id[mem_match.id] = mem_match
    svc._allocate_scorecard_fence_sync = MagicMock(return_value=("ok", 10))  # type: ignore[method-assign]
    svc._load_scorecard_from_db_sync = MagicMock(return_value=None)  # type: ignore[method-assign]
    svc._load_scorecard_state_from_db_sync = MagicMock(return_value=("absent", None))  # type: ignore[method-assign]

    monkeypatch.setattr(sync_module.database_manager, "create_session", _fake_session)
    monkeypatch.setattr(sync_module, "persist_external_scorecard_bundle", _fake_bundle)
    monkeypatch.setattr(sync_module, "load_external_scorecard_by_match_id", _fake_load)
    monkeypatch.setattr(sync_module, "search_persisted_external_matches", _fake_search)

    result = asyncio.run(svc.get_scorecard(mem_match.id, settings=_settings(), allow_provider_fetch=True))
    assert bundle_calls == 1
    assert load_calls == 1
    assert search_calls == 1
    assert result is auth_sc
    merged = svc._matches_by_id[mem_match.id]
    assert merged.scores[0].runs == 204
    assert merged.scores[0].wickets == 5
    assert merged.scores[0].overs == "15.4"
    assert svc._dirty_match_entries == {}


def test_stale_skipped_never_overwrites_newer_memory_match_with_older_db_row(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    older_ts = now - timedelta(seconds=30)

    mem_newer_match = _ind_sl_match(runs=204, wickets=5, overs="15.4", fetched_at=now)
    db_older_match = _ind_sl_match(runs=190, wickets=4, overs="14.4", fetched_at=older_ts)
    fetched_sc = _scorecard(overs="15.4", runs=204, dismissed=5, bowler_wickets=5, fetched_at=now)
    auth_sc = _scorecard(overs="15.4", runs=204, dismissed=5, bowler_wickets=5, fetched_at=now)

    @contextmanager
    def _fake_session():
        yield MagicMock()

    bundle_calls = 0
    load_calls = 0
    search_calls = 0

    def _fake_bundle(*_a, **_kw):
        nonlocal bundle_calls
        bundle_calls += 1
        return ScorecardBundlePersistResult(status="stale_fence", match_written=0, scorecard_written=False)

    def _fake_load(*_a, **_kw):
        nonlocal load_calls
        load_calls += 1
        return (auth_sc, (1, 94, 204))

    def _fake_search(*_a, **_kw):
        nonlocal search_calls
        search_calls += 1
        return [db_older_match]

    provider = MagicMock()
    provider.provider_name = "sportscore"
    provider.attribution = "Powered by SportScore"
    provider.fetch_match_scorecard = AsyncMock(
        return_value=ProviderScorecardResponse(scorecard=fetched_sc, match=mem_newer_match)
    )

    svc = _wired_service(provider)
    svc._db_persistence_state = "database"
    svc._db_persistence_enabled = True
    svc._persistence_mode = "database"
    svc._matches_by_id[mem_newer_match.id] = mem_newer_match
    svc._allocate_scorecard_fence_sync = MagicMock(return_value=("ok", 10))  # type: ignore[method-assign]
    svc._load_scorecard_from_db_sync = MagicMock(return_value=None)  # type: ignore[method-assign]
    svc._load_scorecard_state_from_db_sync = MagicMock(return_value=("absent", None))  # type: ignore[method-assign]

    monkeypatch.setattr(sync_module.database_manager, "create_session", _fake_session)
    monkeypatch.setattr(sync_module, "persist_external_scorecard_bundle", _fake_bundle)
    monkeypatch.setattr(sync_module, "load_external_scorecard_by_match_id", _fake_load)
    monkeypatch.setattr(sync_module, "search_persisted_external_matches", _fake_search)

    result = asyncio.run(svc.get_scorecard(mem_newer_match.id, settings=_settings(), allow_provider_fetch=True))
    assert bundle_calls == 1
    assert load_calls == 1
    assert search_calls == 1
    assert result is auth_sc
    kept = svc._matches_by_id[mem_newer_match.id]
    assert kept.scores[0].runs == 204
    assert kept.scores[0].wickets == 5
    assert kept.scores[0].overs == "15.4"
    assert svc._dirty_match_entries == {}
