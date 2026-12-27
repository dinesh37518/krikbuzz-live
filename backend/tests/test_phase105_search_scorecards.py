"""Phase 10.5 regression tests: IPL/CSK alias search, directory-only profiles,
empty scorecard negative caching, playerOfTheMatch/partnerships parsing,
Dec 19 India vs Sri Lanka blank-matchType ODI recovery, date-range pagination,
and SL-W vs AUS-W quarantine integrity."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from app.core.config import Settings
from app.services.cricket_data.base import (
    ExternalBattingEntry,
    ExternalMatch,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ProviderQuotaInfo,
    ProviderScorecardResponse,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.normalizer import (
    normalize_cricketdata_cricscore,
    normalize_cricketdata_match,
    normalize_cricketdata_scorecard,
    normalize_format,
)
from app.services.cricket_data.platform_service import (
    get_team_profile,
    global_platform_search,
    list_teams,
)
from app.services.cricket_data.sync_service import CricketDataSyncService


def _cfg(**overrides) -> Settings:
    defaults: dict = {
        "cricket_data_api_key": "cd_p105_fake_key",
        "cricket_sync_enabled": False,
        "simulator_enabled": False,
        "database_url": None,
        "cricket_scorecard_hit_cost": 10,
        "cricket_scorecard_min_remaining_hits": 15,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


class _ScriptedScorecardProvider:
    provider_name = "cricketdata"
    attribution = "Data powered by CricketData.org"

    def __init__(self, responses: list[ProviderScorecardResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[str] = []

    async def fetch_current_matches(self):
        raise AssertionError("No live sync call expected")

    async def fetch_fixtures(self):
        raise AssertionError("No fixture sync call expected")

    async def fetch_match_scorecard(self, provider_match_id: str) -> ProviderScorecardResponse:
        self.calls.append(provider_match_id)
        return self._responses.pop(0)


def _new_service(provider=None) -> CricketDataSyncService:
    prov = provider or _ScriptedScorecardProvider([])
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    return CricketDataSyncService(provider=prov, cache=cache)


def _completed_ind_sl_odi_blank_match_type() -> ExternalMatch:
    m = normalize_cricketdata_cricscore(
        {
            "id": "03a16c03-ea25-4b69-9a95-e99c91961310",
            "dateTimeGMT": "2026-12-19T08:30:00",
            "matchType": "",
            "status": "India won by 9 wkts",
            "ms": "result",
            "t1": "Sri Lanka [SL]",
            "t2": "India [IND]",
            "t1s": "311/5 (50)",
            "t2s": "314/1 (47.2)",
            "series": "Sri Lanka tour of India, 2026",
        },
        fetched_at=datetime.now(timezone.utc),
    )
    assert m is not None
    return m


def _slw_ausw_quarantined() -> ExternalMatch:
    m = normalize_cricketdata_match(
        {
            "id": "be888eef-e0b8-49c5-b0f5-807257e312b7",
            "name": "Sri Lanka Women vs Australia Women, 1st ODI",
            "matchType": "odi",
            "status": "Rain delay - Australia Women opt to bowl",
            "matchStarted": False,
            "matchEnded": False,
            "teams": ["Australia Women", "Sri Lanka Women"],
            "score": [{"r": 92, "w": 5, "o": 21, "inning": "Sri Lanka Women Inning 1"}],
        },
        source_endpoint="currentMatches",
        fetched_at=datetime.now(timezone.utc),
    )
    assert m is not None
    return m


def _valid_match(pid: str, day_iso: str, t1: str, t2: str, fmt: str = "t20", status: str = "result") -> ExternalMatch:
    m = normalize_cricketdata_cricscore(
        {
            "id": pid,
            "dateTimeGMT": f"{day_iso}T13:30:00",
            "matchType": fmt,
            "status": f"{t1} won by 5 wkts" if status == "result" else "Match scheduled",
            "ms": status,
            "t1": t1,
            "t2": t2,
            "t1s": "169/5 (16.3)" if status == "result" else "",
            "t2s": "168/8 (20)" if status == "result" else "",
            "series": "Test Series 2026",
        },
        fetched_at=datetime.now(timezone.utc),
    )
    assert m is not None
    return m


class TestCanonicalFranchiseSearch:
    @pytest.mark.parametrize(
        "query,expected_id,expected_name",
        [
            ("Chennai Super Kings", "chennai-super-kings", "Chennai Super Kings"),
            ("CSK", "chennai-super-kings", "Chennai Super Kings"),
            ("Chennai", "chennai-super-kings", "Chennai Super Kings"),
            ("Chennai Super Kings IPL", "chennai-super-kings", "Chennai Super Kings"),
            ("MI", "mumbai-indians", "Mumbai Indians"),
            ("Mumbai Indians", "mumbai-indians", "Mumbai Indians"),
            ("RCB", "royal-challengers-bengaluru", "Royal Challengers Bengaluru"),
            ("Royal Challengers Bangalore", "royal-challengers-bengaluru", "Royal Challengers Bengaluru"),
            ("KKR", "kolkata-knight-riders", "Kolkata Knight Riders"),
            ("SRH", "sunrisers-hyderabad", "Sunrisers Hyderabad"),
            ("RR", "rajasthan-royals", "Rajasthan Royals"),
            ("DC", "delhi-capitals", "Delhi Capitals"),
            ("Delhi Daredevils", "delhi-capitals", "Delhi Capitals"),
            ("PBKS", "punjab-kings", "Punjab Kings"),
            ("KXIP", "punjab-kings", "Punjab Kings"),
            ("GT", "gujarat-titans", "Gujarat Titans"),
            ("LSG", "lucknow-super-giants", "Lucknow Super Giants"),
        ],
    )
    def test_all_ipl_franchises_and_aliases_resolve_with_zero_matches(
        self, query: str, expected_id: str, expected_name: str
    ) -> None:
        svc = _new_service()
        cfg = _cfg()
        teams = list_teams(svc, q=query, include_directory=True, settings=cfg)
        matched = [t for t in teams if t["id"] == expected_id]
        assert len(matched) == 1, f"Query {query!r} did not resolve {expected_id}: {teams}"
        assert matched[0]["name"] == expected_name
        assert matched[0]["competition"] == "IPL"
        assert matched[0]["directory_only"] is True
        assert matched[0]["match_count"] == 0

    def test_ipl_search_lists_all_ten_franchises(self) -> None:
        svc = _new_service()
        cfg = _cfg()
        teams = list_teams(svc, q="IPL", include_directory=True, settings=cfg)
        ipl_ids = {t["id"] for t in teams if t.get("competition") == "IPL"}
        assert ipl_ids == {
            "chennai-super-kings",
            "mumbai-indians",
            "royal-challengers-bengaluru",
            "kolkata-knight-riders",
            "sunrisers-hyderabad",
            "rajasthan-royals",
            "delhi-capitals",
            "punjab-kings",
            "gujarat-titans",
            "lucknow-super-giants",
        }

    def test_team_profile_returns_honest_directory_only_profile_for_csk_alias(self) -> None:
        svc = _new_service()
        cfg = _cfg()
        for slug in ("chennai-super-kings", "csk"):
            profile = get_team_profile(svc, slug, settings=cfg)
            assert profile is not None
            assert profile["id"] == "chennai-super-kings"
            assert profile["name"] == "Chennai Super Kings"
            assert profile["directory_only"] is True
            assert profile["competition"] == "IPL"
            assert profile["match_count"] == 0
            assert profile["recent_matches"] == []
            assert profile["upcoming_matches"] == []
            assert profile["observed_players"] == []

    def test_default_list_teams_without_query_does_not_inject_directory_rows(self) -> None:
        svc = _new_service()
        cfg = _cfg()
        assert list_teams(svc, settings=cfg) == []

    def test_platform_search_finds_csk_and_bbl_teams_honestly(self) -> None:
        svc = _new_service()
        cfg = _cfg()
        svc._upsert_matches([_valid_match("bbl-1", "2026-12-23", "Sydney Thunder [SYT]", "Adelaide Strikers [ADS]")])
        res = global_platform_search(svc, q="CSK", settings=cfg)
        assert res["matches_total"] == 0
        assert any(t["id"] == "chennai-super-kings" for t in res["teams"])
        bbl = global_platform_search(svc, q="Sydney Thunder", settings=cfg)
        assert bbl["matches_total"] == 1
        assert any(t["id"] == "sydney-thunder" for t in bbl["teams"])


class TestIndiaSriLankaOdiRecoveryAndDateRange:
    def test_format_synonyms_and_50_over_completed_odi_recovery(self) -> None:
        assert normalize_format("wodi") == "ODI"
        assert normalize_format("one-day") == "ODI"
        assert normalize_format("wt20i") == "T20"
        assert normalize_format("first class") == "TEST"

        recovered = _completed_ind_sl_odi_blank_match_type()
        assert recovered.id == "cricketdata:03a16c03-ea25-4b69-9a95-e99c91961310"
        assert recovered.match_format == "ODI"
        assert recovered.match_status == "completed"
        assert recovered.raw_status.get("format_inferred_from_50_overs") is True

    def test_date_from_date_to_filtering_and_pagination_without_duplicates(self) -> None:
        svc = _new_service()
        cfg = _cfg()
        svc._upsert_matches(
            [
                _completed_ind_sl_odi_blank_match_type(),
                _valid_match("m-dec-22", "2026-12-22", "India [IND]", "Sri Lanka [SL]", "t20"),
                _valid_match("m-dec-15", "2026-12-15", "Australia [AUS]", "England [ENG]", "odi"),
                _slw_ausw_quarantined(),
            ]
        )
        # Filtering by ODI over Dec 18..Dec 20 finds the recovered Dec 19 India vs Sri Lanka ODI
        rows, total, _ = svc.query_matches(
            match_format="ODI",
            date_from="2026-12-18",
            date_to="2026-12-20",
            settings=cfg,
        )
        assert total == 1
        assert [r.id for r in rows] == ["cricketdata:03a16c03-ea25-4b69-9a95-e99c91961310"]

        # Quarantine isolation remains strictly enforced across date ranges
        p1, t_all, _ = svc.query_matches(date_from="2026-12-01", date_to="2026-12-31", page=1, page_size=2, settings=cfg)
        p2, _, _ = svc.query_matches(date_from="2026-12-01", date_to="2026-12-31", page=2, page_size=2, settings=cfg)
        assert t_all == 3
        ids = [m.id for m in p1 + p2]
        assert len(ids) == len(set(ids)) == 3
        assert "cricketdata:be888eef-e0b8-49c5-b0f5-807257e312b7" not in ids


class TestScorecardCachingAndMetadata:
    def test_normalizes_player_of_the_match_and_partnerships_when_supplied(self) -> None:
        sc, _match = normalize_cricketdata_scorecard(
            {
                "id": "sc-1",
                "tossWinner": "India",
                "tossChoice": "bat",
                "status": "India won by 9 wkts",
                "playerOfTheMatch": "V. Kohli",
                "partnerships": [{"summary": "1st wkt: 112 (86)"}],
                "scorecard": [
                    {
                        "inning": "India Inning 1",
                        "batting": [{"batsman": {"name": "V. Kohli", "id": "p1"}, "r": 142, "b": 118, "4s": 14, "6s": 3, "sr": 120.3, "dismissal-text": "not out"}],
                        "bowling": [],
                    }
                ],
            },
            fallback_match_id="sc-1",
        )
        assert sc.player_of_the_match == "V. Kohli"
        assert sc.partnerships == ("1st wkt: 112 (86)",)

    def test_empty_scorecard_uses_short_negative_cache_not_24h_and_populated_caches_86400s(self) -> None:
        async def run() -> None:
            match = _completed_ind_sl_odi_blank_match_type()
            empty_sc = ExternalMatchScorecard(
                match_id=match.id,
                provider="cricketdata",
                provider_match_id=match.provider_match_id,
                innings=(),
            )
            full_sc = ExternalMatchScorecard(
                match_id=match.id,
                provider="cricketdata",
                provider_match_id=match.provider_match_id,
                innings=(
                    ExternalScorecardInnings(
                        inning="India Inning 1",
                        batting=(ExternalBattingEntry(player_name="V. Kohli", runs=100, balls=90),),
                    ),
                ),
                player_of_the_match="V. Kohli",
            )
            provider = _ScriptedScorecardProvider(
                [
                    ProviderScorecardResponse(scorecard=empty_sc, quota=ProviderQuotaInfo(hits_today=20, hits_limit=100)),
                    ProviderScorecardResponse(scorecard=full_sc, quota=ProviderQuotaInfo(hits_today=30, hits_limit=100)),
                ]
            )
            svc = _new_service(provider)
            svc._upsert_matches([match])
            cfg = _cfg()

            # 1st call returns empty -> stored ONLY under short 300s empty-cache, NOT 86400s scorecard key!
            res1 = await svc.get_scorecard(match.id, settings=cfg)
            assert res1 is not None and res1.innings == ()
            assert await svc._cache.get_json(f"scorecard:{match.provider_match_id}") is None
            assert match.id not in svc._scorecards_by_id
            assert await svc._cache.get_json(f"scorecard-empty:{match.provider_match_id}") is not None
            assert len(provider.calls) == 1

            # Concurrent call during short negative cache does NOT re-hit provider
            res_neg = await svc.get_scorecard(match.id, settings=cfg)
            assert res_neg is not None and res_neg.innings == ()
            assert len(provider.calls) == 1

            # Expire short negative cache -> retry fetches full scorecard and caches it properly
            svc._cache._memory.pop(f"krikbuzz:cricket-cache:scorecard-empty:{match.provider_match_id}", None)
            res2, res3 = await asyncio.gather(
                svc.get_scorecard(match.id, settings=cfg),
                svc.get_scorecard(match.id, settings=cfg),
            )
            assert res2 is not None and res3 is not None
            assert res2.player_of_the_match == "V. Kohli"
            assert len(provider.calls) == 2
            assert await svc._cache.get_json(f"scorecard:{match.provider_match_id}") is not None

        asyncio.run(run())
