"""Phase 10.4 backend tests: IPL/BBL/franchise canonical identities, ILT20 classification, player photo manifest validation."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from app.api import platform as platform_api
from app.core.config import Settings
from app.main import app
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.normalizer import (
    normalize_cricketdata_cricscore,
    normalize_cricketdata_scorecard,
)
from app.services.cricket_data.platform_service import (
    CANONICAL_FRANCHISE_MAP,
    list_teams,
    lookup_canonical_franchise,
)
from app.services.cricket_data.player_media import (
    is_valid_player_photo_entry,
    load_player_photo_manifest,
)
from app.services.cricket_data.sync_service import CricketDataSyncService


def _cfg() -> Settings:
    return Settings(
        _env_file=None,
        cricket_data_api_key="cd_p104_fake_key",
        cricket_sync_enabled=False,
        simulator_enabled=False,
        database_url=None,
    )


class _NoCallProvider:
    provider_name = "cricketdata"
    attribution = "Data powered by CricketData.org"

    async def fetch_current_matches(self):
        raise AssertionError("No external call allowed")

    async def fetch_fixtures(self):
        raise AssertionError("No external call allowed")

    async def fetch_match_scorecard(self, _pid: str):
        raise AssertionError("No external call allowed")


def test_all_10_ipl_franchises_and_aliases_canonicalize_without_merging_domestic_teams() -> None:
    expected_ipl = {
        "Chennai Super Kings": "CSK",
        "Mumbai Indians": "MI",
        "Royal Challengers Bengaluru": "RCB",
        "Kolkata Knight Riders": "KKR",
        "Sunrisers Hyderabad": "SRH",
        "Rajasthan Royals": "RR",
        "Delhi Capitals": "DC",
        "Punjab Kings": "PBKS",
        "Gujarat Titans": "GT",
        "Lucknow Super Giants": "LSG",
    }
    for name, short in expected_ipl.items():
        entry = lookup_canonical_franchise(name)
        assert entry is not None, f"Missing IPL franchise: {name}"
        assert entry[1] == name
        assert entry[2] == short
        assert entry[3] == "India"

    # Official historical aliases collapse cleanly onto canonical IPL identities
    assert lookup_canonical_franchise("Royal Challengers Bangalore") == lookup_canonical_franchise("Royal Challengers Bengaluru")
    assert lookup_canonical_franchise("Kings XI Punjab") == lookup_canonical_franchise("Punjab Kings")
    assert lookup_canonical_franchise("Delhi Daredevils") == lookup_canonical_franchise("Delhi Capitals")

    # Domestic state teams and softball clubs MUST NOT match IPL franchises
    for non_ipl in ("Delhi", "Mumbai", "Gujarat", "Punjab", "Rajasthan", "Real Challengers Bengaluru", "Mumbai Royals"):
        assert lookup_canonical_franchise(non_ipl) is None

    # ILT20, BBL, PSL, SA20, CPL, The Hundred franchise spot checks
    for name in (
        "Sydney Thunder",
        "Adelaide Strikers",
        "Abu Dhabi Knight Riders",
        "Lahore Qalandars",
        "MI Cape Town",
        "Trinbago Knight Riders",
        "Oval Invincibles",
    ):
        assert lookup_canonical_franchise(name) is not None
    assert len(CANONICAL_FRANCHISE_MAP) >= 50


def test_ipl_alias_dedup_bbl_intact_and_ilt20_classified_as_franchise() -> None:
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    service = CricketDataSyncService(provider=_NoCallProvider(), cache=cache)
    now = datetime.now(timezone.utc)

    m_rcb_old = normalize_cricketdata_cricscore(
        {
            "id": "ipl-1",
            "dateTimeGMT": "2026-04-05T14:00:00",
            "matchType": "t20",
            "status": "Match starts at Apr 05, 14:00 GMT",
            "ms": "fixture",
            "t1": "Royal Challengers Bangalore [RCB]",
            "t2": "Chennai Super Kings [CSK]",
            "series": "Indian Premier League 2026",
        },
        fetched_at=now,
    )
    m_rcb_new = normalize_cricketdata_cricscore(
        {
            "id": "ipl-2",
            "dateTimeGMT": "2026-04-10T14:00:00",
            "matchType": "t20",
            "status": "Match starts at Apr 10, 14:00 GMT",
            "ms": "fixture",
            "t1": "Royal Challengers Bengaluru [RCB]",
            "t2": "Mumbai Indians [MI]",
            "series": "Indian Premier League 2026",
        },
        fetched_at=now,
    )
    m_ilt20 = normalize_cricketdata_cricscore(
        {
            "id": "ilt-1",
            "dateTimeGMT": "2026-12-23T14:30:00",
            "matchType": "t20",
            "status": "Match starts at Dec 23, 14:30 GMT",
            "ms": "fixture",
            "t1": "Abu Dhabi Knight Riders [ADKR]",
            "t2": "Desert Vipers [DV]",
            "series": "International League T20 2026",
        },
        fetched_at=now,
    )
    m_bbl = normalize_cricketdata_cricscore(
        {
            "id": "bbl-1",
            "dateTimeGMT": "2026-12-23T08:15:00",
            "matchType": "t20",
            "status": "Adelaide Strikers won by 4 wkts",
            "ms": "result",
            "t1": "Adelaide Strikers [ADS]",
            "t2": "Sydney Thunder [SYT]",
            "series": "Big Bash League 2026-27",
        },
        fetched_at=now,
    )
    assert m_rcb_old and m_rcb_new and m_ilt20 and m_bbl
    assert m_ilt20.category == "franchise"
    assert m_bbl.category == "franchise"
    service._upsert_matches([m_rcb_old, m_rcb_new, m_ilt20, m_bbl])

    teams = {t["id"]: t for t in list_teams(service, settings=_cfg())}
    # RCB alias merged cleanly into single canonical entry with 2 matches
    assert "royal-challengers-bangalore" not in teams
    assert teams["royal-challengers-bengaluru"]["match_count"] == 2
    assert teams["royal-challengers-bengaluru"]["entity_type"] == "franchise_team"
    assert teams["chennai-super-kings"]["entity_type"] == "franchise_team"
    assert teams["mumbai-indians"]["entity_type"] == "franchise_team"
    assert teams["abu-dhabi-knight-riders"]["entity_type"] == "franchise_team"
    assert teams["adelaide-strikers"]["entity_type"] == "franchise_team"


def test_player_photo_validation_and_scorecard_provider_player_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    valid_entry = {
        "player_id": "ben-stokes",
        "player_name": "Ben Stokes",
        "image_url": "https://upload.wikimedia.org/wikipedia/commons/thumb/a/b/Ben.jpg/320px-Ben.jpg",
        "source_page_url": "https://commons.wikimedia.org/wiki/File:Ben.jpg",
        "artist": "Test Photographer",
        "license_name": "CC BY-SA 4.0",
    }
    assert is_valid_player_photo_entry("ben-stokes", valid_entry) is True
    # Rejects wrong player mapping, http://, non-Wikimedia host, fair-use license
    assert is_valid_player_photo_entry("trent-boult", valid_entry) is False
    assert is_valid_player_photo_entry("ben-stokes", {**valid_entry, "image_url": "http://upload.wikimedia.org/a.jpg"}) is False
    assert is_valid_player_photo_entry("ben-stokes", {**valid_entry, "image_url": "https://evil.example/a.jpg"}) is False
    assert is_valid_player_photo_entry("ben-stokes", {**valid_entry, "license_name": "Fair use"}) is False

    # Scorecard preserves provider_player_id cleanly
    sc, _ = normalize_cricketdata_scorecard(
        {
            "id": "sc-1",
            "name": "A vs B",
            "matchType": "t20",
            "status": "A won",
            "dateTimeGMT": "2026-12-22T10:00:00Z",
            "matchStarted": True,
            "matchEnded": True,
            "teams": ["A", "B"],
            "scorecard": [
                {
                    "inning": "A Inning 1",
                    "batting": [{"batsman": {"id": "p-99", "name": "Ben Stokes"}, "r": 40, "b": 25}],
                    "bowling": [{"bowler": {"id": "p-88", "name": "Trent Boult"}, "o": "4", "r": 22, "w": 2}],
                }
            ],
        },
        fallback_match_id="sc-1",
    )
    assert sc.innings[0].batting[0].provider_player_id == "p-99"
    assert sc.innings[0].bowling[0].provider_player_id == "p-88"

    # Endpoint serves only validated manifest entries cleanly
    import app.main as app_main

    monkeypatch.setattr(app_main, "get_settings", lambda: _cfg())
    monkeypatch.setattr(platform_api, "get_settings", lambda: _cfg())
    with TestClient(app) as client:
        res = client.get("/api/platform/player-photos")
        assert res.status_code == 200
        body = res.json()
        assert body["source"] == "Wikimedia Commons"
        assert body["count"] == len(load_player_photo_manifest())
