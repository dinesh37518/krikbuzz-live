"""Lightweight versioned PostgreSQL migration and idempotent seed runner.

Usage (from backend/ with DATABASE_URL configured in environment or backend/.env):
    python -m app.db.migrations status
    python -m app.db.migrations migrate
    python -m app.db.migrations seed
"""

import argparse
from dataclasses import dataclass
import hashlib
from pathlib import Path
import sys

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.db.session import DatabaseManager

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_MIGRATIONS_DIR = REPO_ROOT / "database" / "migrations"
DEFAULT_SEED_DIR = REPO_ROOT / "database" / "seed"

CREATE_HISTORY_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS public.schema_migrations (
    version text PRIMARY KEY,
    checksum text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
);
"""


class MigrationError(RuntimeError):
    """Raised when a migration checksum mismatches or execution fails."""


@dataclass(frozen=True)
class SqlScript:
    """Represents a versioned migration or seed SQL file."""

    version: str
    path: Path
    sql: str
    checksum: str


def compute_sha256(content: str) -> str:
    """Compute a normalized SHA-256 checksum independent of CRLF/LF line endings."""
    normalized = content.replace("\r\n", "\n").encode("utf-8")
    return hashlib.sha256(normalized).hexdigest()


def discover_sql_scripts(directory: Path) -> list[SqlScript]:
    """Return ordered *.sql scripts from the target directory."""
    if not directory.is_dir():
        raise MigrationError(f"SQL directory not found: {directory}")

    scripts: list[SqlScript] = []
    for path in sorted(directory.glob("*.sql")):
        sql = path.read_text(encoding="utf-8")
        if not sql.strip():
            raise MigrationError(f"SQL script is empty: {path.name}")
        scripts.append(
            SqlScript(
                version=path.stem,
                path=path,
                sql=sql,
                checksum=compute_sha256(sql),
            )
        )
    return scripts


def _ensure_history_table(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql(CREATE_HISTORY_TABLE_SQL)


def get_applied_migrations(engine: Engine) -> dict[str, str]:
    """Return mapping of applied migration version -> SHA-256 checksum."""
    _ensure_history_table(engine)
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT version, checksum FROM public.schema_migrations ORDER BY version")
        ).all()
    return {row[0]: row[1] for row in rows}


def apply_migrations(
    engine: Engine,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
) -> list[str]:
    """Apply pending SQL migrations in version order and track them atomically.

    Raises MigrationError if an applied migration file changed or any script fails.
    """
    scripts = discover_sql_scripts(migrations_dir)
    applied = get_applied_migrations(engine)
    newly_applied: list[str] = []

    for script in scripts:
        existing_checksum = applied.get(script.version)
        if existing_checksum is not None:
            if existing_checksum != script.checksum:
                raise MigrationError(
                    f"Checksum mismatch for already-applied migration '{script.version}'. "
                    "Create a new forward migration instead of editing applied files."
                )
            continue

        try:
            with engine.begin() as connection:
                connection.exec_driver_sql(script.sql)
                connection.execute(
                    text(
                        "INSERT INTO public.schema_migrations (version, checksum) "
                        "VALUES (:version, :checksum)"
                    ),
                    {"version": script.version, "checksum": script.checksum},
                )
        except SQLAlchemyError as exc:
            raise MigrationError(
                f"Migration '{script.version}' failed ({type(exc).__name__}); "
                "transaction was rolled back."
            ) from exc

        newly_applied.append(script.version)

    return newly_applied


def apply_seeds(
    engine: Engine,
    seed_dir: Path = DEFAULT_SEED_DIR,
) -> list[str]:
    """Execute idempotent SQL seed scripts in filename order."""
    scripts = discover_sql_scripts(seed_dir)
    executed: list[str] = []

    for script in scripts:
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql(script.sql)
        except SQLAlchemyError as exc:
            raise MigrationError(
                f"Seed script '{script.version}' failed ({type(exc).__name__}); "
                "transaction was rolled back."
            ) from exc
        executed.append(script.version)

    return executed


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage Krikbuzz Live PostgreSQL migrations and idempotent seeds."
    )
    parser.add_argument("command", choices=["status", "migrate", "seed"])
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    settings = get_settings()
    if not settings.is_database_configured:
        print("DATABASE_URL is not configured.", file=sys.stderr)
        return 1

    manager = DatabaseManager()
    if not manager.initialize(settings) or manager.engine is None:
        print("Could not connect to PostgreSQL.", file=sys.stderr)
        return 1

    try:
        if args.command == "status":
            scripts = discover_sql_scripts(DEFAULT_MIGRATIONS_DIR)
            applied = get_applied_migrations(manager.engine)
            for script in scripts:
                state = "applied" if script.version in applied else "pending"
                print(f"{state:8s} {script.version}")
        elif args.command == "migrate":
            applied_now = apply_migrations(manager.engine)
            if applied_now:
                print("Applied migrations:", ", ".join(applied_now))
            else:
                print("No pending migrations.")
        elif args.command == "seed":
            ran = apply_seeds(manager.engine)
            print("Executed seeds:", ", ".join(ran) if ran else "none")
    except MigrationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        manager.dispose()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
