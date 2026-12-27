"""Public endpoints for normalized global real cricket data and unified scorecards."""

import asyncio
from dataclasses import asdict
import logging
import time
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import (
    get_optional_authenticated_user,
    require_admin,
    require_authenticated_user_detached,
)
from app.core.config import get_settings
from app.db.session import DatabaseUnavailableError, database_manager, get_db
from app.models.user import User
from app.schemas.auth import ErrorResponse
from app.schemas.cricket_data import (
    ExternalMatchSchema,
    ExternalMatchUpdatesResponse,
    GlobalDiagnosticsResponse,
    GlobalMatchListResponse,
    ManualRefreshResponse,
    MatchAnalyticsResponse,
    ProviderStatusSchema,
    UnifiedScorecardResponse,
)
from app.schemas.engagement import (
    ChatHistoryResponse,
    ChatMessageResponse,
    CreateChatMessageRequest,
    ModerateChatRequest,
    ModerationQueueResponse,
)
from app.services.ai_match import RateLimiterUnavailableError
from app.services.chat import (
    ChatMessageNotFoundError,
    chat_rate_limiter,
    moderate_chat_message,
)
from app.services.cricket_analytics import (
    build_analytics_from_balls,
    build_analytics_from_provider,
)
from app.services.cricket_data import cricket_data_sync_service
from app.services.cricket_data.base import (
    CricketDataCoordinationError,
    CricketDataPersistenceError,
    CricketDataQuotaGuardError,
    CricketDataSyncDisabledError,
    ExternalMatchScorecard,
)
from app.services.external_chat import (
    ExternalChatSchemaMissingError,
    ensure_external_chat_ready,
    list_external_chat_messages,
    list_external_moderation_queue,
    persist_external_chat_message,
    update_external_chat_moderation,
)
from app.services.external_updates import list_external_match_updates
from app.services.gemini import gemini_client
from app.services.matches import MatchNotFoundError, get_match_balls, get_match_detail
from app.websocket.hub import live_event_hub

logger = logging.getLogger(__name__)

router = APIRouter()


def _build_provider_scorecard_response(scorecard: ExternalMatchScorecard) -> UnifiedScorecardResponse:
    """Map a normalized ExternalMatchScorecard to the public UnifiedScorecardResponse shape."""
    cfg = get_settings()
    live_meta = cricket_data_sync_service.get_match(scorecard.match_id, settings=cfg)
    refresh_scheduled, next_refresh_at = cricket_data_sync_service.get_scorecard_refresh_status(
        scorecard.match_id,
        settings=cfg,
    )
    return UnifiedScorecardResponse(
        source="provider",
        match_id=scorecard.match_id,
        provider=scorecard.provider,
        attribution=cricket_data_sync_service.provider.attribution,
        is_demo=False,
        ball_by_ball_available=scorecard.ball_by_ball_available,
        ball_by_ball=list(scorecard.ball_by_ball),
        partnerships=list(scorecard.partnerships),
        toss_info=scorecard.toss_info,
        result_summary=scorecard.result_summary,
        winner=scorecard.winner,
        player_of_the_match=scorecard.player_of_the_match,
        fetched_at=scorecard.fetched_at,
        global_score_fetched_at=live_meta.last_provider_fetch_at if live_meta else None,
        scorecard_behind_live=cricket_data_sync_service.is_scorecard_behind_live(scorecard.match_id),
        scorecard_ahead_of_live=cricket_data_sync_service.is_scorecard_ahead_of_live(scorecard.match_id),
        refresh_scheduled=refresh_scheduled,
        next_refresh_at=next_refresh_at,
        innings=[asdict(inn) for inn in scorecard.innings],
    )


@router.get(
    "/global/status",
    response_model=ProviderStatusSchema,
    summary="Get sanitized real cricket data provider status, quota, and attribution",
    tags=["global-cricket"],
)
def read_provider_status() -> ProviderStatusSchema:
    snap = cricket_data_sync_service.get_status(get_settings())
    return ProviderStatusSchema(**asdict(snap))


