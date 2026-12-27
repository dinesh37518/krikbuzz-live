"""Deterministic unit and integration tests for the SportScore provider adapter.

All fixtures mirror real JSON shapes observed from https://sportscore.com/api/v1/
without touching the live network, Redis, or PostgreSQL.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import AsyncMock, MagicMock

import httpx

from app.core.config import Settings
from app.services.cricket_data.base import (
    CricketDataNotFoundError,
    CricketDataRateLimitError,
    CricketDataTimeoutError,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.coordinator import LeaderLease
from app.services.cricket_data.sportscore_client import SportScoreClient
from app.services.cricket_data.sportscore_normalizer import (
    SPORTSCORE_ATTRIBUTION,
    extract_sportscore_slug,
    normalize_sportscore_match,
    normalize_sportscore_scorecard,
    parse_sportscore_overs_to_balls,
)
from app.services.cricket_data.sync_service import (
    CricketDataSyncService,
    build_cricket_provider,
)

LIVE_FIXTURE = {
    "sport": "cricket",
    "date": "2026-12-27",
    "count": 2,
    "matches": [
        {
            "home": "Australia",
            "away": "New Zealand",
            "home_logo": "https://img.thesports.com/v2/team/aus.png",
            "away_logo": "https://img.thesports.com/v2/team/nz.png",
            "home_score": "228/10",
            "away_score": "98/2",
            "status": "live",
            "status_text": "1st innings (away)",
            "coverage_mlive": True,
            "live_minute": None,
            "time": "2026-12-25T23:30:00+00:00",
            "competition": "Test Series Australia vs New Zealand",
            "url": "/cricket/match/australia-vs-new-zealand/",
            "home_slug": "australia",
            "away_slug": "new-zealand",
            "country": "",
            "home_innings": [{"runs": 228, "wickets": 10, "overs": "75.4", "super_over": False}],
            "away_innings": [{"runs": 98, "wickets": 2, "overs": "39.4", "super_over": False}],
            "result_text": "",
            "winner": "",
        },
        {
            "home": "Tripura",
            "away": "Bengal",
            "home_logo": "https://img.thesports.com/v2/team/tri.png",
            "away_logo": "http://insecure.example/ben.png",
            "home_score": "190/6",
            "away_score": "0/0",
            "status": "live",
            "status_text": "1st innings (home)",
            "coverage_mlive": False,
            "time": "2026-12-27T03:15:00+00:00",
            "competition": "Vijay Hazare Trophy",
            "url": "/cricket/match/tripura-vs-bengal/",
            "country": "India",
            "home_innings": [{"runs": 190, "wickets": 6, "overs": "44.2", "super_over": False}],
            "away_innings": [{"runs": 0, "wickets": 0, "overs": "0", "super_over": False}],
            "result_text": "",
            "winner": "",
        },
    ],
}

MATCH_DETAIL_WITH_SCORECARD = {
    "sport": "cricket",
    "updated": "2026-12-27T06:35:17.322414+00:00",
    "match": {
        **LIVE_FIXTURE["matches"][0],
        "id": "dn1m1kcg891xqoe",
        "venue": "Melbourne Cricket Ground (MCG)",
        "venue_city": "Melbourne",
        "scorecard": {
            "innings": [
                {
                    "inning": 1,
                    "batting_runs": 228,
                    "batting_balls": 457,
                    "extras": 21,
                    "batting": [
                        {
                            "name": "Travis Michael Head",
                            "runs": 48,
                            "balls": 68,
                            "fours": 5,
                            "sixes": 0,
                            "sr": "70.59",
                            "out": True,
                            "dismissal": "c Tom Latham b Kyle Jamieson",
                        }
                    ],
                    "bowling": [
                        {
                            "name": "Unknown",
                            "overs": 17,
                            "maidens": 1,
                            "runs": 60,
                            "wickets": 2,
                            "econ": "3.53",
                        }
                    ],
                },
                {
                    "inning": 2,
                    "batting_runs": 98,
                    "batting_balls": 238,
                    "extras": 0,
                    "batting": [
                        {
                            "name": "Tom Latham",
                            "runs": 29,
                            "balls": 77,
                            "fours": 3,
                            "sixes": 0,
                            "sr": "37.66",
                            "out": True,
                            "dismissal": "c Alex Carey b Josh Hazlewood",
                        }
                    ],
                    "bowling": [
                        {
                            "name": "Josh Hazlewood",
                            "overs": 9,
                            "maidens": 1,
                            "runs": 29,
                            "wickets": 1,
                            "econ": "3.22",
                        }
                    ],
                },
            ]
        },
    },
}

FINISHED_WITH_COMMENTARY = {
    "sport": "cricket",
    "updated": "2026-12-27T06:35:20.346248+00:00",
    "match": {
        "home": "Central Stags",
        "away": "Wellington Firebirds",
        "status": "finished",
        "status_text": "Finished",
        "time": "2026-12-27T02:45:00+00:00",
        "competition": "Super Smash",
        "url": "/cricket/match/wellington-firebirds-vs-central-stags/",
        "country": "New Zealand",
        "home_innings": [{"runs": 194, "wickets": 6, "overs": "20", "super_over": False}],
        "away_innings": [{"runs": 67, "wickets": 10, "overs": "12.4", "super_over": False}],
        "result_text": "Central Stags won by 127 runs",
        "winner": "home",
        "cricket_commentary": {
            "innings": [
                {
                    "inning": 1,
                    "team": "home",
                    "overs": [
                        {
                            "over": 1,
                            "runs": 5,
                            "balls": [
                                {"ball": 1, "runs": 1, "extra": ""},
                                {"ball": 2, "runs": 4, "extra": "LB"},
                                {"ball": 3, "runs": 0, "extra": ""},
                            ],
                        }
                    ],
                }
            ]
        },
    },
}


def test_slug_and_strict_legal_ball_overs_parsing() -> None:
    assert extract_sportscore_slug("/cricket/match/australia-vs-new-zealand/") == "australia-vs-new-zealand"
    assert extract_sportscore_slug("../etc/passwd") is None
    assert parse_sportscore_overs_to_balls("39.4") == 238
    assert parse_sportscore_overs_to_balls(17) == 102
    assert parse_sportscore_overs_to_balls("49.6") == 300
    assert parse_sportscore_overs_to_balls("10.9") is None
    assert parse_sportscore_overs_to_balls("-1.2") is None


def test_normalize_live_scores_logos_and_unstarted_away_zero() -> None:
    aus_nz = normalize_sportscore_match(LIVE_FIXTURE["matches"][0])
    assert aus_nz is not None
    assert aus_nz.id == "sportscore:australia-vs-new-zealand"
    assert aus_nz.match_status == "live"
    assert aus_nz.match_format == "TEST"
    assert aus_nz.category == "international"
    assert aus_nz.provider_updated_at is None
    assert len(aus_nz.scores) == 2

    tripura = normalize_sportscore_match(LIVE_FIXTURE["matches"][1])
    assert tripura is not None
    assert tripura.match_format == "OTHER"
    assert tripura.category == "domestic"
    assert tripura.away_team.logo_url is None  # insecure http logo stripped
    assert len(tripura.scores) == 1  # unstarted away 0/0 skipped for 1st innings (home)


def test_normalize_scorecard_and_structured_commentary_without_fabrication() -> None:
    sc, match = normalize_sportscore_scorecard(
        MATCH_DETAIL_WITH_SCORECARD,
        fallback_slug="australia-vs-new-zealand",
    )
    assert match is not None
    assert match.provider_updated_at is not None
    assert match.raw_status["provider_internal_id"] == "dn1m1kcg891xqoe"
    assert match.venue == "Melbourne Cricket Ground (MCG)"
    assert sc.innings[0].inning == "Australia Inning 1"
    assert sc.innings[0].batting[0].sixes == 0
    assert sc.innings[0].batting[0].provider_player_id is None
    assert sc.innings[0].bowling[0].wides is None
    assert sc.innings[0].bowling[0].no_balls is None
    assert sc.innings[1].extras_total == 0
    assert sc.innings[1].inning == "New Zealand Inning 1"
    assert sc.ball_by_ball_available is False
    assert sc.toss_info is None and sc.player_of_the_match is None

    fin_sc, fin_m = normalize_sportscore_scorecard(
        FINISHED_WITH_COMMENTARY,
        fallback_slug="wellington-firebirds-vs-central-stags",
    )
    assert fin_m is not None
    assert fin_m.match_status == "completed"
    assert fin_m.winner == "Central Stags"
    assert fin_sc.innings == ()  # absent scorecard never fabricated
    assert fin_sc.ball_by_ball_available is True
    assert fin_sc.ball_by_ball == (
        "Central Stags · 0.1 ov · 1 run",
        "Central Stags · 0.2 ov · 4 runs (LB)",
        "Central Stags · 0.3 ov · 0 runs",
    )


def test_sportscore_client_user_agent_endpoints_and_error_mapping() -> None:
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if request.url.path == "/api/v1/cricket/live/":
            return httpx.Response(200, json=LIVE_FIXTURE)
        if request.url.path == "/api/v1/fixtures/":
            return httpx.Response(200, json=LIVE_FIXTURE)
        if request.url.path == "/api/v1/match/":
            slug = request.url.params.get("slug")
            if slug == "missing-match":
                return httpx.Response(404, json={"detail": "not found"})
            if slug == "rate-limited":
                return httpx.Response(429, headers={"Retry-After": "45"})
            return httpx.Response(200, json=MATCH_DETAIL_WITH_SCORECARD)
        if request.url.path == "/api/v1/search/":
            return httpx.Response(
                200,
                json={"sport": "cricket", "query": "india", "teams": [{"name": "India"}], "competitions": []},
            )
        raise httpx.ReadTimeout("timeout")

    client = SportScoreClient(transport=httpx.MockTransport(handler), max_retries=0)
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore", cricket_sync_enabled=True)

    async def run() -> None:
        live = await client.fetch_current_matches(settings=cfg)
        assert len(live.matches) == 2
        assert live.quota.hits_today is None and live.quota.hits_limit is None

        fx = await client.fetch_fixtures(settings=cfg, date_iso="2026-12-27")
        assert len(fx.matches) == 2

        sc = await client.fetch_match_scorecard("australia-vs-new-zealand", settings=cfg)
        assert len(sc.scorecard.innings) == 2

        sr = await client.search("india", settings=cfg)
        assert sr["teams"][0]["name"] == "India"

        try:
            await client.fetch_match_scorecard("missing-match", settings=cfg)
            raise AssertionError("Expected CricketDataNotFoundError")
        except CricketDataNotFoundError:
            pass

        try:
            await client.fetch_match_scorecard("rate-limited", settings=cfg)
            raise AssertionError("Expected CricketDataRateLimitError")
        except CricketDataRateLimitError as exc:
            assert exc.retry_after_seconds == 45.0

    asyncio.run(run())
    assert all(req.headers.get("User-Agent") == "KrikbuzzLive/1.0" for req in seen_requests)


def test_provider_selection_default_cricketdata_and_sportscore_no_key_sync() -> None:
    default_cfg = Settings(_env_file=None, cricket_data_api_key=None)
    assert build_cricket_provider(default_cfg).provider_name == "cricketdata"

    ss_cfg = Settings(_env_file=None, cricket_data_provider="sportscore", cricket_data_api_key=None)
    assert build_cricket_provider(ss_cfg).provider_name == "sportscore"
    assert build_cricket_provider(ss_cfg).attribution == SPORTSCORE_ATTRIBUTION

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/cricket/live/":
            return httpx.Response(200, json=LIVE_FIXTURE)
        return httpx.Response(200, json=MATCH_DETAIL_WITH_SCORECARD)

    ss_client = SportScoreClient(transport=httpx.MockTransport(handler), max_retries=0)
    rm = MagicMock(is_connected=True, client=None)
    rm.ensure_connected = AsyncMock(return_value=True)
    svc = CricketDataSyncService(provider=ss_client, cache=CricketDataCacheService(redis_mgr=rm))
    lease = LeaderLease(owner_token="ss-1", fencing_token=1)
    svc._coordinator.ensure_connected = AsyncMock(return_value=True)
    svc._coordinator.renew_leader = AsyncMock(return_value=True)
    svc._coordinator._lease = lease
    svc._coordinator.update_schedule = AsyncMock(return_value=True)

    # Configured without any API key; live interval respects >=60s cache.
    assert svc._is_configured(ss_cfg) is True
    assert svc.compute_next_live_interval_seconds(ss_cfg) == 300  # idle before first live sync

    synced = asyncio.run(svc.sync_live(settings=ss_cfg, require_leader=True))
    assert synced == 2
    assert svc.has_active_live_matches() is True
    assert svc.compute_next_live_interval_seconds(ss_cfg) == 60
    status = svc.get_status(ss_cfg)
    assert status.provider == "sportscore"
    assert status.attribution == "Powered by SportScore"
    assert status.hits_today is None and status.hits_limit is None

    # Day 1 -> Day 4: old match retired from active polling/scorecard once newer sync omits it.
    svc._last_live_sync_at = datetime.now(timezone.utc) + timedelta(days=3)
    assert svc.has_active_live_matches() is False


def test_cross_provider_deduplication_is_safe_and_non_destructive() -> None:
    from dataclasses import replace

    from app.services.cricket_data.base import ExternalInningsScore, ExternalMatch, ExternalTeam
    from app.services.cricket_data.sync_service import deduplicate_cross_provider_matches

    base_dt = datetime(2026, 12, 26, 11, 30, tzinfo=timezone.utc)

    def _m(
        mid: str,
        prov: str,
        h: str,
        a: str,
        *,
        dt: datetime | None = base_dt,
        tournament: str = "New Zealand tour of Australia, 2026-27",
        fmt: str = "TEST",
        cat: str = "international",
        womens: bool = False,
        scores: tuple[ExternalInningsScore, ...] = (ExternalInningsScore("Australia Inning 1", 228, 10, "75.4"),),
        stale: bool = False,
    ) -> ExternalMatch:
        return ExternalMatch(
            id=f"{prov}:{mid}",
            provider=prov,
            provider_match_id=mid,
            name=f"{h} vs {a}",
            match_status="live",
            status_text="In progress",
            match_format=fmt,
            category=cat,
            is_womens=womens,
            tournament_name=tournament,
            country=None,
            venue=None,
            scheduled_at=dt,
            home_team=ExternalTeam(h),
            away_team=ExternalTeam(a),
            scores=scores,
            last_provider_fetch_at=base_dt,
            last_successful_sync_at=base_dt,
            is_stale=stale,
            status_confidence="verified",
            status_reason="verified",
            raw_status={},
        )

    # AUS vs NZ: 12h timestamp offset, matching 228/10 -> collapses cleanly, preferred provider wins.
    cd_aus = _m("cd-aus", "cricketdata", "Australia", "New Zealand", dt=base_dt)
    ss_aus = _m(
        "australia-vs-new-zealand",
        "sportscore",
        "Australia",
        "New Zealand",
        dt=base_dt - timedelta(hours=12),
        tournament="Test Series Australia vs New Zealand",
        scores=(
            ExternalInningsScore("Australia Inning 1", 228, 10, "75.4"),
            ExternalInningsScore("New Zealand Inning 1", 98, 2, "39.4"),
        ),
    )
    ss_pref = deduplicate_cross_provider_matches([cd_aus, ss_aus], preferred_provider="sportscore")
    assert [m.id for m in ss_pref] == [ss_aus.id]
    cd_pref = deduplicate_cross_provider_matches([cd_aus, ss_aus], preferred_provider="cricketdata")
    assert [m.id for m in cd_pref] == [cd_aus.id]

    # ENG vs SA: reversed home/away, exact kickoff -> collapses to active provider.
    cd_eng = _m("cd-eng", "cricketdata", "England", "South Africa", tournament="England tour of SA")
    ss_eng = _m("england-vs-south-africa", "sportscore", "South Africa", "England", tournament="Test Series SA vs ENG")
    assert len(deduplicate_cross_provider_matches([cd_eng, ss_eng], preferred_provider="sportscore")) == 1

    # Negative guards: NEVER merge ambiguous or divergent pairs.
    # 1. Missing scheduled_at
    assert len(deduplicate_cross_provider_matches([cd_aus, replace(ss_aus, scheduled_at=None)], preferred_provider="sportscore")) == 2
    # 2. >18h apart (e.g. consecutive matches in same series)
    assert len(deduplicate_cross_provider_matches([cd_aus, replace(ss_aus, scheduled_at=base_dt + timedelta(hours=24))], preferred_provider="sportscore")) == 2
    # 3. Different format (TEST vs T20)
    assert len(deduplicate_cross_provider_matches([cd_aus, replace(ss_aus, match_format="T20")], preferred_provider="sportscore")) == 2
    # 4. Men's vs Women's
    assert len(deduplicate_cross_provider_matches([cd_aus, replace(ss_aus, is_womens=True)], preferred_provider="sportscore")) == 2
    # 5. India vs India A
    cd_ind = _m("cd-ind", "cricketdata", "India", "Australia", fmt="T20")
    ss_ind_a = _m("ss-inda", "sportscore", "India A", "Australia", fmt="T20")
    assert len(deduplicate_cross_provider_matches([cd_ind, ss_ind_a], preferred_provider="sportscore")) == 2
    # 6. Divergent team name ("Auckland" vs "Auckland Aces") stays unmerged rather than guessing aliases.
    cd_akl = _m("cd-akl", "cricketdata", "Auckland", "Northern Districts", fmt="T20", cat="franchise", tournament="Super Smash")
    ss_akl = _m("ss-akl", "sportscore", "Auckland Aces", "Northern Districts", fmt="T20", cat="franchise", tournament="Super Smash")
    assert len(deduplicate_cross_provider_matches([cd_akl, ss_akl], preferred_provider="sportscore")) == 2

    # Non-destructive check: both records stay directly accessible in service cache.
    svc = CricketDataSyncService(provider=MagicMock(provider_name="sportscore", attribution=SPORTSCORE_ATTRIBUTION))
    svc._matches_by_id = {cd_aus.id: cd_aus, ss_aus.id: ss_aus}
    listed, total, _ = svc.query_matches(status="live", now=base_dt)
    assert total == 1 and listed[0].id == ss_aus.id
    assert svc.get_match(cd_aus.id) is not None and svc.get_match(ss_aus.id) is not None


def test_sportscore_never_reports_paused_quota_and_ignores_cricketdata_schedule() -> None:
    from app.services.cricket_data.coordinator import SharedScheduleSnapshot

    ss_cfg = Settings(
        _env_file=None,
        cricket_data_provider="sportscore",
        cricket_sync_enabled=True,
        cricket_live_refresh_interval_seconds=60,
    )
    rm = MagicMock(is_connected=True, client=None)
    rm.ensure_connected = AsyncMock(return_value=True)
    svc = CricketDataSyncService(
        provider=SportScoreClient(max_retries=0),
        cache=CricketDataCacheService(redis_mgr=rm),
    )
    svc._coordinator._lease = LeaderLease(owner_token="ss-1", fencing_token=1)
    svc._sync_quota_key_scope(ss_cfg)
    svc._task = MagicMock()
    svc._task.done = MagicMock(return_value=False)
    svc._next_live_refresh_at = datetime.now(timezone.utc) + timedelta(seconds=60)

    # Even with hits_today=None, hits_limit=None, SportScore must NEVER report paused_quota.
    status = svc.get_status(ss_cfg)
    assert status.hits_today is None and status.hits_limit is None
    assert status.scheduler_state == "running"
    diag = svc.get_diagnostics(ss_cfg)
    assert diag["scheduler_state"] == "waiting"
    assert diag["refresh_skip_reason"] == "awaiting_next_scheduled_interval"

    # HTTP 429 cooldown still honestly reports backing_off / provider_cooldown.
    svc._cache.set_cooldown(120.0)
    assert svc.get_status(ss_cfg).scheduler_state == "backing_off"
    assert svc.get_diagnostics(ss_cfg)["refresh_skip_reason"] == "provider_cooldown"

    # CricketData's shared schedule must NEVER bleed into SportScore.
    cd_sched = SharedScheduleSnapshot(
        last_live_sync_at="2026-12-27T06:27:42Z",
        last_fixture_sync_at="2026-12-27T05:50:56Z",
        last_completed_sync_at="2026-12-27T06:27:42Z",
        last_attempted_fetch_at="2026-12-27T06:27:38Z",
        next_live_refresh_at="2026-12-27T06:28:42Z",
        next_fixture_refresh_at=None,
        scheduler_state="running",
        error_category="rate_limited",
        quota_key_scope="04bcf42feb883354",
    )
    svc._merge_shared_schedule(cd_sched)
    assert svc._last_fixture_sync_at is None
    assert svc._error_category is None

    # Same-provider ("sportscore") schedule merges cleanly.
    ss_sched = SharedScheduleSnapshot(
        last_live_sync_at="2026-12-27T06:45:58Z",
        last_fixture_sync_at="2026-12-27T06:46:00Z",
        last_completed_sync_at="2026-12-27T06:45:58Z",
        last_attempted_fetch_at="2026-12-27T06:45:57Z",
        next_live_refresh_at="2026-12-27T06:46:58Z",
        next_fixture_refresh_at=None,
        scheduler_state="running",
        error_category=None,
        quota_key_scope="sportscore",
    )
    svc._merge_shared_schedule(ss_sched)
    assert svc._last_fixture_sync_at is not None


def test_sportscore_auto_scorecard_pacing_isolation_and_priority() -> None:
    from app.services.cricket_data.base import (
        ExternalBattingEntry,
        ExternalBowlingEntry,
        ExternalInningsScore,
        ExternalMatch,
        ExternalMatchScorecard,
        ExternalScorecardInnings,
        ExternalTeam,
    )
    from app.services.cricket_data.sync_service import (
        _AUTO_SCORECARD_GLOBAL_CACHE_KEY,
        _SPORTSCORE_SCORECARD_DOMESTIC_STALE_PRIORITY_SECONDS,
        _SPORTSCORE_SCORECARD_GLOBAL_CACHE_KEY,
        _SPORTSCORE_SCORECARD_GLOBAL_SPACING_SECONDS,
        _SPORTSCORE_SCORECARD_LIVE_REFRESH_SECONDS,
        _SPORTSCORE_SCORECARD_RETRY_CACHE_PREFIX,
        _SPORTSCORE_SCORECARD_STALE_PRIORITY_SECONDS,
        _SPORTSCORE_SCORECARD_TRANSIENT_RETRY_SECONDS,
        _scorecard_progress_key,
    )

    now_utc = datetime.now(timezone.utc)
    ss_cfg = Settings(
        _env_file=None,
        cricket_data_provider="sportscore",
        cricket_sync_enabled=True,
        cricket_live_refresh_interval_seconds=60,
    )
    redis_store: dict[str, dict] = {
        # CricketData's 900s global cooldown key must NOT throttle SportScore.
        _AUTO_SCORECARD_GLOBAL_CACHE_KEY: {"active": True},
    }
    set_calls: list[tuple[str, int]] = []

    rm = MagicMock(is_connected=True, client=None)
    rm.ensure_connected = AsyncMock(return_value=True)
    cache = CricketDataCacheService(redis_mgr=rm)

    async def fake_get_json(key: str):
        return redis_store.get(key)

    async def fake_set_json(key: str, val: dict, ttl_seconds: int = 60):
        set_calls.append((key, ttl_seconds))
        redis_store[key] = val

    cache.get_json = AsyncMock(side_effect=fake_get_json)
    cache.set_json = AsyncMock(side_effect=fake_set_json)

    svc = CricketDataSyncService(provider=SportScoreClient(max_retries=0), cache=cache)
    lease = LeaderLease(owner_token="ss-lead", fencing_token=1)
    svc._coordinator._lease = lease
    svc._last_live_sync_at = now_utc

    def _mk_match(slug: str, category: str, runs: int, overs: str) -> ExternalMatch:
        return ExternalMatch(
            id=f"sportscore:{slug}",
            provider="sportscore",
            provider_match_id=slug,
            name=slug,
            match_status="live",
            status_text="In progress",
            match_format="TEST" if category == "international" else "OTHER",
            category=category,
            is_womens=False,
            tournament_name="Series",
            country=None,
            venue=None,
            scheduled_at=now_utc - timedelta(hours=3),
            home_team=ExternalTeam("Team A"),
            away_team=ExternalTeam("Team B"),
            scores=(ExternalInningsScore("Team A Inning 1", runs, 3, overs),),
            last_provider_fetch_at=now_utc,
            last_successful_sync_at=now_utc,
            is_stale=False,
            status_confidence="verified",
            status_reason="sportscore_live",
            raw_status={},
        )

    aus_nz = _mk_match("australia-vs-new-zealand", "international", 109, "43.3")
    dom_cached = _mk_match("tripura-vs-bengal", "domestic", 225, "47.4")
    dom_missing = _mk_match("odisha-vs-kerala", "domestic", 203, "40.2")
    svc._matches_by_id = {
        aus_nz.id: aus_nz,
        dom_cached.id: dom_cached,
        dom_missing.id: dom_missing,
    }

    def _mk_sc(m: ExternalMatch, ov: str, fetched: datetime) -> ExternalMatchScorecard:
        return ExternalMatchScorecard(
            match_id=m.id,
            provider="sportscore",
            provider_match_id=m.provider_match_id,
            innings=(
                ExternalScorecardInnings(
                    inning="Team A Inning 1",
                    batting=(ExternalBattingEntry(player_name="Batter", runs=20, balls=30),),
                    bowling=(ExternalBowlingEntry(player_name="Bowler", overs=ov, runs=20, wickets=1),),
                ),
            ),
            fetched_at=fetched,
        )

    # International match lagging >180s jumps ahead of uncached domestic match.
    svc._scorecards_by_id[aus_nz.id] = _mk_sc(
        aus_nz, "41.1", now_utc - timedelta(seconds=_SPORTSCORE_SCORECARD_STALE_PRIORITY_SECONDS + 30)
    )
    svc._scorecard_progress_by_id[aus_nz.id] = _scorecard_progress_key(svc._scorecards_by_id[aus_nz.id], aus_nz)
    svc._scorecards_by_id[dom_cached.id] = _mk_sc(dom_cached, "45.0", now_utc - timedelta(seconds=300))
    svc._scorecard_progress_by_id[dom_cached.id] = _scorecard_progress_key(svc._scorecards_by_id[dom_cached.id], dom_cached)

    chosen = svc._select_auto_scorecard_candidate(100.0, now_utc=now_utc)
    assert chosen is not None and chosen.id == aus_nz.id

    # Once international is caught up, domestic lagging only 300s (<600s) does NOT starve live_missing.
    svc._scorecards_by_id.pop(aus_nz.id)
    svc._matches_by_id.pop(aus_nz.id)
    chosen2 = svc._select_auto_scorecard_candidate(100.0, now_utc=now_utc)
    assert chosen2 is not None and chosen2.id == dom_missing.id

    # Domestic lagging >=600s DOES promote ahead of live_missing.
    svc._scorecards_by_id[dom_cached.id] = _mk_sc(
        dom_cached, "45.0", now_utc - timedelta(seconds=_SPORTSCORE_SCORECARD_DOMESTIC_STALE_PRIORITY_SECONDS + 10)
    )
    chosen3 = svc._select_auto_scorecard_candidate(100.0, now_utc=now_utc)
    assert chosen3 is not None and chosen3.id == dom_cached.id

    # Restore aus_nz and reset dom_cached back to 300s old (<600s) so aus_nz wins cleanly.
    svc._matches_by_id[aus_nz.id] = aus_nz
    svc._scorecards_by_id[aus_nz.id] = _mk_sc(aus_nz, "41.1", now_utc - timedelta(seconds=240))
    svc._scorecard_progress_by_id[aus_nz.id] = _scorecard_progress_key(svc._scorecards_by_id[aus_nz.id], aus_nz)
    svc._scorecards_by_id[dom_cached.id] = _mk_sc(dom_cached, "45.0", now_utc - timedelta(seconds=300))
    svc._scorecard_progress_by_id[dom_cached.id] = _scorecard_progress_key(svc._scorecards_by_id[dom_cached.id], dom_cached)
    svc.get_scorecard = AsyncMock(
        return_value=_mk_sc(aus_nz, "43.2", datetime.now(timezone.utc) + timedelta(seconds=1))
    )
    asyncio.run(svc._maybe_auto_fetch_scorecards(ss_cfg, active_lease=lease, leader_lost=asyncio.Event()))
    assert svc.get_scorecard.await_count == 1
    assert (_SPORTSCORE_SCORECARD_GLOBAL_CACHE_KEY, int(_SPORTSCORE_SCORECARD_GLOBAL_SPACING_SECONDS)) in set_calls
    assert (f"{_SPORTSCORE_SCORECARD_RETRY_CACHE_PREFIX}{aus_nz.provider_match_id}", int(_SPORTSCORE_SCORECARD_LIVE_REFRESH_SECONDS)) in set_calls

    # Transient error uses SportScore's 30s backoff instead of 120s.
    set_calls.clear()
    redis_store.clear()
    svc._auto_scorecard_global_next_monotonic = 0.0
    svc._auto_scorecard_next_attempt_monotonic.clear()
    from app.services.cricket_data.base import CricketDataPersistenceError

    svc.get_scorecard = AsyncMock(side_effect=CricketDataPersistenceError("transient db blip"))
    asyncio.run(svc._maybe_auto_fetch_scorecards(ss_cfg, active_lease=lease, leader_lost=asyncio.Event()))
    assert (_SPORTSCORE_SCORECARD_GLOBAL_CACHE_KEY, int(_SPORTSCORE_SCORECARD_TRANSIENT_RETRY_SECONDS)) in set_calls
    assert (f"{_SPORTSCORE_SCORECARD_RETRY_CACHE_PREFIX}{aus_nz.provider_match_id}", int(_SPORTSCORE_SCORECARD_TRANSIENT_RETRY_SECONDS)) in set_calls


def test_sportscore_scorecard_monotonic_ttl_and_missing_handling() -> None:
    from app.services.cricket_data.base import (
        ExternalBattingEntry,
        ExternalBowlingEntry,
        ExternalInningsScore,
        ExternalMatch,
        ExternalMatchScorecard,
        ExternalScorecardInnings,
        ExternalTeam,
        ProviderQuotaInfo,
        ProviderScorecardResponse,
    )
    from app.services.cricket_data.sync_service import (
        _SPORTSCORE_SCORECARD_CACHE_PREFIX,
        _SPORTSCORE_SCORECARD_CACHE_TTL_SECONDS,
        _SPORTSCORE_SCORECARD_EMPTY_PREFIX,
        _SPORTSCORE_SCORECARD_NOT_FOUND_LIVE_TTL_SECONDS,
        _scorecard_progress_key,
    )

    base_utc = datetime(2026, 12, 27, 6, 46, 0, tzinfo=timezone.utc)
    slug = "australia-vs-new-zealand"
    mid = f"sportscore:{slug}"
    ss_cfg = Settings(_env_file=None, cricket_data_provider="sportscore", cricket_sync_enabled=True)

    live_match = ExternalMatch(
        id=mid,
        provider="sportscore",
        provider_match_id=slug,
        name="Australia vs New Zealand",
        match_status="live",
        status_text="1st innings (away)",
        match_format="TEST",
        category="international",
        is_womens=False,
        tournament_name="Test Series",
        country=None,
        venue=None,
        scheduled_at=base_utc - timedelta(days=1),
        home_team=ExternalTeam("Australia"),
        away_team=ExternalTeam("New Zealand"),
        scores=(
            ExternalInningsScore("Australia Inning 1", 228, 10, "75.4"),
            ExternalInningsScore("New Zealand Inning 1", 109, 3, "43.3"),
        ),
        last_provider_fetch_at=base_utc + timedelta(minutes=9),
        last_successful_sync_at=base_utc + timedelta(minutes=9),
        provider_updated_at=base_utc + timedelta(minutes=9),
        status_confidence="verified",
        status_reason="sportscore_live",
        raw_status={},
    )

    def _sc(nz_ov: str, fetched: datetime, batter_runs: int) -> ExternalMatchScorecard:
        return ExternalMatchScorecard(
            match_id=mid,
            provider="sportscore",
            provider_match_id=slug,
            innings=(
                ExternalScorecardInnings(
                    inning="Australia Inning 1",
                    bowling=(ExternalBowlingEntry(player_name="Bowler A", overs="75.4", runs=228, wickets=10),),
                ),
                ExternalScorecardInnings(
                    inning="New Zealand Inning 1",
                    batting=(ExternalBattingEntry(player_name="Rachin Ravindra", runs=batter_runs, balls=43),),
                    bowling=(ExternalBowlingEntry(player_name="Bowler B", overs=nz_ov, runs=108, wickets=3),),
                ),
            ),
            fetched_at=fetched,
        )

    set_calls: list[tuple[str, int]] = []
    rm = MagicMock(is_connected=True, client=None)
    rm.ensure_connected = AsyncMock(return_value=True)
    cache = CricketDataCacheService(redis_mgr=rm)
    cache.get_json = AsyncMock(return_value=None)
    cache.set_json = AsyncMock(side_effect=lambda k, _v, ttl_seconds=60: set_calls.append((k, ttl_seconds)))

    provider = MagicMock()
    provider.provider_name = "sportscore"
    provider.attribution = SPORTSCORE_ATTRIBUTION

    svc = CricketDataSyncService(provider=provider, cache=cache)
    svc._db_persistence_state = "memory_mode"
    svc._coordinator.ensure_connected = AsyncMock(return_value=True)
    svc._coordinator.acquire_scorecard_lock = AsyncMock(return_value=MagicMock(lock_token="t", fencing_token=1))
    svc._coordinator.renew_scorecard_lock = AsyncMock(return_value=True)
    svc._coordinator.release_scorecard_lock = AsyncMock()
    svc._matches_by_id[mid] = live_match

    # Start with older cached scorecard (41.1 ov < 43.3 ov).
    old_sc = _sc("41.1", base_utc, 18)
    svc._scorecards_by_id[mid] = old_sc
    svc._scorecard_progress_by_id[mid] = _scorecard_progress_key(old_sc, live_match)
    assert svc.is_scorecard_behind_live(mid) is True

    # 1. Newer response (43.2 ov) replaces older (41.1 ov); Redis TTL is 60s (NOT 600s).
    newer_sc = _sc("43.2", base_utc + timedelta(minutes=9), 23)
    provider.fetch_match_scorecard = AsyncMock(
        return_value=ProviderScorecardResponse(
            scorecard=newer_sc,
            match=live_match,
            quota=ProviderQuotaInfo(hits_today=None, hits_limit=None),
        )
    )
    svc._db_persistence_state = "database"
    svc._db_persistence_enabled = True
    svc._allocate_scorecard_fence_sync = MagicMock(return_value=("ok", 20))
    svc._load_scorecard_state_from_db_sync = MagicMock(return_value=("ok", None))
    from app.services.cricket_data.sync_service import ScorecardPersistOutcome

    svc._persist_scorecard_sync = MagicMock(return_value=ScorecardPersistOutcome(status="persisted"))
    got = asyncio.run(svc.get_scorecard(mid, settings=ss_cfg, allow_provider_fetch=True))
    assert got is newer_sc
    assert got.innings[1].batting[0].runs == 23
    assert (f"{_SPORTSCORE_SCORECARD_CACHE_PREFIX}{slug}", _SPORTSCORE_SCORECARD_CACHE_TTL_SECONDS) in set_calls

    # 2. Older response (40.0 ov, newer wall clock) MUST NOT overwrite newer scorecard (43.2 ov).
    stale_sc = _sc("40.0", base_utc + timedelta(minutes=10), 10)
    svc._persist_scorecard_sync.reset_mock()
    provider.fetch_match_scorecard = AsyncMock(
        return_value=ProviderScorecardResponse(
            scorecard=stale_sc,
            match=live_match,
            quota=ProviderQuotaInfo(hits_today=None, hits_limit=None),
        )
    )
    kept = asyncio.run(svc.get_scorecard(mid, settings=ss_cfg, allow_provider_fetch=True))
    assert kept is newer_sc
    svc._persist_scorecard_sync.assert_not_called()

    # 3. Missing (404) response preserves populated scorecard and uses 300s live negative-cache TTL.
    set_calls.clear()
    provider.fetch_match_scorecard = AsyncMock(side_effect=CricketDataNotFoundError("not found"))
    kept_after_404 = asyncio.run(svc.get_scorecard(mid, settings=ss_cfg, allow_provider_fetch=True))
    assert kept_after_404 is newer_sc
    assert svc._consecutive_errors == 0
    assert (f"{_SPORTSCORE_SCORECARD_EMPTY_PREFIX}{slug}", _SPORTSCORE_SCORECARD_NOT_FOUND_LIVE_TTL_SECONDS) in set_calls

    # 4. Caught-up scorecard (43.3 ov == 43.3 ov) clears scorecard_behind_live.
    caught_up_sc = _sc("43.3", base_utc + timedelta(minutes=11), 24)
    svc._scorecards_by_id[mid] = caught_up_sc
    svc._scorecard_progress_by_id[mid] = _scorecard_progress_key(caught_up_sc, live_match)
    assert svc.is_scorecard_behind_live(mid) is False


def test_sportscore_inning_label_resolution_without_guessing() -> None:
    def _payload(
        *,
        home: str,
        away: str,
        home_inns: list[dict],
        away_inns: list[dict],
        sc_innings: list[dict],
        status_text: str = "1st innings (home)",
    ) -> dict:
        return {
            "sport": "cricket",
            "updated": "2026-12-27T06:55:00+00:00",
            "match": {
                "home": home,
                "away": away,
                "status": "live",
                "status_text": status_text,
                "time": "2026-12-27T03:30:00+00:00",
                "competition": "Vijay Hazare Trophy",
                "url": f"/cricket/match/{home.lower()}-vs-{away.lower()}/",
                "home_innings": home_inns,
                "away_innings": away_inns,
                "scorecard": {"innings": sc_innings},
            },
        }

    # Sole started side resolves even when SportScore batting_runs differs transiently from team runs.
    sc_vid, _ = normalize_sportscore_scorecard(
        _payload(
            home="Vidarbha",
            away="Bihar",
            home_inns=[{"runs": 316, "wickets": 6, "overs": "45"}],
            away_inns=[{"runs": 0, "wickets": 0, "overs": "0"}],
            sc_innings=[{"inning": 1, "batting_runs": 321, "batting_balls": 272}],
        ),
        fallback_slug="bihar-vs-vidarbha",
    )
    assert sc_vid.innings[0].inning == "Vidarbha Inning 1"

    sc_assam, _ = normalize_sportscore_scorecard(
        _payload(
            home="Assam",
            away="Pondicherry",
            home_inns=[{"runs": 240, "wickets": 8, "overs": "50"}],
            away_inns=[{"runs": 0, "wickets": 0, "overs": "0"}],
            sc_innings=[{"inning": 1, "batting_runs": 231, "batting_balls": 289}],
        ),
        fallback_slug="pondicherry-vs-assam",
    )
    assert sc_assam.innings[0].inning == "Assam Inning 1"

    # Single scorecard innings with both sides non-zero uses explicit status_text cue.
    sc_cue, _ = normalize_sportscore_scorecard(
        _payload(
            home="Tripura",
            away="Bengal",
            home_inns=[{"runs": 225, "wickets": 8, "overs": "47.4"}],
            away_inns=[{"runs": 12, "wickets": 0, "overs": "2"}],
            sc_innings=[{"inning": 1, "batting_runs": 207, "batting_balls": 276}],
            status_text="1st innings (home)",
        ),
        fallback_slug="tripura-vs-bengal",
    )
    assert sc_cue.innings[0].inning == "Tripura Inning 1"

    # Ambiguous 2-innings scorecard where both teams have batted and totals mismatch stays neutral.
    sc_ambig, _ = normalize_sportscore_scorecard(
        _payload(
            home="Team X",
            away="Team Y",
            home_inns=[{"runs": 210, "wickets": 8, "overs": "50"}],
            away_inns=[{"runs": 150, "wickets": 5, "overs": "32"}],
            sc_innings=[
                {"inning": 1, "batting_runs": 205, "batting_balls": 300},
                {"inning": 2, "batting_runs": 146, "batting_balls": 192},
            ],
            status_text="2nd innings (away)",
        ),
        fallback_slug="team-x-vs-team-y",
    )
    assert [inn.inning for inn in sc_ambig.innings] == ["Inning 1", "Inning 2"]

