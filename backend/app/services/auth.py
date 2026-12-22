"""Authentication service backed by PostgreSQL, Argon2id, and signed HS256 JWTs."""

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import (
    create_access_token,
    hash_password,
    normalize_email,
    verify_password,
)
from app.models.user import User
from app.schemas.auth import LoginRequest, SignupRequest


class EmailAlreadyExistsError(ValueError):
    """Raised when attempting to register an email that already exists."""


class InvalidCredentialsError(ValueError):
    """Raised for unknown email, wrong password, or inactive account on login."""


def register_fan(
    db: Session,
    payload: SignupRequest,
    settings: Settings | None = None,
) -> tuple[User, str]:
    """Register a new active fan account and return (user, signed_jwt)."""
    cfg = settings or get_settings()
    # Fail closed before persisting if SECRET_KEY is not configured.
    cfg.require_secret_key()

    normalized_email = normalize_email(str(payload.email))
    existing = db.scalar(
        select(User.id).where(func.lower(func.trim(User.email)) == normalized_email)
    )
    if existing is not None:
        raise EmailAlreadyExistsError("An account with this email already exists.")

    user = User(
        name=payload.name,
        email=normalized_email,
        password_hash=hash_password(payload.password),
        role="fan",
        is_active=True,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise EmailAlreadyExistsError("An account with this email already exists.") from exc

    db.refresh(user)
    token = create_access_token(user_id=user.id, role=user.role, settings=cfg)
    return user, token


def authenticate_user(
    db: Session,
    payload: LoginRequest,
    settings: Settings | None = None,
) -> tuple[User, str]:
    """Authenticate an active user by email/password and return (user, signed_jwt)."""
    cfg = settings or get_settings()
    cfg.require_secret_key()

    normalized_email = normalize_email(str(payload.email))
    user = db.scalar(
        select(User).where(func.lower(func.trim(User.email)) == normalized_email)
    )

    if user is None:
        verify_password(payload.password, None)
        raise InvalidCredentialsError("Invalid email or password.")

    if not verify_password(payload.password, user.password_hash):
        raise InvalidCredentialsError("Invalid email or password.")

    if not user.is_active:
        raise InvalidCredentialsError("Invalid email or password.")

    token = create_access_token(user_id=user.id, role=user.role, settings=cfg)
    return user, token
