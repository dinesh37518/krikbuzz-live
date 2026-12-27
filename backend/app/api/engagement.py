"""Predictions, leaderboard, fail-closed fan chat moderation, and admin overview endpoints."""

import asyncio
import logging
import time
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from app.api.dependencies import (
    get_optional_authenticated_user,
    require_admin,
    require_authenticated_user,
    require_authenticated_user_detached,
)
from app.core.config import get_settings
from app.core.redis import redis_manager
from app.db.session import DatabaseUnavailableError, database_manager, get_db
from app.models.chat import ChatMessage
from app.models.match import Match
from app.models.prediction import Prediction
from app.models.user import User
from app.schemas.auth import ErrorResponse
from app.schemas.engagement import (
    AdminOverviewResponse,
    ChatHistoryResponse,
    ChatMessageResponse,
    CreateChatMessageRequest,
    CreatePredictionRequest,
    LeaderboardResponse,
    ModerateChatRequest,
    ModerationQueueResponse,
    PredictionListResponse,
    PredictionResponse,
)
from app.services.ai_match import RateLimiterUnavailableError
from app.services.chat import (
    ChatMessageNotFoundError,
    chat_rate_limiter,
    ensure_chat_match_exists,
    list_chat_messages,
    list_moderation_queue,
    moderate_chat_message,
    persist_chat_message,
    to_chat_message_response,
    update_chat_moderation,
)
from app.services.gemini import gemini_client
from app.services.matches import MatchNotFoundError
from app.services.predictions import (
    DuplicatePredictionError,
    PredictionClosedError,
    create_prediction,
    get_leaderboard,
    list_user_predictions,
)
from app.websocket.hub import live_event_hub
from app.workers.simulator import demo_simulator_worker

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get(
    "/matches/{match_id}/predictions",
    response_model=PredictionListResponse,
    summary="List the current user's bucket predictions for a match",
    tags=["predictions"],
)
def read_my_predictions(
    match_id: str = Path(..., min_length=1, max_length=100),
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
) -> PredictionListResponse:
    """Return the authenticated user's predictions and the next open 1-based over."""
    try:
        return list_user_predictions(db, match_id, current_user.id)
    except MatchNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found.") from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to load predictions: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


@router.post(
    "/matches/{match_id}/predictions",
    response_model=PredictionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a bucket prediction {'innings':1,'over':2,'bucket':'6-10'}",
    tags=["predictions"],
    responses={
        status.HTTP_409_CONFLICT: {"model": ErrorResponse, "description": "Duplicate or closed prediction window."},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "Invalid bucket or legacy payload rejected."},
    },
)
def submit_prediction(
    payload: CreatePredictionRequest,
    match_id: str = Path(..., min_length=1, max_length=100),
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
) -> PredictionResponse:
    """Persist one bucket prediction if the target over has not started."""
    try:
        return create_prediction(
            db,
            match_id,
            current_user.id,
            innings=payload.innings,
            over=payload.over,
            bucket=payload.bucket,
        )
    except MatchNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found.") from exc
    except (PredictionClosedError, DuplicatePredictionError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        db.rollback()
        logger.warning("Failed to create prediction: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


@router.get(
    "/matches/{match_id}/leaderboard",
    response_model=LeaderboardResponse,
    summary="Get the prediction leaderboard for a match",
    tags=["leaderboard"],
)
def read_match_leaderboard(
    match_id: str = Path(..., min_length=1, max_length=100),
    limit: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
) -> LeaderboardResponse:
    """Return server-aggregated prediction rankings for a specific match (10/3/0)."""
    try:
        return get_leaderboard(db, match_id=match_id, limit=limit)
    except MatchNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found.") from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to load match leaderboard: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


@router.get(
    "/leaderboard",
    response_model=LeaderboardResponse,
    summary="Get the global prediction leaderboard across all matches",
    tags=["leaderboard"],
)
def read_global_leaderboard(
    limit: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
) -> LeaderboardResponse:
    """Return server-aggregated global prediction rankings (10/3/0)."""
    try:
        return get_leaderboard(db, match_id=None, limit=limit)
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to load global leaderboard: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


@router.get(
    "/matches/{match_id}/chat",
    response_model=ChatHistoryResponse,
    summary="Get match chat history with monotonic cursor pagination and removal tombstones",
    tags=["chat"],
)
def read_match_chat(
    match_id: str = Path(..., min_length=1, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    after_seq: int | None = Query(default=None, ge=0),
    before_seq: int | None = Query(default=None, ge=1),
    after_mod_rev: int | None = Query(default=None, ge=0),
    current_user: User | None = Depends(get_optional_authenticated_user),
    db: Session = Depends(get_db),
) -> ChatHistoryResponse:
    """Return approved messages publicly (plus UUID-only removal tombstones on catch-up)."""
    if after_seq is not None and before_seq is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Provide either after_seq or before_seq, not both.",
        )
    try:
        return list_chat_messages(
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
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found.") from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to load chat messages: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


def _check_chat_match_exists_sync(match_id: str) -> None:
    with database_manager.create_session() as db:
        ensure_chat_match_exists(db, match_id)


def _persist_chat_message_sync(
    *,
    match_id: str,
    user: User,
    body: str,
    moderation_status: str,
    moderation_reason: str | None,
) -> ChatMessageResponse:
    with database_manager.create_session() as db:
        try:
            return persist_chat_message(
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
    "/matches/{match_id}/chat",
    response_model=ChatMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Post a fan chat message (201 approved, 422 rejected, 503 held for review)",
    tags=["chat"],
    responses={
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "model": ErrorResponse,
            "description": "Message rejected by content moderation or invalid input.",
        },
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "model": ErrorResponse,
            "description": "Per-user chat rate limit exceeded.",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Automated moderation unavailable; message quarantined for admin review.",
        },
    },
)
async def post_match_chat(
    payload: CreateChatMessageRequest,
    match_id: str = Path(..., min_length=1, max_length=100),
    current_user: User = Depends(require_authenticated_user_detached),
) -> ChatMessageResponse:
    """Rate-limit, moderate (fail-closed), persist, and broadcast approved chat only."""
    try:
        await asyncio.to_thread(_check_chat_match_exists_sync, match_id)
    except MatchNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found.") from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to verify chat match existence: %s", type(exc).__name__)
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
            _persist_chat_message_sync,
            match_id=match_id,
            user=current_user,
            body=payload.body,
            moderation_status=mod_status,
            moderation_reason=mod_reason,
        )
    except MatchNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found.") from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to persist chat message: %s", type(exc).__name__)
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

    # Only approved messages are broadcast, strictly after database commit.
    await live_event_hub.publish_event(
        match_id,
        {
            "type": "chat",
            "event_id": f"chat:{msg_resp.id}:approved",
            "match_id": match_id,
            "message": msg_resp.model_dump(mode="json"),
        },
    )
    return msg_resp


