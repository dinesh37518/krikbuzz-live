"""Phase 10.9 tests: IST timezone utilities, IST date filtering, and public demo hiding."""

from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.timezone import ensure_utc, is_ist_today, ist_date_iso, to_ist
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import Innings, Match, Team
from app.services.cricket_data.base import ExternalMatch, ExternalTeam
from app.services.cricket_data.sync_service import CricketDataSyncService


def test_ist_utc_midnight_boundary_conversion() -> None:
    """18:29:59 UTC is 23:59:59 IST same day; 18:30:00 UTC flips to next IST day."""
    before_midnight_ist = datetime(2026, 12, 23, 18, 29, 59, tzinfo=timezone.utc)
    at_midnight_ist = datetime(2026, 12, 23, 18, 30, 0, tzinfo=timezone.utc)

    assert ist_date_iso(before_midnight_ist) == "2026-12-23"
    assert ist_date_iso(at_midnight_ist) == "2026-12-24"

    ist_dt = to_ist(at_midnight_ist)
    assert ist_dt.hour == 0
    assert ist_dt.minute == 0
    assert ist_dt.utcoffset() is not None
    assert ist_dt.utcoffset().total_seconds() == 5.5 * 3600

    # Naive datetimes are treated as UTC without losing consistency.
    naive_utc = datetime(2026, 12, 23, 18, 30, 0)
    assert ensure_utc(naive_utc).tzinfo == timezone.utc
    assert ist_date_iso(naive_utc) == "2026-12-24"

    ref = datetime(2026, 12, 23, 19, 0, 0, tzinfo=timezone.utc)  # Dec 24 00:30 IST
    assert is_ist_today(at_midnight_ist, now=ref) is True
    assert is_ist_today(before_midnight_ist, now=ref) is False
    assert is_ist_today(None, now=ref) is False


def test_query_matches_filters_dates_in_ist() -> None:
    """Matches starting at 18:30 UTC Dec 23 belong to 2026-12-24 in IST."""
    service = CricketDataSyncService.__new__(CricketDataSyncService)
    match_dec24_ist = ExternalMatch(
        id="cricketdata:midnight-ist",
        provider="cricketdata",
        provider_match_id="midnight-ist",
        name="India vs Sri Lanka, Test",
        match_status="completed",
        status_text="India won by 5 wickets",
        match_format="ODI",
        category="international",
        is_womens=False,
        tournament_name="Sri Lanka tour of India",
        country="India",
        venue="Wankhede",
        scheduled_at=datetime(2026, 12, 23, 18, 30, 0, tzinfo=timezone.utc),
        home_team=ExternalTeam(name="India", short_name="IND"),
        away_team=ExternalTeam(name="Sri Lanka", short_name="SL"),
        status_confidence="verified",
        source_endpoint="cricScore",
    )
    service._matches_by_id = {match_dec24_ist.id: match_dec24_ist}
    service._quarantined_by_id = {}
    service._last_completed_sync_at = None

    items_23, total_23, _ = service.query_matches(date_prefix="2026-12-23")
    items_24, total_24, _ = service.query_matches(date_prefix="2026-12-24")
    items_range, total_range, _ = service.query_matches(date_from="2026-12-24", date_to="2026-12-24")

    assert total_23 == 0 and items_23 == []
    assert total_24 == 1 and items_24[0].id == match_dec24_ist.id
    assert total_range == 1 and items_range[0].id == match_dec24_ist.id


def test_public_matches_hides_demo_when_simulator_disabled() -> None:
    """When SIMULATOR_ENABLED=false, GET /api/matches excludes id='demo' without deleting rows."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _enable_fks(dbapi_connection, _connection_record) -> None:
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    with SessionLocal() as db:
        t1 = Team(name="Krikbuzz Strikers", short_name="KBS")
        t2 = Team(name="Neon Titans", short_name="NTC")
        db.add_all([t1, t2])
        db.flush()
        db.add(
            Match(
                id="demo",
                home_team_id=t1.id,
                away_team_id=t2.id,
                competition_name="Demo Cup",
                venue="Arena",
                match_status="live",
                current_innings=1,
                scheduled_at=datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc),
            )
        )
        db.add(
            Match(
                id="real-match-row",
                home_team_id=t1.id,
                away_team_id=t2.id,
                competition_name="Series",
                venue="Stadium",
                match_status="scheduled",
                current_innings=1,
                scheduled_at=datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc),
            )
        )
        db.flush()
        db.add(Innings(match_id="demo", innings_number=1, batting_team_id=t1.id, bowling_team_id=t2.id))
        db.add(Innings(match_id="real-match-row", innings_number=1, batting_team_id=t1.id, bowling_team_id=t2.id))
        db.commit()

    def _override():
        with SessionLocal() as db:
            yield db

    app.dependency_overrides[get_db] = _override
    try:
        client = TestClient(app)
        with patch("app.api.matches.get_settings", return_value=Settings(_env_file=None, simulator_enabled=False)):
            hidden = client.get("/api/matches")
        with patch("app.api.matches.get_settings", return_value=Settings(_env_file=None, simulator_enabled=True)):
            shown = client.get("/api/matches")
    finally:
        app.dependency_overrides.clear()
        engine.dispose()

    assert hidden.status_code == 200
    assert [m["id"] for m in hidden.json()] == ["real-match-row"]
    assert shown.status_code == 200
    assert {m["id"] for m in shown.json()} == {"demo", "real-match-row"}
