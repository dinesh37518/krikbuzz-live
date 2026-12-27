"""Phase 10.6 regression tests: complete individual player scorecards (batting, bowling,
wides/no-balls, provider_player_id, 4-innings Tests, partial/empty/mismatched scorecards,
low-quota preservation of cached scorecards) and strict multi-signal ODI discovery
(blank matchType, rain-reduced ODIs, series-corroborated all-out ODIs, contradictory
t20 on 28-50 over CWC Qualifier Play-off matches, domestic List A / A-team / multi-day guards)."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from app.core.config import Settings
from app.schemas.cricket_data import UnifiedScorecardResponse
from app.services.cricket_data.base import (
    ExternalBattingEntry,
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
from app.services.cricket_data.sync_service import CricketDataSyncService


def _cfg(**overrides) -> Settings:
    defaults: dict = {
        "cricket_data_api_key": "cd_p106_fake_key",
        "cricket_sync_enabled": False,
        "simulator_enabled": False,
        "database_url": None,
        "cricket_scorecard_hit_cost": 10,
        "cricket_scorecard_min_remaining_hits": 15,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


class _ScriptedProvider:
    provider_name = "cricketdata"
    attribution = "Data powered by CricketData.org"

    def __init__(self, responses: list[ProviderScorecardResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[str] = []

    async def fetch_current_matches(self):
        raise AssertionError("Unexpected live call")

    async def fetch_fixtures(self):
        raise AssertionError("Unexpected fixture call")

    async def fetch_match_scorecard(self, pid: str) -> ProviderScorecardResponse:
        self.calls.append(pid)
        return self._responses.pop(0)


def _new_service(provider=None) -> CricketDataSyncService:
    return CricketDataSyncService(
        provider=provider or _ScriptedProvider([]),
        cache=CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None)),
    )


class TestIndividualPlayerScorecards:
    def test_parses_full_t20_and_odi_scorecards_with_player_ids_wides_noballs_fow_and_partnerships(self) -> None:
        sc, match = normalize_cricketdata_scorecard(
            {
                "id": "sc-odi-1",
                "name": "India vs Sri Lanka, 1st ODI",
                "matchType": "odi",
                "status": "India won by 9 wkts",
                "matchStarted": True,
                "matchEnded": True,
                "dateTimeGMT": "2026-12-19T08:30:00",
                "teams": ["India", "Sri Lanka"],
                "playerOfTheMatch": {"name": "Rohit Sharma"},
                "tossWinner": "Sri Lanka",
                "tossChoice": "bat",
                "scorecard": [
                    {
                        "inning": "Sri Lanka Inning 1",
                        "batting": [
                            {
                                "batsman": {"id": "p-sl-1", "name": "Pathum Nissanka"},
                                "dismissal-text": "c Gill b Bumrah",
                                "r": 54,
                                "b": 61,
                                "4s": 6,
                                "6s": 1,
                                "sr": 88.52,
                            },
                            {
                                "batter": {"id": "p-sl-2", "name": "Charith Asalanka"},
                                "dismissalText": "not out",
                                "runs": 88,
                                "balls": 92,
                                "fours": 9,
                                "sixes": 2,
                                "strikeRate": 95.65,
                            },
                        ],
                        "bowling": [
                            {
                                "bowler": {"id": "p-in-1", "name": "Jasprit Bumrah"},
                                "o": 10,
                                "m": 1,
                                "r": 42,
                                "w": 3,
                                "eco": 4.2,
                                "wd": 2,
                                "nb": 1,
                            },
                        ],
                        "extras": {"r": 12, "wd": 7, "nb": 1, "b": 0, "lb": 4, "p": 0},
                        "totals": {"R": 311, "W": 5, "O": 50},
                        "fow": [{"wicket": 1, "score": 98, "over": 19.2, "batsman": {"name": "Pathum Nissanka"}}],
                        "partnerships": [{"wicket": 2, "runs": 112, "balls": 120, "batsman1": "Asalanka", "batsman2": "Mendis"}],
                    }
                ],
            },
            fallback_match_id="sc-odi-1",
        )
        assert match is not None and match.match_format == "ODI"
        assert sc.player_of_the_match == "Rohit Sharma"
        assert len(sc.innings) == 1
        inn = sc.innings[0]
        assert inn.batting[0].player_name == "Pathum Nissanka"
        assert inn.batting[0].provider_player_id == "p-sl-1"
        assert inn.batting[1].player_name == "Charith Asalanka"
        assert inn.batting[1].dismissal == "not out"
        assert inn.batting[1].runs == 88
        assert inn.bowling[0].player_name == "Jasprit Bumrah"
        assert inn.bowling[0].wickets == 3
        assert inn.bowling[0].wides == 2
        assert inn.bowling[0].no_balls == 1
        assert inn.bowling[0].provider_player_id == "p-in-1"
        assert inn.extras_total == 12
        assert inn.extras_detail == "wd 7, nb 1, lb 4"
        assert inn.total_summary == "311/5 (50 ov)"
        assert inn.fall_of_wickets[0].label == "1-98 Pathum Nissanka 19.2 ov"
        assert sc.partnerships == ("Wkt 2: 112 (120) — Asalanka & Mendis",)

        # Verify API response schema preserves provider_player_id, wides, and no_balls.
        from dataclasses import asdict
        resp = UnifiedScorecardResponse(
            source="provider",
            match_id=sc.match_id,
            provider=sc.provider,
            attribution="Data powered by CricketData.org",
            innings=[asdict(i) for i in sc.innings],
            partnerships=list(sc.partnerships),
            player_of_the_match=sc.player_of_the_match,
        )
        assert resp.innings[0].batting[0].provider_player_id == "p-sl-1"
        assert resp.innings[0].bowling[0].wides == 2
        assert resp.innings[0].bowling[0].no_balls == 1
        assert resp.innings[0].bowling[0].provider_player_id == "p-in-1"

    def test_supports_four_innings_test_and_partial_scorecards_without_fabricating(self) -> None:
        raw_inns = [
            {
                "inning": f"Team Inning {n}",
                "batting": [{"batsman": {"name": f"Batter {n}"}, "r": 50 + n, "b": 80, "dismissal-text": "not out"}],
                "bowling": [],
            }
            for n in (1, 2, 3, 4)
        ]
        sc, _ = normalize_cricketdata_scorecard(
            {"id": "test-4inn", "matchType": "test", "scorecard": raw_inns},
            fallback_match_id="test-4inn",
        )
        assert len(sc.innings) == 4
        assert [i.batting[0].runs for i in sc.innings] == [51, 52, 53, 54]
        assert all(i.bowling == () for i in sc.innings)
        assert sc.innings[0].batting[0].fours is None
        assert sc.innings[0].extras_total is None

    def test_cached_populated_scorecard_still_served_when_ttl_expires_under_low_quota(self) -> None:
        async def run() -> None:
            match = normalize_cricketdata_cricscore(
                {
                    "id": "live-low-q",
                    "dateTimeGMT": "2026-12-23T08:15:00",
                    "matchType": "t20",
                    "status": "Match won by 4 wkts",
                    "ms": "result",
                    "t1": "Sydney Thunder [SYT]",
                    "t2": "Adelaide Strikers [ADS]",
                    "t1s": "140/8 (20)",
                    "t2s": "141/6 (18.4)",
                    "series": "Big Bash League 2026-27",
                },
                fetched_at=datetime.now(timezone.utc),
            )
            assert match is not None
            populated = ExternalMatchScorecard(
                match_id=match.id,
                provider="cricketdata",
                provider_match_id=match.provider_match_id,
                innings=(
                    ExternalScorecardInnings(
                        inning="Sydney Thunder Inning 1",
                        batting=(ExternalBattingEntry(player_name="Cameron Bancroft", runs=3, balls=4),),
                    ),
                ),
            )
            provider = _ScriptedProvider(
                [ProviderScorecardResponse(scorecard=populated, quota=ProviderQuotaInfo(hits_today=95, hits_limit=100))]
            )
            svc = _new_service(provider)
            svc._upsert_matches([match])
            cfg = _cfg()

            # Initial load when quota allows (15 remaining check bypassed only before first record_quota).
            first = await svc.get_scorecard(match.id, settings=cfg)
            assert first is not None and first.innings[0].batting[0].player_name == "Cameron Bancroft"
            # Expire cache TTL while hits_today=95/100 (only 5 remaining < 15 guard)!
            svc._cache._memory.pop(f"krikbuzz:cricket-cache:scorecard:{match.provider_match_id}", None)
            after_expiry = await svc.get_scorecard(match.id, settings=cfg)
            assert after_expiry is not None
            assert after_expiry.innings[0].batting[0].player_name == "Cameron Bancroft"
            assert len(provider.calls) == 1

        asyncio.run(run())

    def test_mismatched_provider_scorecard_id_cannot_poison_cache(self) -> None:
        async def run() -> None:
            match = normalize_cricketdata_cricscore(
                {
                    "id": "target-1",
                    "dateTimeGMT": "2026-12-19T08:30:00",
                    "matchType": "odi",
                    "status": "India won by 9 wkts",
                    "ms": "result",
                    "t1": "India [IND]",
                    "t2": "Sri Lanka [SL]",
                    "t1s": "314/1 (47.2)",
                    "t2s": "311/5 (50)",
                    "series": "Sri Lanka tour of India, 2026",
                },
                fetched_at=datetime.now(timezone.utc),
            )
            assert match is not None
            wrong_sc = ExternalMatchScorecard(
                match_id="cricketdata:other-match",
                provider="cricketdata",
                provider_match_id="other-match",
                innings=(
                    ExternalScorecardInnings(
                        inning="Wrong Inning",
                        batting=(ExternalBattingEntry(player_name="Wrong Player", runs=10, balls=5),),
                    ),
                ),
            )
            svc = _new_service(
                _ScriptedProvider(
                    [ProviderScorecardResponse(scorecard=wrong_sc, quota=ProviderQuotaInfo(hits_today=20, hits_limit=100))]
                )
            )
            svc._upsert_matches([match])
            await svc.get_scorecard(match.id, settings=_cfg())
            assert match.id not in svc._scorecards_by_id

        asyncio.run(run())


class TestOdiClassificationAndDiscovery:
    @pytest.mark.parametrize(
        "raw_fmt,cat,expected",
        [
            ("ODI", "international", "ODI"),
            ("One Day International", "international", "ODI"),
            ("one-day", "international", "ODI"),
            ("Men's ODI", "international", "ODI"),
            ("Women's ODI", "international", "ODI"),
            ("WODI", "international", "ODI"),
            ("YODI", "international", "ODI"),
            ("50 Over", "international", "ODI"),
            ("odi", "domestic", "LIST_A"),
            ("list a", "domestic", "LIST_A"),
            ("three-day", "domestic", "TEST"),
            ("wt20i", "international", "T20"),
        ],
    )
    def test_explicit_format_aliases_preserve_domestic_list_a(self, raw_fmt, cat, expected) -> None:
        assert normalize_format(raw_fmt, category=cat) == expected

    def test_recovers_all_dec_16_to_22_odi_patterns_without_false_positives(self) -> None:
        now = datetime.now(timezone.utc)
        raw_items = [
            # 1) Blank matchType completed 50-over men's ODI (IND vs SL Dec 19)
            {
                "id": "03a16c03",
                "dateTimeGMT": "2026-12-19T08:30:00",
                "matchType": "",
                "status": "India won by 9 wkts",
                "ms": "result",
                "t1": "India [IND]",
                "t2": "Sri Lanka [SL]",
                "t1s": "314/1 (47.2)",
                "t2s": "311/5 (50)",
                "series": "Sri Lanka tour of India, 2026",
            },
            # 2) Same tour genuine T20I (must STAY T20!)
            {
                "id": "5c4e90b8",
                "dateTimeGMT": "2026-12-22T13:30:00",
                "matchType": "t20",
                "status": "India won by 5 wkts",
                "ms": "result",
                "t1": "India [IND]",
                "t2": "Sri Lanka [SL]",
                "t1s": "169/5 (16.3)",
                "t2s": "168/8 (20)",
                "series": "Sri Lanka tour of India, 2026",
            },
            # 3) Blank matchType Women's ODI 50-over (PAK-W vs WI-W Dec 17)
            {
                "id": "100100b6",
                "dateTimeGMT": "2026-12-17T18:00:00",
                "matchType": "",
                "status": "West Indies Women won by 39 runs",
                "ms": "result",
                "t1": "Pakistan Women [PAKW]",
                "t2": "West Indies Women [WIW]",
                "t1s": "256/9 (50)",
                "t2s": "295/7 (50)",
                "series": "Pakistan Women tour of West Indies, 2026",
            },
            # 4) Same series all-out <50 overs (PAK-W vs WI-W Dec 20) -> corroborated ODI!
            {
                "id": "e7871499",
                "dateTimeGMT": "2026-12-20T18:00:00",
                "matchType": "",
                "status": "Pakistan Women won by 46 runs",
                "ms": "result",
                "t1": "Pakistan Women [PAKW]",
                "t2": "West Indies Women [WIW]",
                "t1s": "209/10 (46.5)",
                "t2s": "163/10 (37.4)",
                "series": "Pakistan Women tour of West Indies, 2026",
            },
            # 5) Blank matchType rain-reduced Women's ODI (BAN-W vs NZ-W Dec 21)
            {
                "id": "a0d32a1f",
                "dateTimeGMT": "2026-12-21T02:00:00",
                "matchType": "",
                "status": "New Zealand Women won by 7 wkts (46 Overs game due to rain)",
                "ms": "result",
                "t1": "Bangladesh Women [BANW]",
                "t2": "New Zealand Women [NZW]",
                "t1s": "194/9 (46)",
                "t2s": "197/3 (33.5)",
                "series": "Bangladesh Women tour of New Zealand 2026",
            },
            # 6) Contradictory matchType='t20' on 50-over CWC Qualifier Play-off (Dec 17)
            {
                "id": "7dc3948c",
                "dateTimeGMT": "2026-12-17T03:15:00",
                "matchType": "t20",
                "status": "Jersey won by 47 runs",
                "ms": "result",
                "t1": "Canada [CAN]",
                "t2": "Jersey [JER]",
                "t1s": "228/10 (44.2)",
                "t2s": "275/7 (50)",
                "series": "ICC Cricket World Cup Qualifier Play-off 2026",
            },
            # 7) Contradictory matchType='t20' on 28.1-over CWC Qualifier Play-off (Dec 18)
            {
                "id": "93200033",
                "dateTimeGMT": "2026-12-18T03:15:00",
                "matchType": "t20",
                "status": "United Arab Emirates won by 9 wkts",
                "ms": "result",
                "t1": "Uganda [UGA]",
                "t2": "United Arab Emirates [UAE]",
                "t1s": "96/10 (28.1)",
                "t2s": "101/1 (13.3)",
                "series": "ICC Cricket World Cup Qualifier Play-off 2026",
            },
            # 8) Domestic List A (must NOT become ODI!)
            {
                "id": "vht-list-a",
                "dateTimeGMT": "2026-12-19T03:30:00",
                "matchType": "odi",
                "status": "Karnataka won by 5 wkts",
                "ms": "result",
                "t1": "Karnataka [KAR]",
                "t2": "Tamil Nadu [TN]",
                "t1s": "280/5 (48.2)",
                "t2s": "279/7 (50)",
                "series": "Vijay Hazare Trophy Elite 2026-27",
            },
            # 9) A-team match (must NOT become ODI!)
            {
                "id": "a-team-1",
                "dateTimeGMT": "2026-12-19T04:00:00",
                "matchType": "",
                "status": "India A Women won by 8 wkts",
                "ms": "result",
                "t1": "England A Women [ENGAW]",
                "t2": "India A Women [INDAW]",
                "t1s": "107/10 (29.4)",
                "t2s": "40/2 (8.3)",
                "series": "England A Women tour of India 2026",
            },
            # 10) Multi-day Test (>50 overs, blank matchType -> must NOT become ODI!)
            {
                "id": "eng-sa-test",
                "dateTimeGMT": "2026-12-17T08:00:00",
                "matchType": "",
                "status": "England won by 218 runs",
                "ms": "result",
                "t1": "England [ENG]",
                "t2": "South Africa [SA]",
                "t1s": "328/8 (72)",
                "t2s": "332/10 (92.2)",
                "series": "England tour of South Africa, 2026-27",
            },
            # 11) CSA Three-Day domestic (must NOT become ODI!)
            {
                "id": "csa-3d",
                "dateTimeGMT": "2026-12-17T08:00:00",
                "matchType": "",
                "status": "Match drawn",
                "ms": "result",
                "t1": "Border [BOR]",
                "t2": "Eastern Storm [EST]",
                "t1s": "159/10 (58.1)",
                "t2s": "132/3 (32)",
                "series": "CSA Three-Day Series Division Two 2026-27",
            },
        ]

        svc = _new_service()
        parsed = [normalize_cricketdata_cricscore(r, fetched_at=now) for r in raw_items]
        assert all(m is not None for m in parsed)
        svc._upsert_matches([m for m in parsed if m is not None])

        # Add quarantined SL-W vs AUS-W to confirm isolation.
        q = normalize_cricketdata_match(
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
            fetched_at=now,
        )
        assert q is not None
        svc._upsert_matches([q])

        cfg = _cfg()
        odis, odi_total, _ = svc.query_matches(
            match_format="ODI",
            date_from="2026-12-16",
            date_to="2026-12-22",
            settings=cfg,
        )
        odi_ids = {m.id for m in odis}
        assert odi_total == 6
        assert odi_ids == {
            "cricketdata:03a16c03",
            "cricketdata:100100b6",
            "cricketdata:e7871499",
            "cricketdata:a0d32a1f",
            "cricketdata:7dc3948c",
            "cricketdata:93200033",
        }
        assert "cricketdata:be888eef-e0b8-49c5-b0f5-807257e312b7" not in odi_ids

        # Women's ODI filter returns only the 3 women's ODIs.
        wodis, w_total, _ = svc.query_matches(
            match_format="ODI",
            category="women",
            date_from="2026-12-16",
            date_to="2026-12-22",
            settings=cfg,
        )
        assert w_total == 3
        assert {m.id for m in wodis} == {"cricketdata:100100b6", "cricketdata:e7871499", "cricketdata:a0d32a1f"}

        # Verify zero false positives on T20, List A, A-team, Test, and 3-Day.
        assert svc.get_match("cricketdata:5c4e90b8", settings=cfg).match_format == "T20"
        assert svc.get_match("cricketdata:vht-list-a", settings=cfg).match_format == "LIST_A"
        assert svc.get_match("cricketdata:a-team-1", settings=cfg).match_format == "OTHER"
        # Phase 10.8: multi-day Test (>50 ov) and CSA Three-Day domestic classify as TEST (never ODI).
        assert svc.get_match("cricketdata:eng-sa-test", settings=cfg).match_format == "TEST"
        assert svc.get_match("cricketdata:csa-3d", settings=cfg).match_format == "TEST"
