"""Restricted operator CLI to bootstrap or promote an admin user in PostgreSQL.

Never exposed as a public HTTP endpoint and never uses hardcoded credentials.

Usage (from backend/ with DATABASE_URL configured in backend/.env):
    python -m app.db.bootstrap_admin --email admin@example.com --name "Match Admin"
"""

import argparse
import getpass
import sys

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password, normalize_email, validate_password_policy
from app.db.session import DatabaseManager
from app.models.user import User


def bootstrap_admin_user(
    db: Session,
    *,
    email: str,
    name: str,
    password: str,
) -> tuple[User, bool]:
    """Create a new admin user or promote an existing user to admin safely.

    Returns (user, created_flag). Never prints or returns password hashes.
    """
    normalized_email = normalize_email(email)
    cleaned_name = name.strip()
    if not normalized_email or "@" not in normalized_email:
        raise ValueError("A valid email address is required.")
    if not cleaned_name:
        raise ValueError("Name cannot be blank.")
    validate_password_policy(password)

    existing = db.scalar(
        select(User).where(func.lower(func.trim(User.email)) == normalized_email)
    )
    if existing is not None:
        existing.name = cleaned_name
        existing.password_hash = hash_password(password)
        existing.role = "admin"
        existing.is_active = True
        db.commit()
        db.refresh(existing)
        return existing, False

    user = User(
        name=cleaned_name,
        email=normalized_email,
        password_hash=hash_password(password),
        role="admin",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user, True


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Securely create or promote a Krikbuzz Live admin account."
    )
    parser.add_argument("--email", required=True, help="Admin email address.")
    parser.add_argument("--name", required=True, help="Admin display name.")
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read password from stdin instead of interactive prompt.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    settings = get_settings()
    if not settings.is_database_configured:
        print("DATABASE_URL is not configured.", file=sys.stderr)
        return 1

    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Admin password: ")
        confirm = getpass.getpass("Confirm admin password: ")
        if password != confirm:
            print("Passwords do not match.", file=sys.stderr)
            return 1

    manager = DatabaseManager()
    if not manager.initialize(settings) or manager.engine is None:
        print("Could not connect to PostgreSQL.", file=sys.stderr)
        return 1

    try:
        with manager.create_session() as db:
            user, created = bootstrap_admin_user(
                db,
                email=args.email,
                name=args.name,
                password=password,
            )
            action = "Created" if created else "Updated"
            print(f"{action} admin user: {user.email} (id={user.id})")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        manager.dispose()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
