"""Unit tests for PostgreSQL configuration, pooling, migrations, and ORM constraints."""

from datetime import datetime, timezone
import logging
from pathlib import Path
from unittest.mock import MagicMock

from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core.config import (
    Settings,
    format_safe_database_endpoint,
    normalize_sqlalchemy_database_url,
)
from app.db.base import Base
from app.db.migrations import (
    MigrationError,
    apply_migrations,
    compute_sha256,
    discover_sql_scripts,
)
from app.db.session import DatabaseManager
from app.models import Ball, Innings, Match, Team, User

SAMPLE_DB_PASSWORD = "fake_pg_password_never_log"
SAMPLE_DB_URL = (
    f"postgresql://postgres:{SAMPLE_DB_PASSWORD}@db.example.supabase.co:5432/postgres?sslmode=require"
)
REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_sqlite_engine():
    engine = create_engine("sqlite:///:memory:", future=True)

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return engine


def test_database_config_validates_normalizes_and_masks_secret() -> None:
    settings = Settings(_env_file=None, database_url=SAMPLE_DB_URL)

    assert settings.is_database_configured is True
    assert SAMPLE_DB_PASSWORD not in repr(settings)
    assert SAMPLE_DB_PASSWORD not in str(settings.model_dump())

    normalized = settings.get_sqlalchemy_database_url()
    assert normalized is not None
    assert normalized.startswith("postgresql+psycopg2://")
    assert "sslmode=require" in normalized

    assert normalize_sqlalchemy_database_url("postgres://u:p@host:5432/db").startswith(
        "postgresql+psycopg2://"
    )


@pytest.mark.parametrize("raw_value", [None, "", "   "])
def test_database_config_treats_blank_or_missing_url_as_none(raw_value: str | None) -> None:
    settings = Settings(_env_file=None, database_url=raw_value)

    assert settings.database_url is None
    assert settings.is_database_configured is False
    assert settings.get_sqlalchemy_database_url() is None


@pytest.mark.parametrize(
    "invalid_url",
    [
        f"mysql://user:{SAMPLE_DB_PASSWORD}@host:3306/db",
        "sqlite:///local.db",
        "postgresql://",
        f"postgresql://user:{SAMPLE_DB_PASSWORD}@host:badport/db",
    ],
)
def test_database_config_rejects_invalid_urls_without_leaking_secret(
    invalid_url: str,
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, database_url=invalid_url)

    assert SAMPLE_DB_PASSWORD not in str(exc_info.value)


def test_format_safe_database_endpoint_strips_credentials() -> None:
    endpoint = format_safe_database_endpoint(SAMPLE_DB_URL)

    assert endpoint == "db.example.supabase.co:5432/postgres"
    assert SAMPLE_DB_PASSWORD not in endpoint
    assert "postgres:" not in endpoint


def test_database_manager_missing_url_stays_not_configured() -> None:
    factory = MagicMock()
    manager = DatabaseManager(engine_factory=factory)
    settings = Settings(_env_file=None, database_url=None)

    assert manager.initialize(settings) is False
    assert manager.status == "not_configured"
    assert manager.is_connected is False
    factory.assert_not_called()


