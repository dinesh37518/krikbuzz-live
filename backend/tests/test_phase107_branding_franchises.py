"""Phase 10.7 backend regression tests: punctuation/case/space-normalized IPL franchise aliases
across all 10 teams, domestic team non-collision, strict completed-match separation from
upcoming/abandoned/quarantined records, and Phase 10.6 scorecard/ODI protections."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from app.core.config import Settings
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.normalizer import (
    normalize_cricketdata_cricscore,
    normalize_cricketdata_match,
)
from app.services.cricket_data.platform_service import (
    get_team_profile,
    global_platform_search,
    list_teams,
    lookup_canonical_franchise,
)
from app.services.cricket_data.sync_service import CricketDataSyncService


def _cfg(**overrides) -> Settings:
    defaults: dict = {
        "cricket_data_api_key": "cd_p107_fake_key",
        "cricket_sync_enabled": False,
        "simulator_enabled": False,
        "database_url": None,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


def _new_service() -> CricketDataSyncService:
    provider = MagicMock(provider_name="cricketdata", attribution="Data powered by CricketData.org")
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    return CricketDataSyncService(provider=provider, cache=cache)


class TestIplFranchiseAliasesAndIsolation:
    @pytest.mark.parametrize(
        "query,expected_id,expected_short",
        [
            ("C.S.K.", "chennai-super-kings", "CSK"),
            ("  Chennai-Super-Kings!  ", "chennai-super-kings", "CSK"),
            ("Chennai", "chennai-super-kings", "CSK"),
            ("Chennai Super Kings IPL", "chennai-super-kings", "CSK"),
            ("m.i.", "mumbai-indians", "MI"),
            ("Mumbai Indians IPL", "mumbai-indians", "MI"),
            ("Royal-Challengers Bangalore", "royal-challengers-bengaluru", "RCB"),
            ("rcb", "royal-challengers-bengaluru", "RCB"),
            ("K.K.R.", "kolkata-knight-riders", "KKR"),
            ("Kolkata", "kolkata-knight-riders", "KKR"),
            ("srh", "sunrisers-hyderabad", "SRH"),
            ("Sunrisers Hyderabad IPL", "sunrisers-hyderabad", "SRH"),
            ("r.r.", "rajasthan-royals", "RR"),
            ("Delhi Daredevils", "delhi-capitals", "DC"),
            ("d.c.", "delhi-capitals", "DC"),
            ("K.X.I.P.", "punjab-kings", "PBKS"),
            ("Kings XI Punjab", "punjab-kings", "PBKS"),
            ("pbks", "punjab-kings", "PBKS"),
            ("g.t.", "gujarat-titans", "GT"),
            ("l.s.g.", "lucknow-super-giants", "LSG"),
            ("Lucknow", "lucknow-super-giants", "LSG"),
        ],
    )
    def test_all_ten_ipl_franchises_resolve_with_punctuation_normalization(
        self, query: str, expected_id: str, expected_short: str
    ) -> None:
        hit = lookup_canonical_franchise(query)
        assert hit is not None, f"lookup_canonical_franchise({query!r}) returned None"
        assert hit[0] == expected_id
        assert hit[2] == expected_short

        svc = _new_service()
        cfg = _cfg()
        teams = list_teams(svc, q=query, include_directory=True, settings=cfg)
        assert any(t["id"] == expected_id and t["short_name"] == expected_short for t in teams)

        prof = get_team_profile(svc, query, settings=cfg)
        assert prof is not None and prof["id"] == expected_id
        assert prof["directory_only"] is True
        assert prof["match_count"] == 0

    @pytest.mark.parametrize("domestic_name", ["Delhi", "Mumbai", "Gujarat", "Punjab", "Rajasthan", "Hyderabad"])
    def test_domestic_state_names_do_not_collide_with_ipl_franchises(self, domestic_name: str) -> None:
        assert lookup_canonical_franchise(domestic_name) is None

    def test_global_search_returns_csk_directory_entry_with_zero_fabricated_matches(self) -> None:
        svc = _new_service()
        res = global_platform_search(svc, q="CSK", settings=_cfg())
        assert res["matches_total"] == 0
        assert res["matches"] == []
        assert any(t["id"] == "chennai-super-kings" for t in res["teams"])


class TestCompletedMatchSeparationAndQuarantine:
    def test_completed_filter_excludes_upcoming_abandoned_and_quarantined_records(self) -> None:
        now = datetime.now(timezone.utc)
        completed = normalize_cricketdata_cricscore(
            {
                "id": "done-107",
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
            fetched_at=now,
        )
        abandoned = normalize_cricketdata_cricscore(
            {
                "id": "ab-107",
                "dateTimeGMT": "2026-12-18T04:30:00",
                "matchType": "odi",
                "status": "No result due to rain",
                "ms": "result",
                "t1": "Australia Women [AUSW]",
                "t2": "Sri Lanka Women [SLW]",
                "t1s": "170/1 (27.2)",
                "t2s": "40/3 (5.4)",
                "series": "Australia Women tour of Sri Lanka, 2026",
            },
            fetched_at=now,
        )
        upcoming = normalize_cricketdata_cricscore(
            {
                "id": "up-107",
                "dateTimeGMT": "2026-12-26T13:30:00",
                "matchType": "t20",
                "status": "Match starts at Dec 26, 13:30 GMT",
                "ms": "fixture",
                "t1": "India [IND]",
                "t2": "Sri Lanka [SL]",
                "t1s": "",
                "t2s": "",
                "series": "Sri Lanka tour of India, 2026",
            },
            fetched_at=now,
        )
        quarantined = normalize_cricketdata_match(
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
        svc = _new_service()
        svc._upsert_matches([m for m in (completed, abandoned, upcoming, quarantined) if m is not None])

        cfg = _cfg()
        comp_rows, comp_total, _ = svc.query_matches(status="completed", settings=cfg)
        assert comp_total == 1
        assert [m.id for m in comp_rows] == ["cricketdata:done-107"]

        all_rows, all_total, _ = svc.query_matches(settings=cfg)
        assert all_total == 3
        assert "cricketdata:be888eef-e0b8-49c5-b0f5-807257e312b7" not in {m.id for m in all_rows}
