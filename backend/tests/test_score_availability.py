"""Unit tests for SportScore score-availability parsing and incomplete-snapshot protection."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from app.services.cricket_data.base import ExternalInningsScore
from app.services.cricket_data.sportscore_normalizer import normalize_sportscore_match
from app.services.cricket_data.sync_service import CricketDataSyncService

NOW = datetime(2026, 12, 27, 12, 56, tzinfo=timezone.utc)


def _base_raw(**overrides):
    raw = {
        "home": "North West",
        "away": "Dolphins",
        "status": "live",
        "status_text": "In progress",
        "coverage_mlive": False,
        "time": "2026-12-27T08:00:00+00:00",
        "competition": "CSA 4-Day Franchise Series",
        "url": "/cricket/match/dolphins-vs-north-west/",
        "country": "South Africa",
        "home_score": "-",
        "away_score": "-",
        "home_score_text": "-",
        "away_score_text": "-",
        "home_innings": [],
        "away_innings": [],
        "result_text": "",
        "winner": "",
    }
    raw.update(overrides)
    return raw


def test_empty_innings_and_missing_score_fields_never_fabricate_scores() -> None:
    m_empty = normalize_sportscore_match(_base_raw(), fetched_at=NOW)
    assert m_empty is not None
    assert m_empty.match_status == "live"
    assert m_empty.scores == ()
    assert m_empty.raw_status["has_scores"] is False
    assert m_empty.provider_updated_at is None

    # Missing fields completely + empty entry dict.
    raw_missing = {
        "home": "Knights",
        "away": "Titans",
        "status": "live",
        "status_text": "In progress",
        "time": "2026-12-27T08:00:00+00:00",
        "url": "/cricket/match/knights-vs-titans/",
        "home_innings": [{}],
    }
    m_missing = normalize_sportscore_match(raw_missing, fetched_at=NOW)
    assert m_missing is not None
    assert m_missing.scores == ()
    assert m_missing.raw_status["has_scores"] is False

    # Empty / malformed provider payloads return None safely.
    assert normalize_sportscore_match({}, fetched_at=NOW) is None
    assert normalize_sportscore_match(None, fetched_at=NOW) is None


def test_generic_both_zero_placeholder_skipped_while_genuine_zero_start_preserved() -> None:
    # Placeholder pattern previously stored from SportScore: both 0/0 (0) with "-" score text.
    placeholder = _base_raw(
        home_innings=[{"runs": 0, "wickets": 0, "overs": "0"}],
        away_innings=[{"runs": 0, "wickets": 0, "overs": "0"}],
        home_score_text="-",
        away_score_text="-",
    )
    m_ph = normalize_sportscore_match(placeholder, fetched_at=NOW)
    assert m_ph is not None
    assert m_ph.scores == ()
    assert m_ph.raw_status["has_scores"] is False

    # Generic "In progress" both 0/0 (0) even with stray "0/0" text stays skipped when zero balls bowled.
    m_ph2 = normalize_sportscore_match(
        _base_raw(
            home_innings=[{"runs": 0, "wickets": 0, "overs": "0"}],
            away_innings=[{"runs": 0, "wickets": 0, "overs": "0"}],
            home_score_text="0/0",
            away_score_text="0/0",
        ),
        fetched_at=NOW,
    )
    assert m_ph2 is not None
    assert m_ph2.scores == ()

    # Genuine started 0/0 innings (balls > 0) MUST be preserved.
    started_balls = _base_raw(
        status_text="1st innings (home)",
        home_innings=[{"runs": 0, "wickets": 0, "overs": "0.2"}],
        away_innings=[{"runs": 0, "wickets": 0, "overs": "0"}],
        home_score_text="0/0",
        away_score_text="-",
    )
    m_started = normalize_sportscore_match(started_balls, fetched_at=NOW)
    assert m_started is not None
    assert len(m_started.scores) == 1
    assert m_started.scores[0].runs == 0
    assert m_started.scores[0].wickets == 0
    assert m_started.scores[0].overs == "0.2"
    assert m_started.raw_status["has_scores"] is True

    # Genuine started 0/0 with explicit active-side cue and score text preserved for active side only.
    started_explicit = _base_raw(
        status_text="1st innings (home)",
        home_innings=[{"runs": 0, "wickets": 0, "overs": "0"}],
        away_innings=[{"runs": 0, "wickets": 0, "overs": "0"}],
        home_score_text="0/0",
        away_score_text="-",
    )
    m_explicit = normalize_sportscore_match(started_explicit, fetched_at=NOW)
    assert m_explicit is not None
    assert len(m_explicit.scores) == 1
    assert m_explicit.scores[0].inning == "North West Inning 1"

    # Genuine 0/1 (0) wicket before first run MUST be preserved.
    started_wkt = _base_raw(
        home_innings=[{"runs": 0, "wickets": 1, "overs": "0"}],
        away_innings=[],
        home_score_text="0/1",
    )
    m_wkt = normalize_sportscore_match(started_wkt, fetched_at=NOW)
    assert m_wkt is not None
    assert m_wkt.scores == (ExternalInningsScore("North West Inning 1", 0, 1, "0"),)


def test_valid_and_partial_innings_parsed_without_fabricating_missing_fields() -> None:
    raw = _base_raw(
        status_text="1st innings (away)",
        home_innings=[{"runs": 228, "wickets": 10, "overs": "75.4"}],
        away_innings=[{"runs": 14, "wickets": None, "overs": "2.3"}],
        home_score_text="228/10",
        away_score_text="14",
    )
    m = normalize_sportscore_match(raw, fetched_at=NOW)
    assert m is not None
    assert len(m.scores) == 2
    assert m.scores[0] == ExternalInningsScore("North West Inning 1", 228, 10, "75.4")
    assert m.scores[1] == ExternalInningsScore("Dolphins Inning 1", 14, None, "2.3")
    assert m.raw_status["has_scores"] is True


def test_incomplete_snapshot_does_not_overwrite_existing_genuine_scores() -> None:
    existing = normalize_sportscore_match(
        _base_raw(
            status_text="1st innings (home)",
            home_innings=[{"runs": 85, "wickets": 2, "overs": "24.1"}],
            home_score_text="85/2",
        ),
        fetched_at=NOW - timedelta(minutes=2),
    )
    incoming_empty = normalize_sportscore_match(_base_raw(), fetched_at=NOW)
    assert existing is not None and incoming_empty is not None

    svc = CricketDataSyncService(
        provider=MagicMock(provider_name="sportscore", attribution="Powered by SportScore")
    )
    svc._matches_by_id[existing.id] = existing
    svc._upsert_matches([incoming_empty])
    kept = svc._matches_by_id[existing.id]
    assert kept.scores == existing.scores
    assert kept.scores[0].runs == 85
