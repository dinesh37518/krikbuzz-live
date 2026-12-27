"""Reusable FastAPI authentication and server-side role authorization dependencies."""

import asyncio
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import AuthConfigurationError, get_settings
from app.core.redis import redis_manager
from app.core.security import (
    TokenVerificationError,
    decode_access_token,
    token_revocation_store,
)
from app.db.session import database_manager, get_db
from app.models.user import User

bearer_scheme = HTTPBearer(
    auto_error=False,
    description="Signed JWT access token passed as Authorization: Bearer <token>.",
)

_WWW_AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}


async def ensure_token_not_revoked(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> None:
    """Check in-memory and shared Redis JWT revocation on the event loop.

    When REDIS_URL is configured, Redis outages fail closed (HTTP 503) instead of
    silently treating an unreachable revocation store as proof that a token is valid.
    When REDIS_URL is not configured (single-instance dev), falls back to process memory.
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        return

    settings = get_settings()
    try:
        token_payload = decode_access_token(credentials.credentials, settings=settings)
    except (AuthConfigurationError, TokenVerificationError):
        return

    if not token_payload.jti:
        return

    if token_revocation_store.is_revoked(token_payload.jti):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked.",
            headers=_WWW_AUTH_HEADERS,
        )

    if not settings.is_redis_configured:
        return

    if not redis_manager.is_connected:
        await redis_manager.ensure_connected(settings)

    revoked = await redis_manager.check_jti_revoked(token_payload.jti)
    if revoked is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication revocation check is temporarily unavailable.",
        )
    if revoked:
        token_revocation_store.revoke(token_payload.jti, token_payload.expires_at)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked.",
            headers=_WWW_AUTH_HEADERS,
        )


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
    _revocation_checked: None = Depends(ensure_token_not_revoked),
) -> User:
    """Validate Bearer JWT and load the live active user record from PostgreSQL.

    Authorization decisions always read role and is_active from PostgreSQL so
    role changes and deactivations take effect immediately.
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers=_WWW_AUTH_HEADERS,
        )

    settings = get_settings()
    try:
        token_payload = decode_access_token(credentials.credentials, settings=settings)
    except AuthConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is unavailable.",
        ) from exc
    except TokenVerificationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token.",
            headers=_WWW_AUTH_HEADERS,
        ) from exc

    if token_revocation_store.is_revoked(token_payload.jti):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked.",
            headers=_WWW_AUTH_HEADERS,
        )

    user = db.get(User, token_payload.user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token.",
            headers=_WWW_AUTH_HEADERS,
        )

    # Cache the validated payload on request.state so downstream handlers (e.g., /logout)
    # reuse it without decoding the same JWT a second time across an expiry boundary.
    request.state.token_payload = token_payload
    return user


def require_authenticated_user(
    current_user: User = Depends(get_current_user),
) -> User:
    """Require any valid, active authenticated user."""
    return current_user


def require_admin(
    current_user: User = Depends(require_authenticated_user),
) -> User:
    """Require the authenticated user's persisted database role to be 'admin'."""
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required.",
        )
    return current_user


def _load_detached_active_user(user_id: UUID) -> User | None:
    """Load an active user in a short-lived session and detach before returning."""
    with database_manager.create_session() as db:
        user = db.get(User, user_id)
        if user is None or not user.is_active:
            return None
        _ = (user.id, user.name, user.role, user.is_active)
        db.expunge(user)
        return user


async def require_authenticated_user_detached(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    _revocation_checked: None = Depends(ensure_token_not_revoked),
) -> User:
    """Authenticate and release the DB connection immediately before async awaits run."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers=_WWW_AUTH_HEADERS,
        )

    settings = get_settings()
    try:
        token_payload = decode_access_token(credentials.credentials, settings=settings)
    except AuthConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is unavailable.",
        ) from exc
    except TokenVerificationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token.",
            headers=_WWW_AUTH_HEADERS,
        ) from exc

    if token_revocation_store.is_revoked(token_payload.jti):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked.",
            headers=_WWW_AUTH_HEADERS,
        )

    user = await asyncio.to_thread(_load_detached_active_user, token_payload.user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token.",
            headers=_WWW_AUTH_HEADERS,
        )

    request.state.token_payload = token_payload
    return user


def get_optional_authenticated_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
    _revocation_checked: None = Depends(ensure_token_not_revoked),
) -> User | None:
    """Return active User when valid Bearer JWT is provided, or None for public reads.

    Allows public visitors to read approved match chat while still enforcing revocation
    and rejecting tampered/expired Bearer tokens when supplied.
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        return None
    return get_current_user(request, credentials, db, _revocation_checked)
