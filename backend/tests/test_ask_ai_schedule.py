"""Deterministic tests for Ask AI general cricket schedule queries (IST)."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.security import create_access_token
from app.main import app
from app.models import User
from app.services.ask_match_retrieval import parse_cricket_question, retrieve_and_answer
from app.services.cricket_data.base import (
    ExternalInningsScore,
    ExternalMatch,
    ExternalTeam,
)
from app.services.cricket_data.sync_service import CricketDataSyncService
from app.services.gemini import GeminiClient

TEST_SECRET = "krikbuzz-ask-ai-schedule-test-secret-32-chars!"
# 2026-12-27 07:15 UTC == 2026-12-27 12:45 PM IST
NOW_UTC = datetime(2026, 12, 27, 7, 15, tzinfo=timezone.utc)


def _ext_match(
    mid: str,
    home: str,
    away: str,
    *,
    status: str = "live",
    fmt: str = "OTHER",
    tournament: str = "Vijay Hazare Trophy",
    scheduled_at: datetime = datetime(2026, 12, 27, 3, 30, tzinfo=timezone.utc),
    scores: tuple[ExternalInningsScore, ...] = (),
    result_summary: str | None = None,
    is_stale: bool = False,
) -> ExternalMatch:
    return ExternalMatch(
        id=f"sportscore:{mid}",
        provider="sportscore",
        provider_match_id=mid,
        name=f"{home} vs {away}",
        match_status=status,
        status_text=result_summary or status.title(),
        match_format=fmt,
        category="international" if fmt == "TEST" else "domestic",
        is_womens=False,
        tournament_name=tournament,
        country="India",
        venue="Stadium",
        scheduled_at=scheduled_at,
        home_team=ExternalTeam(home),
        away_team=ExternalTeam(away),
        scores=scores,
        result_summary=result_summary,
        last_provider_fetch_at=NOW_UTC,
        last_successful_sync_at=NOW_UTC,
        is_stale=is_stale,
        status_confidence="verified",
        status_reason="sportscore_live",
        raw_status={},
    )


def _sync_svc(matches: list[ExternalMatch]) -> CricketDataSyncService:
    provider = MagicMock()
    provider.provider_name = "sportscore"
    provider.attribution = "Powered by SportScore"
    svc = CricketDataSyncService(provider=provider)
    svc._matches_by_id = {m.id: m for m in matches}
    return svc


def test_today_query_variants_parse_as_schedule_query_in_ist() -> None:
    for q in (
        "What are today's matches?",
        "Which cricket matches are happening today?",
        "Show today's cricket schedule.",
        "Any matches today?",
        "Who is playing today?",
    ):
        parsed = parse_cricket_question(q, now=NOW_UTC)
        assert parsed.intent == "schedule_query", q
        assert parsed.exact_dates == ("2026-12-27",), q

    # Match-specific and stat questions keep their dedicated intents.
    assert parse_cricket_question("Who won India vs Sri Lanka?", now=NOW_UTC).intent == "match_result"
    assert parse_cricket_question("Who won India vs Sri Lanka today?", now=NOW_UTC).intent == "match_result"
    assert parse_cricket_question("Who was the highest run scorer?", now=NOW_UTC).intent == "highest_run_scorer"
    assert parse_cricket_question("What is India's score today?", now=NOW_UTC).intent == "team_total"
    assert parse_cricket_question("Matches on 28 Dec 2026", now=NOW_UTC).intent == "schedule_query"
    assert parse_cricket_question("Show Vijay Hazare Trophy matches", now=NOW_UTC).intent == "schedule_query"


def test_todays_matches_live_upcoming_completed_and_no_contradictory_clarification() -> None:
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore")
    live_m = _ext_match(
        "tripura-vs-bengal",
        "Tripura",
        "Bengal",
        status="live",
        scores=(ExternalInningsScore("Tripura Inning 1", 240, 8, "50"),),
    )
    upcoming_m = _ext_match(
        "mumbai-vs-delhi",
        "Mumbai",
        "Delhi",
        status="upcoming",
        scheduled_at=datetime(2026, 12, 27, 13, 30, tzinfo=timezone.utc),  # 7:00 PM IST
    )
    completed_today = _ext_match(
        "nz-vs-sl",
        "New Zealand",
        "Sri Lanka",
        status="completed",
        scheduled_at=datetime(2026, 12, 26, 20, 0, tzinfo=timezone.utc),  # 27 Dec 01:30 AM IST
        scores=(ExternalInningsScore("New Zealand Inning 1", 190, 6, "20"),),
        result_summary="New Zealand won by 20 runs",
    )
    yesterday_completed = _ext_match(
        "yest-match",
        "Kenya",
        "Uganda",
        status="completed",
        scheduled_at=datetime(2026, 12, 26, 18, 29, 59, tzinfo=timezone.utc),  # 26 Dec 11:59:59 PM IST
        result_summary="Kenya won",
    )
    # Multi-day live non-stale TEST started yesterday stays visible in today's schedule.
    live_test = _ext_match(
        "australia-vs-new-zealand",
        "Australia",
        "New Zealand",
        status="live",
        fmt="TEST",
        tournament="Test Series Australia vs New Zealand",
        scheduled_at=datetime(2026, 12, 25, 23, 30, tzinfo=timezone.utc),  # 26 Dec 05:00 AM IST
        scores=(
            ExternalInningsScore("Australia Inning 1", 228, 10, "75.4"),
            ExternalInningsScore("New Zealand Inning 1", 109, 3, "45"),
        ),
    )

    svc = _sync_svc([live_m, upcoming_m, completed_today, yesterday_completed, live_test])
    outcome = retrieve_and_answer(
        question="What are today's matches?",
        sync_service=svc,
        settings=cfg,
        match_id=live_m.id,  # even when a prior match is focused, schedule queries answer schedule-wide
        now=NOW_UTC,
    )

    assert outcome.response_status == "answered"
    assert outcome.can_use_gemini_phrasing is False
    assert outcome.unavailable_details == []
    assert "Include a date" not in " ".join(outcome.unavailable_details)
    assert "Include a date" not in outcome.deterministic_answer
    ids = [m["id"] for m in outcome.candidate_matches]
    assert "sportscore:yest-match" not in ids
    assert "sportscore:tripura-vs-bengal" in ids
    assert "sportscore:mumbai-vs-delhi" in ids
    assert "sportscore:nz-vs-sl" in ids
    assert "sportscore:australia-vs-new-zealand" in ids
    # Score and IST timestamp present honestly (None for upcoming).
    by_id = {m["id"]: m for m in outcome.candidate_matches}
    assert by_id["sportscore:tripura-vs-bengal"]["current_score"] == "Tripura 240/8 (50 ov)"
    assert by_id["sportscore:mumbai-vs-delhi"]["current_score"] is None
    assert "07:00 PM IST" in by_id["sportscore:mumbai-vs-delhi"]["scheduled_display_ist"]
    assert "27 Dec 2026" in by_id["sportscore:nz-vs-sl"]["scheduled_display_ist"]


def test_ist_midnight_boundaries_and_empty_vs_unavailable_schedule() -> None:
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore")
    just_before_midnight = _ext_match(
        "before-ist-midnight",
        "Team A",
        "Team B",
        status="upcoming",
        scheduled_at=datetime(2026, 12, 26, 18, 29, 59, tzinfo=timezone.utc),  # 26 Dec 23:59:59 IST
    )
    at_midnight_ist = _ext_match(
        "at-ist-midnight",
        "Team C",
        "Team D",
        status="upcoming",
        scheduled_at=datetime(2026, 12, 26, 18, 30, 0, tzinfo=timezone.utc),  # 27 Dec 00:00:00 IST
    )

    # 1. Unavailable data (zero synced/stored matches anywhere).
    empty_svc = _sync_svc([])
    unavail = retrieve_and_answer(
        question="What are today's matches?",
        sync_service=empty_svc,
        settings=cfg,
        now=NOW_UTC,
    )
    assert unavail.response_status == "insufficient_data"
    assert "unavailable" in unavail.deterministic_answer.lower()

    # 2. Empty schedule for a date when matches exist in storage.
    svc = _sync_svc([just_before_midnight, at_midnight_ist])
    empty_day = retrieve_and_answer(
        question="Matches on 29 Dec 2026",
        sync_service=svc,
        settings=cfg,
        now=NOW_UTC,
    )
    assert empty_day.response_status == "answered"
    assert empty_day.candidate_matches == []
    assert empty_day.unavailable_details == []
    assert "No cricket matches" in empty_day.deterministic_answer

    # 3. Exact IST midnight split: 18:29:59Z -> 26 Dec, 18:30:00Z -> 27 Dec.
    today_res = retrieve_and_answer(
        question="Any matches today?",
        sync_service=svc,
        settings=cfg,
        now=NOW_UTC,
    )
    assert [m["id"] for m in today_res.candidate_matches] == ["sportscore:at-ist-midnight"]

    yest_res = retrieve_and_answer(
        question="Yesterday's matches",
        sync_service=svc,
        settings=cfg,
        now=NOW_UTC,
    )
    assert [m["id"] for m in yest_res.candidate_matches] == ["sportscore:before-ist-midnight"]


def test_tournament_and_match_specific_ambiguity_preserved() -> None:
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore")
    vh = _ext_match(
        "vh-1",
        "Odisha",
        "Kerala",
        status="live",
        tournament="Vijay Hazare Trophy",
    )
    ipl_1 = _ext_match(
        "ipl-1",
        "India",
        "Sri Lanka",
        status="completed",
        tournament="India tour of Sri Lanka",
        scheduled_at=datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc),
        result_summary="India won by 5 wickets",
    )
    ipl_2 = _ext_match(
        "ipl-2",
        "India",
        "Sri Lanka",
        status="completed",
        tournament="India tour of Sri Lanka",
        scheduled_at=datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc),
        result_summary="Sri Lanka won by 10 runs",
    )
    svc = _sync_svc([vh, ipl_1, ipl_2])

    # Tournament schedule query returns the Vijay Hazare fixture cleanly with zero clarification.
    tour_res = retrieve_and_answer(
        question="Show Vijay Hazare Trophy matches",
        sync_service=svc,
        settings=cfg,
        now=NOW_UTC,
    )
    assert tour_res.response_status == "answered"
    assert [m["id"] for m in tour_res.candidate_matches] == ["sportscore:vh-1"]
    assert tour_res.unavailable_details == []

    # Match-specific ambiguous question still requests disambiguation.
    amb_res = retrieve_and_answer(
        question="Who won India vs Sri Lanka?",
        sync_service=svc,
        settings=cfg,
        now=NOW_UTC,
    )
    assert amb_res.response_status == "ambiguous"
    assert len(amb_res.candidate_matches) == 2
    assert any("Include a date" in msg for msg in amb_res.unavailable_details)


def test_platform_ai_ask_endpoint_skips_gemini_for_schedule_query() -> None:
    from uuid import uuid4

    cfg = Settings(
        _env_file=None,
        secret_key=TEST_SECRET,
        gemini_api_key="AIzaFakeKeyNeverCalledForSchedules0000000",
        cricket_data_provider="sportscore",
    )
    user = User(id=uuid4(), name="Fan", email="fan@example.com", password_hash="x", role="fan", is_active=True)
    token = create_access_token(user.id, "fan", settings=cfg)
    live_now = datetime.now(timezone.utc)
    live_m = _ext_match(
        "tripura-vs-bengal",
        "Tripura",
        "Bengal",
        status="live",
        scheduled_at=live_now,
        scores=(ExternalInningsScore("Tripura Inning 1", 120, 3, "25.2"),),
    )
    from dataclasses import replace as _replace
    live_m = _replace(live_m, last_provider_fetch_at=live_now, last_successful_sync_at=live_now)
    svc = _sync_svc([live_m])
    fake_gemini = MagicMock(spec=GeminiClient)
    fake_gemini.generate_text = AsyncMock()

    import app.api.dependencies as deps_mod
    import app.api.platform as platform_mod

    app.dependency_overrides[deps_mod.require_authenticated_user] = lambda: user
    try:
        with (
            patch.object(platform_mod, "get_settings", return_value=cfg),
            patch.object(platform_mod, "cricket_data_sync_service", svc),
            patch.object(platform_mod, "gemini_client", fake_gemini),
            patch.object(platform_mod.ask_rate_limiter, "allow", new=AsyncMock(return_value=True)),
            patch.object(platform_mod.database_manager, "create_session", side_effect=platform_mod.DatabaseUnavailableError("test offline")),
        ):
            client = TestClient(app)
            resp = client.post(
                "/api/platform/ai/ask",
                headers={"Authorization": f"Bearer {token}"},
                json={"question": "What are today's matches?"},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["response_status"] == "answered"
            assert body["unavailable_details"] == []
            assert "Include a date" not in body["answer"]
            assert body["retrieval_summary"]["generation_mode"] == "deterministic"
            assert body["candidate_matches"][0]["current_score"] == "Tripura 120/3 (25.2 ov)"
            fake_gemini.generate_text.assert_not_awaited()
    finally:
        app.dependency_overrides.clear()