@router.get(
    "/global/diagnostics",
    response_model=GlobalDiagnosticsResponse,
    summary="Sanitized refresh scheduler, quota, staleness, and error diagnostics",
    tags=["global-cricket"],
)
def read_global_diagnostics() -> GlobalDiagnosticsResponse:
    return GlobalDiagnosticsResponse(**cricket_data_sync_service.get_diagnostics(get_settings()))


@router.post(
    "/global/refresh",
    response_model=ManualRefreshResponse,
    summary="Admin-only rate-limited manual live refresh backed by the shared single-flight lock",
    tags=["global-cricket"],
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse, "description": "Authentication required."},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse, "description": "Admin access required."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Database or authentication configuration unavailable.",
        },
    },
)
async def trigger_manual_refresh(
    _admin: User = Depends(require_admin),
) -> ManualRefreshResponse:
    result = await cricket_data_sync_service.manual_refresh_live(settings=get_settings())
    return ManualRefreshResponse(**result)


@router.get(
    "/global/matches",
    response_model=GlobalMatchListResponse,
    summary="Query real global cricket matches with filters and pagination",
    tags=["global-cricket"],
)
def read_global_matches(
    response: Response,
    match_status: str | None = Query(default=None, alias="status", max_length=32),
    include_stale_live: bool = Query(default=False),
    category: str | None = Query(default=None, max_length=32),
    match_format: str | None = Query(default=None, alias="format", max_length=16),
    country: str | None = Query(default=None, max_length=80),
    tournament: str | None = Query(default=None, max_length=120),
    date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_from: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_to: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1, le=200),
    page_size: int = Query(default=20, ge=1, le=200),
) -> GlobalMatchListResponse:
    cfg = get_settings()
    matches, total, tournaments = cricket_data_sync_service.query_matches(
        status=match_status,
        include_stale_live=include_stale_live,
        category=category,
        match_format=match_format,
        country=country,
        tournament=tournament,
        date_prefix=date,
        date_from=date_from,
        date_to=date_to,
        q=q,
        page=page,
        page_size=page_size,
        settings=cfg,
    )
    snap = cricket_data_sync_service.get_status(cfg)
    response.headers["Cache-Control"] = "no-store"
    return GlobalMatchListResponse(
        provider_status=ProviderStatusSchema(**asdict(snap)),
        tournaments=tournaments,
        total=total,
        page=page,
        page_size=page_size,
        matches=[ExternalMatchSchema(**asdict(m)) for m in matches],
    )


@router.get(
    "/global/matches/{match_id}",
    response_model=ExternalMatchSchema,
    summary="Get normalized metadata for a real provider match",
    tags=["global-cricket"],
    responses={status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}},
)
def read_global_match_detail(
    response: Response,
    match_id: str = Path(..., min_length=1, max_length=160),
) -> ExternalMatchSchema:
    match = cricket_data_sync_service.get_match(match_id, settings=get_settings())
    if match is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Global match not found in synced cache.",
        )
    response.headers["Cache-Control"] = "no-store"
    return ExternalMatchSchema(**asdict(match))


@router.get(
    "/matches/{match_id}/scorecard",
    response_model=UnifiedScorecardResponse,
    summary="Get cached scorecard for a real match or derived scorecard for the demo match",
    tags=["matches", "global-cricket"],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "Match not found or provider scorecard is not currently cached.",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    },
)
async def read_unified_scorecard(
    response: Response,
    match_id: str = Path(..., min_length=1, max_length=160),
    db: Session = Depends(get_db),
) -> UnifiedScorecardResponse:
    response.headers["Cache-Control"] = "no-store"
    if ":" in match_id:
        # Public requests strictly serve memory/PostgreSQL cache and never call CricketData.
        scorecard = await cricket_data_sync_service.get_scorecard(
            match_id,
            settings=get_settings(),
            allow_provider_fetch=False,
        )
        if scorecard is None:
            match_exists = (
                cricket_data_sync_service.get_match(match_id, settings=get_settings())
                is not None
            )
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    "Scorecard is not currently available."
                    if match_exists
                    else "Match scorecard not found."
                ),
            )
        return _build_provider_scorecard_response(scorecard)

    try:
        detail = get_match_detail(db, match_id)
    except MatchNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Match not found.",
        ) from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to load demo scorecard: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc

    return UnifiedScorecardResponse(
        source="simulator",
        match_id=detail.id,
        provider="demo-simulator",
        attribution="Simulated demo data — not official cricket statistics.",
        is_demo=(detail.id == "demo"),
        ball_by_ball_available=True,
        demo_innings=[inn.model_dump(mode="json") for inn in detail.innings],
    )