def test_database_manager_initializes_pool_and_verifies_select_1(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_conn = MagicMock()
    mock_engine = MagicMock()
    mock_engine.connect.return_value.__enter__.return_value = mock_conn
    factory = MagicMock(return_value=mock_engine)
    manager = DatabaseManager(engine_factory=factory)
    settings = Settings(
        _env_file=None,
        database_url=SAMPLE_DB_URL,
        db_pool_size=4,
        db_max_overflow=6,
        db_pool_timeout_seconds=8,
        db_pool_recycle_seconds=900,
        db_connect_timeout_seconds=4,
    )

    with caplog.at_level(logging.INFO, logger="app.db.session"):
        ok = manager.initialize(settings)

    assert ok is True
    assert manager.is_connected is True
    assert manager.status == "connected"
    factory.assert_called_once()
    _, kwargs = factory.call_args
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["pool_size"] == 4
    assert kwargs["max_overflow"] == 6
    assert kwargs["pool_timeout"] == 8
    assert kwargs["pool_recycle"] == 900
    assert kwargs["connect_args"] == {"connect_timeout": 4}
    assert SAMPLE_DB_PASSWORD not in caplog.text
    assert "db.example.supabase.co:5432/postgres" in caplog.text

    manager.dispose()
    manager.dispose()
    mock_engine.dispose.assert_called_once()
    assert manager.status == "disconnected"


def test_database_manager_failure_masks_secret_in_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_engine = MagicMock()
    mock_engine.connect.side_effect = OperationalError(
        "SELECT 1",
        {},
        Exception(f"password auth failed for {SAMPLE_DB_URL}"),
    )
    manager = DatabaseManager(engine_factory=MagicMock(return_value=mock_engine))
    settings = Settings(_env_file=None, database_url=SAMPLE_DB_URL)

    with caplog.at_level(logging.WARNING, logger="app.db.session"):
        ok = manager.initialize(settings)

    assert ok is False
    assert manager.is_connected is False
    assert manager.status == "disconnected"
    assert SAMPLE_DB_PASSWORD not in caplog.text
    assert "OperationalError" in caplog.text


def test_migration_scripts_discovered_and_structured() -> None:
    migrations = discover_sql_scripts(REPO_ROOT / "database" / "migrations")
    seeds = discover_sql_scripts(REPO_ROOT / "database" / "seed")

    assert [s.version for s in migrations] == [
        "0001_initial_schema",
        "0002_balls_innings_match_index",
        "0003_player_tracking_and_simulator",
        "0004_ball_commentary",
        "0005_predictions_and_chat",
        "0006_prediction_bucket_scoring",
        "0007_external_cricket_matches",
        "0008_innings_summaries",
    ]
    assert [s.version for s in seeds] == ["0001_demo_match"]
    assert compute_sha256("a\r\nb\r\n") == compute_sha256("a\nb\n")

    schema_sql = migrations[0].sql
    for table in ("schema_migrations", "users", "teams", "matches", "innings", "balls"):
        assert f"CREATE TABLE IF NOT EXISTS public.{table}" in schema_sql
    assert "ON DELETE RESTRICT" in schema_sql
    assert "ON DELETE CASCADE" not in schema_sql
    assert "ENABLE ROW LEVEL SECURITY" in schema_sql
    assert "uq_balls_match_sequence" in schema_sql
    assert "uq_balls_innings_position" in schema_sql
    assert "enforce_monotonic_ball_sequence" in schema_sql

    index_sql = migrations[1].sql
    assert "CREATE INDEX IF NOT EXISTS idx_balls_innings_id_match_id" in index_sql
    assert "ON public.balls (innings_id, match_id)" in index_sql
    ball_index_names = {idx.name for idx in Ball.__table__.indexes}
    assert "idx_balls_innings_id_match_id" in ball_index_names

    player_sql = migrations[2].sql
    for col in ("striker_name", "non_striker_name", "bowler_name", "is_simulated"):
        assert col in player_sql
    assert "overs_limit" in player_sql


def test_apply_migrations_tracks_versions_detects_tampering_and_rolls_back(
    tmp_path: Path,
) -> None:
    mig_file = tmp_path / "0001_test.sql"
    mig_file.write_text("CREATE TABLE demo (id INTEGER PRIMARY KEY);", encoding="utf-8")

    applied_versions: dict[str, str] = {}
    mock_conn = MagicMock()
    mock_engine = MagicMock()
    mock_engine.begin.return_value.__enter__.return_value = mock_conn
    mock_engine.connect.return_value.__enter__.return_value = mock_conn

    def _execute(stmt, params=None):
        sql = str(stmt)
        if "SELECT version, checksum" in sql:
            result = MagicMock()
            result.all.return_value = list(applied_versions.items())
            return result
        if "INSERT INTO public.schema_migrations" in sql and params:
            applied_versions[params["version"]] = params["checksum"]
        return MagicMock()

    mock_conn.execute.side_effect = _execute

    assert apply_migrations(mock_engine, tmp_path) == ["0001_test"]
    assert apply_migrations(mock_engine, tmp_path) == []

    # Editing an already-applied migration must raise checksum mismatch.
    mig_file.write_text("CREATE TABLE demo (id INTEGER PRIMARY KEY, extra TEXT);", encoding="utf-8")
    with pytest.raises(MigrationError, match="Checksum mismatch"):
        apply_migrations(mock_engine, tmp_path)

    # Restore original checksum and test failing new migration surfaces clear error.
    mig_file.write_text("CREATE TABLE demo (id INTEGER PRIMARY KEY);", encoding="utf-8")
    bad_file = tmp_path / "0002_fail.sql"
    bad_file.write_text("INVALID SQL;", encoding="utf-8")

    def _fail_driver_sql(sql: str) -> None:
        if "INVALID SQL" in sql:
            raise OperationalError("INVALID SQL", {}, Exception("syntax error"))

    mock_conn.exec_driver_sql.side_effect = _fail_driver_sql
    with pytest.raises(MigrationError, match="0002_fail"):
        apply_migrations(mock_engine, tmp_path)
    assert "0002_fail" not in applied_versions


def test_orm_foreign_keys_unique_constraints_and_checks() -> None:
    engine = _make_sqlite_engine()
    scheduled = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)

    with Session(engine) as db:
        team_a = Team(name="Krikbuzz Strikers", short_name="KBS")
        team_b = Team(name="Neon Titans", short_name="NTC")
        db.add_all([team_a, team_b])
        db.commit()

        # Duplicate team short_name (case-insensitive) rejected.
        db.add(Team(name="Other", short_name=" kbs "))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Normalized user email uniqueness + role validation.
        db.add(User(name="Fan One", email="fan@example.com", role="fan"))
        db.commit()
        db.add(User(name="Fan Dup", email=" FAN@EXAMPLE.COM ", role="fan"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
        db.add(User(name="Bad Role", email="bad@example.com", role="owner"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Same home/away team rejected.
        db.add(
            Match(
                id="bad-teams",
                home_team_id=team_a.id,
                away_team_id=team_a.id,
                competition_name="Cup",
                venue="Arena",
                match_status="scheduled",
                scheduled_at=scheduled,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        demo = Match(
            id="demo",
            home_team_id=team_a.id,
            away_team_id=team_b.id,
            competition_name="Krikbuzz Demo Series",
            venue="Krikbuzz Digital Arena",
            match_status="live",
            current_innings=1,
            scheduled_at=scheduled,
        )
        other_match = Match(
            id="other",
            home_team_id=team_b.id,
            away_team_id=team_a.id,
            competition_name="Series",
            venue="Arena 2",
            match_status="scheduled",
            current_innings=1,
            scheduled_at=scheduled,
        )
        db.add_all([demo, other_match])
        db.commit()

        inn1 = Innings(
            match_id="demo",
            innings_number=1,
            batting_team_id=team_a.id,
            bowling_team_id=team_b.id,
        )
        db.add(inn1)
        db.commit()

        # Duplicate innings_number per match rejected.
        db.add(
            Innings(
                match_id="demo",
                innings_number=1,
                batting_team_id=team_b.id,
                bowling_team_id=team_a.id,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Cross-match innings FK mismatch rejected.
        db.add(
            Ball(
                match_id="other",
                innings_id=inn1.id,
                sequence_number=1,
                over_number=0,
                ball_in_over=1,
                batsman_runs=1,
                extras=0,
                total_runs=1,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Valid delivery persists.
        db.add(
            Ball(
                match_id="demo",
                innings_id=inn1.id,
                sequence_number=1,
                over_number=0,
                ball_in_over=1,
                batsman_runs=4,
                extras=0,
                total_runs=4,
                is_legal_delivery=True,
            )
        )
        db.commit()

        # Duplicate sequence_number per match rejected.
        db.add(
            Ball(
                match_id="demo",
                innings_id=inn1.id,
                sequence_number=1,
                over_number=0,
                ball_in_over=2,
                batsman_runs=0,
                extras=0,
                total_runs=0,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Duplicate delivery position per innings rejected.
        db.add(
            Ball(
                match_id="demo",
                innings_id=inn1.id,
                sequence_number=2,
                over_number=0,
                ball_in_over=1,
                batsman_runs=0,
                extras=0,
                total_runs=0,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Illegal extra marked legal rejected.
        db.add(
            Ball(
                match_id="demo",
                innings_id=inn1.id,
                sequence_number=2,
                over_number=0,
                ball_in_over=2,
                batsman_runs=0,
                extras=1,
                total_runs=1,
                extra_type="wide",
                is_legal_delivery=True,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # ON DELETE RESTRICT prevents deleting historical match with innings.
        db.delete(db.get(Match, "demo"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        assert len(db.scalars(select(Ball)).all()) == 1

    engine.dispose()


def test_demo_seed_sql_contains_no_fabricated_balls_and_is_idempotent() -> None:
    seed_sql = (REPO_ROOT / "database" / "seed" / "0001_demo_match.sql").read_text(
        encoding="utf-8"
    )
    assert "'demo'" in seed_sql
    assert "ON CONFLICT" in seed_sql
    assert "INSERT INTO public.balls" not in seed_sql
