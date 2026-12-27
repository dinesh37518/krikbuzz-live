"""Regression tests for permanent, provider-aware match visibility and diagnostics."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import app
from app.models import User
from app.services.ask_match_retrieval import retrieve_and_answer
from app.services.cricket_data.base import ExternalInningsScore, ExternalMatch, ExternalTeam
from app.services.cricket_data.platform_service import global_platform_search
from app.services.cricket_data.sync_service import CricketDataSyncService

NOW = datetime(2026, 12, 27, 7, 45, tzinfo=timezone.utc)


def _m(
    mid: str,
    provider: str,
    home: str,
    away: str,
    *,
    status: str = "live",
    tournament: str = "Vijay Hazare Trophy",
    fmt: str = "OTHER",
    scheduled_at: datetime | None = datetime(2026, 12, 27, 3, 30, tzinfo=timezone.utc),
    fetched_at: datetime | None = NOW,
    scores: tuple[ExternalInningsScore, ...] = (ExternalInningsScore("Inning 1", 120, 3, "25"),),
) -> ExternalMatch:
    return ExternalMatch(
        id=f"{provider}:{mid}",
        provider=provider,
        provider_match_id=mid,
        name=f"{home} vs {away}, {tournament}",
        match_status=status,
        status_text=status.title(),
        match_format=fmt,
        category="domestic",
        is_womens=False,
        tournament_name=tournament,
        country="India",
        venue=None,
        scheduled_at=scheduled_at,
        home_team=ExternalTeam(home),
        away_team=ExternalTeam(away),
        scores=scores if status != "upcoming" else (),
        result_summary="Winner won" if status == "completed" else None,
        last_provider_fetch_at=fetched_at,
        last_successful_sync_at=fetched_at,
        status_confidence="verified",
        status_reason="verified_test",
        raw_status={},
    )


def _build_mixed_service(active_provider: str) -> CricketDataSyncService:
    provider = MagicMock()
    provider.provider_name = active_provider
    provider.attribution = "Powered by SportScore" if active_provider == "sportscore" else "Data powered by CricketData.org"
    svc = CricketDataSyncService(provider=provider)
    records = [
        # The four legacy CricketData records observed in production:
        _m("5866ff23-f3f8-4523-bd8e-c1655638f039", "cricketdata", "Auckland", "Northern Districts", tournament="Super Smash 2026-27", fetched_at=NOW - timedelta(seconds=4662)),
        _m("0205fa44-d38c-419f-bc43-4405ad252a0e", "cricketdata", "Canterbury", "Otago", tournament="Super Smash 2026-27", fetched_at=NOW - timedelta(seconds=4599)),
        _m("1c9d4e97-c5b7-484b-9b40-6568eed0e6b1", "cricketdata", "Meghalaya", "Sikkim", tournament="Vijay Hazare Trophy Plate 2026", fetched_at=NOW - timedelta(seconds=6946)),
        _m("352aca66-4123-4ece-a34b-3bfaeb89170e", "cricketdata", "Assam", "Puducherry", tournament="Vijay Hazare Trophy Elite 2026-27", fetched_at=NOW - timedelta(seconds=4662)),
        # Completed historical & future upcoming CricketData records (must stay visible until superseded):
        _m("cd-completed", "cricketdata", "India Women", "South Africa Women", status="completed", tournament="India Women tour", scheduled_at=NOW - timedelta(hours=12), fetched_at=NOW - timedelta(hours=6)),
        _m("cd-upcoming-future", "cricketdata", "Adelaide Strikers", "Brisbane Heat", status="upcoming", tournament="BBL", scheduled_at=NOW + timedelta(hours=24), fetched_at=NOW - timedelta(hours=2)),
        # Overdue/stale inactive-provider upcoming fixture (must be excluded):
        _m("cd-upcoming-overdue", "cricketdata", "Old Team A", "Old Team B", status="upcoming", tournament="Old Cup", scheduled_at=NOW - timedelta(hours=3), fetched_at=NOW - timedelta(hours=2)),
        _m("cd-upcoming-stale", "cricketdata", "Stale Team A", "Stale Team B", status="upcoming", tournament="Old Cup", scheduled_at=NOW + timedelta(hours=6), fetched_at=NOW - timedelta(hours=30)),
        # Active SportScore matches: fresh, genuinely stale, and unknown freshness:
        _m("pondicherry-vs-assam", "sportscore", "Pondicherry", "Assam", fetched_at=NOW - timedelta(seconds=15)),
        _m("ss-genuinely-stale", "sportscore", "Stale Home", "Stale Away", fetched_at=NOW - timedelta(seconds=1200)),
        _m("ss-unknown-fresh", "sportscore", "Unknown Home", "Unknown Away", fetched_at=None),
    ]
    svc._matches_by_id = {r.id: r for r in records}
    return svc


def test_public_listings_search_and_historical_access_follow_active_provider() -> None:
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore")
    svc = _build_mixed_service("sportscore")

    # 1. Unfiltered Explore / All Matches excludes all 4 legacy live CricketData rows, overdue/stale
    # upcoming rows, AND active-provider stale/unknown live rows (never shown as current live).
    rows, total, _ = svc.query_matches(page=1, page_size=200, settings=cfg, now=NOW)
    ids = {r.id for r in rows}
    assert total == 3
    for excluded_id in (
        "cricketdata:5866ff23-f3f8-4523-bd8e-c1655638f039",
        "cricketdata:0205fa44-d38c-419f-bc43-4405ad252a0e",
        "cricketdata:1c9d4e97-c5b7-484b-9b40-6568eed0e6b1",
        "cricketdata:352aca66-4123-4ece-a34b-3bfaeb89170e",
        "cricketdata:cd-upcoming-overdue",
        "cricketdata:cd-upcoming-stale",
        "sportscore:ss-genuinely-stale",
        "sportscore:ss-unknown-fresh",
    ):
        assert excluded_id not in ids

    # 2. Active fresh SportScore live record remains visible with honest FRESH freshness.
    by_id = {r.id: r for r in rows}
    assert by_id["sportscore:pondicherry-vs-assam"].freshness_status == "FRESH"

    # 3. Completed historical and future scheduled fixtures stay visible.
    assert "cricketdata:cd-completed" in ids
    assert "cricketdata:cd-upcoming-future" in ids

    # 4. Normal status="live" returns strictly fresh verified active-provider matches.
    live_fresh, _, _ = svc.query_matches(status="live", settings=cfg, now=NOW)
    assert {r.id for r in live_fresh} == {"sportscore:pondicherry-vs-assam"}

    # 5. Explicit opt-in include_stale_live=True exposes active-provider stale/unknown live rows,
    # never retired CricketData live rows.
    live_incl, _, _ = svc.query_matches(status="live", include_stale_live=True, settings=cfg, now=NOW)
    assert {r.id for r in live_incl} == {
        "sportscore:pondicherry-vs-assam",
        "sportscore:ss-genuinely-stale",
        "sportscore:ss-unknown-fresh",
    }

    # 6. Platform search does not leak inactive-provider or stale active-provider live records.
    sr = global_platform_search(svc, q="Auckland", settings=cfg)
    assert sr["matches_total"] == 0
    sr_stale = global_platform_search(svc, q="Stale Home", settings=cfg)
    assert sr_stale["matches_total"] == 0

    # 7. Historical CricketData and stale active-provider records stay preserved & directly accessible via get_match().
    assert svc.get_match("cricketdata:5866ff23-f3f8-4523-bd8e-c1655638f039", settings=cfg) is not None
    assert svc.get_match("cricketdata:352aca66-4123-4ece-a34b-3bfaeb89170e", settings=cfg) is not None
    assert svc.get_match("sportscore:ss-genuinely-stale", settings=cfg) is not None
    assert svc.get_match("sportscore:ss-unknown-fresh", settings=cfg) is not None

    # 8. Active provider switch automatically reverses visibility with zero hardcoded IDs/names.
    cd_cfg = Settings(_env_file=None, cricket_data_provider="cricketdata")
    cd_svc = _build_mixed_service("cricketdata")
    cd_rows, _, _ = cd_svc.query_matches(page=1, page_size=200, settings=cd_cfg, now=NOW)
    cd_ids = {r.id for r in cd_rows}
    assert "sportscore:pondicherry-vs-assam" not in cd_ids
    assert "sportscore:ss-genuinely-stale" not in cd_ids
    cd_opt_in, _, _ = cd_svc.query_matches(status="live", include_stale_live=True, settings=cd_cfg, now=NOW)
    assert "cricketdata:5866ff23-f3f8-4523-bd8e-c1655638f039" in {r.id for r in cd_opt_in}
    assert "sportscore:pondicherry-vs-assam" not in {r.id for r in cd_opt_in}


def test_ask_ai_schedule_excludes_inactive_db_live_records_and_distinguishes_empty() -> None:
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore")
    svc = _build_mixed_service("sportscore")
    persisted_legacy = _m(
        "5866ff23-f3f8-4523-bd8e-c1655638f039",
        "cricketdata",
        "Auckland",
        "Northern Districts",
        tournament="Super Smash 2026-27",
        fetched_at=NOW - timedelta(hours=2),
    )

    with (
        patch("app.services.ask_match_retrieval.external_tables_exist", return_value=True),
        patch("app.services.ask_match_retrieval.search_persisted_external_matches", return_value=[persisted_legacy]),
    ):
        outcome = retrieve_and_answer(
            question="What are today's matches?",
            sync_service=svc,
            settings=cfg,
            db=MagicMock(),
            now=NOW,
        )
    cand_ids = {c["id"] for c in outcome.candidate_matches}
    assert "cricketdata:5866ff23-f3f8-4523-bd8e-c1655638f039" not in cand_ids
    assert "sportscore:pondicherry-vs-assam" in cand_ids

    # Unavailable (no matches loaded anywhere) vs empty schedule distinction remains intact.
    empty_svc = CricketDataSyncService(provider=MagicMock(provider_name="sportscore", attribution="Powered by SportScore"))
    unavail = retrieve_and_answer(question="What are today's matches?", sync_service=empty_svc, settings=cfg, now=NOW)
    assert unavail.response_status == "insufficient_data"


def test_diagnostics_http_schema_returns_provider_split_counts() -> None:
    import app.api.dependencies as deps_mod
    import app.api.global_cricket as global_mod

    live_now = datetime.now(timezone.utc)
    cfg = Settings(_env_file=None, cricket_data_provider="sportscore", cricket_sync_enabled=True)
    provider = MagicMock()
    provider.provider_name = "sportscore"
    provider.attribution = "Powered by SportScore"
    svc = CricketDataSyncService(provider=provider)
    svc._matches_by_id = {
        r.id: r
        for r in [
            _m("5866ff23-f3f8-4523-bd8e-c1655638f039", "cricketdata", "Auckland", "Northern Districts", scheduled_at=live_now - timedelta(hours=3), fetched_at=live_now - timedelta(seconds=4662)),
            _m("0205fa44-d38c-419f-bc43-4405ad252a0e", "cricketdata", "Canterbury", "Otago", scheduled_at=live_now - timedelta(hours=3), fetched_at=live_now - timedelta(seconds=4599)),
            _m("1c9d4e97-c5b7-484b-9b40-6568eed0e6b1", "cricketdata", "Meghalaya", "Sikkim", scheduled_at=live_now - timedelta(hours=3), fetched_at=live_now - timedelta(seconds=6946)),
            _m("352aca66-4123-4ece-a34b-3bfaeb89170e", "cricketdata", "Assam", "Puducherry", scheduled_at=live_now - timedelta(hours=3), fetched_at=live_now - timedelta(seconds=4662)),
            _m("cd-completed", "cricketdata", "India Women", "South Africa Women", status="completed", scheduled_at=live_now - timedelta(hours=12), fetched_at=live_now - timedelta(hours=6)),
            _m("cd-upcoming-future", "cricketdata", "Adelaide Strikers", "Brisbane Heat", status="upcoming", scheduled_at=live_now + timedelta(hours=24), fetched_at=live_now - timedelta(hours=2)),
            _m("cd-upcoming-overdue", "cricketdata", "Old Team A", "Old Team B", status="upcoming", scheduled_at=live_now - timedelta(hours=3), fetched_at=live_now - timedelta(hours=2)),
            _m("cd-upcoming-stale", "cricketdata", "Stale Team A", "Stale Team B", status="upcoming", scheduled_at=live_now + timedelta(hours=6), fetched_at=live_now - timedelta(hours=30)),
            _m("pondicherry-vs-assam", "sportscore", "Pondicherry", "Assam", scheduled_at=live_now - timedelta(hours=3), fetched_at=live_now - timedelta(seconds=15)),
            _m("ss-genuinely-stale", "sportscore", "Stale Home", "Stale Away", scheduled_at=live_now - timedelta(hours=3), fetched_at=live_now - timedelta(seconds=1200)),
            _m("ss-unknown-fresh", "sportscore", "Unknown Home", "Unknown Away", scheduled_at=live_now - timedelta(hours=3), fetched_at=None),
        ]
    }
    admin = User(id=uuid4(), name="Admin", email="admin@example.com", password_hash="x", role="admin", is_active=True)

    app.dependency_overrides[deps_mod.require_admin] = lambda: admin
    try:
        with (
            patch.object(global_mod, "cricket_data_sync_service", svc),
            patch.object(global_mod, "get_settings", return_value=cfg),
        ):
            client = TestClient(app)
            resp = client.get("/api/global/diagnostics")
            assert resp.status_code == 200
            body = resp.json()
            assert body["active_provider_fresh_count"] == 1
            assert body["active_provider_stale_count"] == 1
            assert body["active_provider_unknown_count"] == 1
            assert body["stale_match_count"] == 1
            assert body["inactive_provider_stale_count"] == 5
            assert body["inactive_provider_excluded_count"] == 6
            assert all(m["match_id"].startswith("sportscore:") for m in body["active_matches"])
    finally:
        app.dependency_overrides.clear()
