"""Reusable FastAPI authentication and server-side role authorization dependencies."""

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import AuthConfigurationError, get_settings
from app.core.security import TokenVerificationError, decode_access_token
from app.db.session import get_db
from app.models.user import User

bearer_scheme = HTTPBearer(
    auto_error=False,
    description="Signed JWT access token passed as Authorization: Bearer <token>.",
)

_WWW_AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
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

    user = db.get(User, token_payload.user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token.",
            headers=_WWW_AUTH_HEADERS,
        )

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