@router.post(
    "/matches/{match_id}/scorecard/fetch",
    response_model=UnifiedScorecardResponse,
    summary="Admin-only quota-guarded provider scorecard fetch (single-flight deduplicated)",
    tags=["matches", "global-cricket"],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "model": ErrorResponse,
            "description": "Only external provider match IDs support provider scorecard fetching.",
        },
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse, "description": "Authentication required."},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse, "description": "Admin access required."},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse, "description": "Match scorecard not found."},
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "model": ErrorResponse,
            "description": "Scorecard fetch paused to protect daily CricketData quota.",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Sync disabled, provider unconfigured/unavailable, or auth/DB unavailable.",
        },
    },
)
async def admin_fetch_provider_scorecard(
    match_id: str = Path(..., min_length=1, max_length=160),
    _admin: User = Depends(require_admin),
) -> UnifiedScorecardResponse:
    """Explicit admin-only scorecard fetch; respects CRICKET_SYNC_ENABLED, quota, and locks."""
    if ":" not in match_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Administrative scorecard fetch is only valid for external provider matches.",
        )

    settings = get_settings()
    try:
        scorecard = await cricket_data_sync_service.get_scorecard(
            match_id,
            settings=settings,
            allow_provider_fetch=True,
        )
    except CricketDataSyncDisabledError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except CricketDataCoordinationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except CricketDataPersistenceError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except CricketDataQuotaGuardError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc

    if scorecard is None:
        snap = cricket_data_sync_service.get_status(settings)
        if not snap.is_configured:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="External cricket data provider is not configured.",
            )
        match_exists = (
            cricket_data_sync_service.get_match(match_id, settings=settings) is not None
        )
        if snap.status in {"unavailable", "rate_limited"} or (
            match_exists and snap.status == "stale"
        ):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="External cricket data provider is currently unavailable.",
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Match scorecard not found.",
        )

    return _build_provider_scorecard_response(scorecard)


@router.get(
    "/matches/{match_id}/analytics",
    response_model=MatchAnalyticsResponse,
    summary="Get grounded broadcast-style cricket analytics without spending provider quota",
    tags=["matches", "global-cricket"],
    responses={
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    },
)
def read_match_analytics(
    match_id: str = Path(..., min_length=1, max_length=160),
    db: Session = Depends(get_db),
) -> MatchAnalyticsResponse:
    if ":" in match_id:
        match = cricket_data_sync_service.get_match(match_id, settings=get_settings())
        if match is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Global match not found in synced cache.",
            )
        # Strictly cache-only read — never triggers a 10-hit scorecard fetch.
        cached_sc = cricket_data_sync_service._scorecards_by_id.get(match_id)  # noqa: SLF001
        return build_analytics_from_provider(
            match,
            cached_sc,
            attribution=cricket_data_sync_service.provider.attribution,
        )

    try:
        detail = get_match_detail(db, match_id)
        balls_resp = get_match_balls(db, match_id, since=0)
    except MatchNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Match not found.",
        ) from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to load match analytics: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc

    innings_meta = [
        {
            "innings_number": inn.innings_number,
            "batting_team_name": inn.batting_team.name,
            "target_runs": inn.target_runs,
            "is_completed": inn.is_completed,
        }
        for inn in detail.innings
    ]
    return build_analytics_from_balls(
        match_id=detail.id,
        innings_meta=innings_meta,
        balls=balls_resp.balls,
        overs_limit=detail.overs_limit,
        is_demo=(detail.id == "demo"),
    )