@router.patch(
    "/matches/{match_id}/chat/{message_id}",
    response_model=ChatMessageResponse,
    summary="Review and moderate a fan chat message (admin only, audited)",
    tags=["admin", "chat"],
)
async def moderate_existing_chat_message(
    payload: ModerateChatRequest,
    match_id: str = Path(..., min_length=1, max_length=100),
    message_id: UUID = Path(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ChatMessageResponse:
    """Allow an admin to approve, reject, or remove a message with server-side auditing."""
    try:
        updated = update_chat_moderation(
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
            detail="Chat message not found.",
        ) from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        db.rollback()
        logger.warning("Failed to update chat moderation: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc

    transition_ts = int(time.time() * 1000)
    if updated.moderation_status in {"rejected", "removed"}:
        removed_event: dict[str, object] = {
            "type": "chat_removed",
            "event_id": f"chat_removed:{updated.id}:{transition_ts}",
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
                "event_id": f"chat:{updated.id}:approved:{transition_ts}",
                "match_id": match_id,
                "message": updated.model_dump(mode="json"),
            },
        )
    return updated


@router.get(
    "/admin/moderation/queue",
    response_model=ModerationQueueResponse,
    summary="Paginated admin moderation queue prioritizing pending_review (admin only)",
    tags=["admin", "chat"],
)
def read_admin_moderation_queue(
    status_filter: Literal["all", "pending_review", "flagged", "rejected", "removed", "approved"] = Query(
        default="all",
        alias="status",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    match_id: str | None = Query(default=None, min_length=1, max_length=100),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ModerationQueueResponse:
    """Return a paginated, deterministically ordered moderation queue for admins only."""
    try:
        return list_moderation_queue(
            db,
            status_filter=status_filter,
            page=page,
            page_size=page_size,
            match_id=match_id,
        )
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to load moderation queue: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


@router.get(
    "/admin/overview",
    response_model=AdminOverviewResponse,
    summary="Get sanitized operational status and moderation queue (admin only)",
    tags=["admin"],
)
def read_admin_overview(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminOverviewResponse:
    """Return safe readiness flags, counts, and prioritized first page of moderation queue."""
    settings = get_settings()
    try:
        total_matches = int(db.scalar(select(func.count(Match.id))) or 0)
        total_users = int(db.scalar(select(func.count(User.id))) or 0)
        total_predictions = int(db.scalar(select(func.count(Prediction.id))) or 0)
        total_chat = int(db.scalar(select(func.count(ChatMessage.id))) or 0)
        queue = list_moderation_queue(db, status_filter="all", page=1, page_size=50)
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to load admin overview: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc

    return AdminOverviewResponse(
        simulator_state=demo_simulator_worker.state,
        database_connected=database_manager.is_connected,
        redis_connected=redis_manager.is_connected,
        gemini_configured=settings.gemini_api_key is not None,
        websocket_connections=live_event_hub.connection_count,
        total_matches=total_matches,
        total_users=total_users,
        total_predictions=total_predictions,
        total_chat_messages=total_chat,
        pending_review_count=queue.pending_review_count,
        moderation_queue_total=queue.total,
        flagged_or_removed_messages=queue.items,
    )
