"""Authentication HTTP endpoints (signup, login, and current user identity)."""

import time

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.api.dependencies import bearer_scheme, require_authenticated_user
from app.core.config import AuthConfigurationError, get_settings
from app.core.redis import redis_manager
from app.core.security import (
    TokenPayload,
    TokenVerificationError,
    decode_access_token,
    token_revocation_store,
)
from app.db.session import get_db
from app.models.user import User
from app.schemas.auth import (
    AuthResponse,
    ErrorResponse,
    LoginRequest,
    SignupRequest,
    UserPublicResponse,
    WsTicketRequest,
    WsTicketResponse,
)
from app.services.auth import (
    EmailAlreadyExistsError,
    InvalidCredentialsError,
    authenticate_user,
    register_fan,
)
from app.websocket.tickets import WsTicketStoreUnavailableError, ws_ticket_store

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/signup",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new fan account",
    responses={
        status.HTTP_409_CONFLICT: {"model": ErrorResponse, "description": "Email already registered."},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "Invalid input or disallowed fields."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Database or authentication configuration unavailable.",
        },
    },
)
def signup(payload: SignupRequest, db: Session = Depends(get_db)) -> AuthResponse:
    """Create a fan user with an Argon2id password hash and return a signed JWT."""
    try:
        user, token = register_fan(db, payload)
    except AuthConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is unavailable.",
        ) from exc
    except EmailAlreadyExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        ) from exc

    return AuthResponse(token=token, user=UserPublicResponse.model_validate(user))


@router.post(
    "/login",
    response_model=AuthResponse,
    status_code=status.HTTP_200_OK,
    summary="Authenticate and receive a signed JWT",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "Invalid credentials or inactive account.",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Database or authentication configuration unavailable.",
        },
    },
)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> AuthResponse:
    """Verify normalized email/password and return a signed HS256 JWT access token."""
    try:
        user, token = authenticate_user(db, payload)
    except AuthConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is unavailable.",
        ) from exc
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    return AuthResponse(token=token, user=UserPublicResponse.model_validate(user))


@router.get(
    "/me",
    response_model=UserPublicResponse,
    status_code=status.HTTP_200_OK,
    summary="Get the currently authenticated user",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "Missing, invalid, expired, or inactive-user token.",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Database or authentication configuration unavailable.",
        },
    },
)
def read_current_user(
    current_user: User = Depends(require_authenticated_user),
) -> UserPublicResponse:
    """Return the live PostgreSQL profile for the authenticated Bearer token."""
    return UserPublicResponse.model_validate(current_user)


@router.post(
    "/ws-ticket",
    response_model=WsTicketResponse,
    status_code=status.HTTP_200_OK,
    summary="Issue a short-lived single-use WebSocket ticket",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "Authentication required.",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Database or authentication configuration unavailable.",
        },
    },
)
async def issue_ws_ticket(
    payload: WsTicketRequest | None = None,
    current_user: User = Depends(require_authenticated_user),
) -> WsTicketResponse:
    """Mint an opaque single-use ticket so JWTs never appear in WebSocket query strings."""
    settings = get_settings()
    ttl = settings.ws_ticket_ttl_seconds
    match_id = payload.match_id.strip() if payload and payload.match_id else None
    try:
        ticket = await ws_ticket_store.issue(
            user_id=current_user.id,
            role=current_user.role,
            ttl_seconds=ttl,
            match_id=match_id,
        )
    except WsTicketStoreUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WebSocket ticket service is temporarily unavailable.",
        ) from exc
    return WsTicketResponse(ticket=ticket, expires_in=ttl)


@router.post(
    "/logout",
    status_code=status.HTTP_200_OK,
    summary="Revoke the active access token and log out",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "Authentication required.",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Shared Redis revocation store unavailable; retry logout.",
        },
    },
)
async def logout(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    _current_user: User = Depends(require_authenticated_user),
) -> dict[str, str]:
    """Server-side logout: reuses validated token payload and fails closed with HTTP 503 on Redis failure."""
    settings = get_settings()
    token_payload: TokenPayload | None = getattr(request.state, "token_payload", None)
    if token_payload is None and credentials is not None:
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
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

    if token_payload is not None and token_payload.jti:
        if settings.is_redis_configured:
            ttl = max(1, int(token_payload.expires_at - time.time()))
            if not await redis_manager.revoke_jti(token_payload.jti, ttl):
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Shared session revocation is temporarily unavailable; please retry logout.",
                )
        token_revocation_store.revoke(token_payload.jti, token_payload.expires_at)
    return {"status": "logged_out"}