@router.get(
    "/global/matches/{match_id}/updates",
    response_model=ExternalMatchUpdatesResponse,
    summary="Get factual score/status snapshot updates for an external match (not ball-by-ball)",
    tags=["global-cricket"],
    responses={
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    },
)
def read_external_match_updates(
    response: Response,
    match_id: str = Path(..., min_length=1, max_length=160),
    limit: int = Query(default=50, ge=1, le=100),
    before_seq: int | None = Query(default=None, ge=1),
    db: Session = Depends(get_db),
) -> ExternalMatchUpdatesResponse:
    match = cricket_data_sync_service.get_match(match_id, settings=get_settings())
    if match is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Global match not found in synced cache.",
        )
    try:
        response.headers["Cache-Control"] = "no-store"
        return list_external_match_updates(db, match, limit=limit, before_seq=before_seq)
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to load external match updates: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


@router.get(
    "/global/matches/{match_id}/chat",
    response_model=ChatHistoryResponse,
    summary="Get moderated fan chat history for an external match",
    tags=["global-cricket", "chat"],
    responses={
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    },
)
def read_external_match_chat(
    match_id: str = Path(..., min_length=1, max_length=160),
    limit: int = Query(default=50, ge=1, le=200),
    after_seq: int | None = Query(default=None, ge=0),
    before_seq: int | None = Query(default=None, ge=1),
    after_mod_rev: int | None = Query(default=None, ge=0),
    current_user: User | None = Depends(get_optional_authenticated_user),
    db: Session = Depends(get_db),
) -> ChatHistoryResponse:
    if after_seq is not None and before_seq is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Provide either after_seq or before_seq, not both.",
        )
    try:
        return list_external_chat_messages(
            db,
            match_id,
            limit=limit,
            include_moderated=(current_user is not None and current_user.role == "admin"),
            after_seq=after_seq,
            before_seq=before_seq,
            after_mod_rev=after_mod_rev,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except MatchNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="External match not found.",
        ) from exc
    except ExternalChatSchemaMissingError as exc:
        logger.warning("External match chat unavailable for read: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Live match chat is temporarily unavailable. Please check back shortly.",
        ) from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to load external chat messages: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


def _check_external_chat_ready_sync(match_id: str) -> None:
    with database_manager.create_session() as db:
        ensure_external_chat_ready(db, match_id)


def _persist_external_chat_sync(
    *,
    match_id: str,
    user: User,
    body: str,
    moderation_status: str,
    moderation_reason: str | None,
) -> ChatMessageResponse:
    with database_manager.create_session() as db:
        try:
            return persist_external_chat_message(
                db,
                match_id=match_id,
                user=user,
                body=body,
                moderation_status=moderation_status,
                moderation_reason=moderation_reason,
            )
        except Exception:
            db.rollback()
            raise


@router.post(
    "/global/matches/{match_id}/chat",
    response_model=ChatMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Post a moderated fan chat message on an external match",
    tags=["global-cricket", "chat"],
    responses={
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
        status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    },
)
async def post_external_match_chat(
    payload: CreateChatMessageRequest,
    match_id: str = Path(..., min_length=1, max_length=160),
    current_user: User = Depends(require_authenticated_user_detached),
) -> ChatMessageResponse:
    # Release DB connection immediately after pre-check so Redis/Gemini awaits never hold pool slots.
    try:
        await asyncio.to_thread(_check_external_chat_ready_sync, match_id)
    except MatchNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="External match not found.",
        ) from exc
    except ExternalChatSchemaMissingError as exc:
        logger.warning("External match chat unavailable before send: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Live match chat is temporarily unavailable. Please check back shortly.",
        ) from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to verify external chat readiness: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc

    settings = get_settings()
    try:
        allowed, retry_after_seconds = await chat_rate_limiter.check_limit(
            current_user.id,
            settings.chat_rate_limit_max_messages,
            window_seconds=settings.chat_rate_limit_window_seconds,
        )
    except RateLimiterUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Chat rate limiting is temporarily unavailable. Please try again shortly.",
        ) from exc
    if not allowed:
        retry_after = max(1, retry_after_seconds)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Rate limit exceeded — maximum {settings.chat_rate_limit_max_messages} "
                f"messages per {settings.chat_rate_limit_window_seconds} seconds. "
                f"Try again in {retry_after}s."
            ),
            headers={"Retry-After": str(retry_after)},
        )

    mod_status, mod_reason = await moderate_chat_message(
        payload.body,
        client=gemini_client,
        settings=settings,
    )

    try:
        msg_resp = await asyncio.to_thread(
            _persist_external_chat_sync,
            match_id=match_id,
            user=current_user,
            body=payload.body,
            moderation_status=mod_status,
            moderation_reason=mod_reason,
        )
    except MatchNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="External match not found.",
        ) from exc
    except ExternalChatSchemaMissingError as exc:
        logger.warning("External match chat unavailable during persist: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Live match chat is temporarily unavailable. Please check back shortly.",
        ) from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to persist external chat message: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc

    if msg_resp.moderation_status == "rejected":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Message violates live chat guidelines.",
        )

    if msg_resp.moderation_status == "pending_review":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Automated chat moderation is temporarily unavailable. Your message has been held for review.",
        )

    await live_event_hub.publish_event(
        match_id,
        {
            "type": "chat",
            "event_id": f"ext-chat:{msg_resp.id}:approved",
            "match_id": match_id,
            "message": msg_resp.model_dump(mode="json"),
        },
    )
    return msg_resp


@router.patch(
    "/global/matches/{match_id}/chat/{message_id}",
    response_model=ChatMessageResponse,
    summary="Review and moderate an external match fan chat message (admin only, audited)",
    tags=["admin", "global-cricket", "chat"],
)
async def moderate_external_chat_message(
    payload: ModerateChatRequest,
    match_id: str = Path(..., min_length=1, max_length=160),
    message_id: UUID = Path(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ChatMessageResponse:
    try:
        updated = update_external_chat_moderation(
            db,
            match_id=match_id,
            message_id=message_id,
            reviewer_id=admin.id,
            moderation_status=payload.moderation_status,
            moderation_reason=payload.moderation_reason,
        )
    except ChatMessageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="External chat message not found.",
        ) from exc
    except ExternalChatSchemaMissingError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        db.rollback()
        logger.warning("Failed to update external chat moderation: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc

    transition_ts = int(time.time() * 1000)
    if updated.moderation_status in {"rejected", "removed"}:
        removed_event: dict[str, object] = {
            "type": "chat_removed",
            "event_id": f"ext-chat_removed:{updated.id}:{transition_ts}",
            "match_id": match_id,
            "message_id": str(updated.id),
        }
        if updated.moderation_rev is not None:
            removed_event["moderation_rev"] = updated.moderation_rev
        await live_event_hub.publish_event(match_id, removed_event)
    else:
        await live_event_hub.publish_event(
            match_id,
            {
                "type": "chat",
                "event_id": f"ext-chat:{updated.id}:approved:{transition_ts}",
                "match_id": match_id,
                "message": updated.model_dump(mode="json"),
            },
        )
    return updated


@router.get(
    "/global/chat/moderation/queue",
    response_model=ModerationQueueResponse,
    summary="Paginated admin moderation queue for external match chat (admin only)",
    tags=["admin", "global-cricket", "chat"],
)
def read_external_moderation_queue(
    status_filter: Literal["all", "pending_review", "flagged", "rejected", "removed", "approved"] = Query(
        default="all",
        alias="status",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    match_id: str | None = Query(default=None, min_length=1, max_length=160),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ModerationQueueResponse:
    try:
        return list_external_moderation_queue(
            db,
            status_filter=status_filter,
            page=page,
            page_size=page_size,
            match_id=match_id,
        )
    except ExternalChatSchemaMissingError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to load external moderation queue: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc
