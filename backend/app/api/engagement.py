"""Predictions, leaderboard, fan chat moderation, and admin overview endpoints."""

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from app.api.dependencies import require_admin, require_authenticated_user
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
    PredictionListResponse,
    PredictionResponse,
)
from app.services.chat import (
    ChatMessageNotFoundError,
    chat_rate_limiter,
    list_chat_messages,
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
    summary="List the current user's over predictions for a match",
    tags=["predictions"],
)
def read_my_predictions(
    match_id: str = Path(..., min_length=1, max_length=100),
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
) -> PredictionListResponse:
    """Return the authenticated user's predictions and the currently open over."""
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
    summary="Submit a run prediction for an upcoming over",
    tags=["predictions"],
    responses={
        status.HTTP_409_CONFLICT: {"model": ErrorResponse, "description": "Duplicate or closed prediction window."},
    },
)
def submit_prediction(
    payload: CreatePredictionRequest,
    match_id: str = Path(..., min_length=1, max_length=100),
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
) -> PredictionResponse:
    """Persist one over prediction if the target over has not started."""
    try:
        return create_prediction(
            db,
            match_id,
            current_user.id,
            predicted_runs=payload.predicted_runs,
            target_over_number=payload.target_over_number,
        )
    except MatchNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found.") from exc
    except (PredictionClosedError, DuplicatePredictionError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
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
    """Return server-aggregated prediction rankings for a specific match."""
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
    """Return server-aggregated global prediction rankings."""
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
    summary="Get recent moderated fan chat messages",
    tags=["chat"],
)
def read_match_chat(
    match_id: str = Path(..., min_length=1, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
) -> ChatHistoryResponse:
    """Return approved chat messages for fans, or full moderation history for admins."""
    try:
        return list_chat_messages(
            db,
            match_id,
            limit=limit,
            include_moderated=(current_user.role == "admin"),
        )
    except MatchNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found.") from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("Failed to load chat messages: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


@router.post(
    "/matches/{match_id}/chat",
    response_model=ChatMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Post a moderated fan chat message",
    tags=["chat"],
)
async def post_match_chat(
    payload: CreateChatMessageRequest,
    match_id: str = Path(..., min_length=1, max_length=100),
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
) -> ChatMessageResponse:
    """Rate-limit, moderate, persist, and broadcast an approved chat message."""
    settings = get_settings()
    allowed = await chat_rate_limiter.allow(
        current_user.id,
        settings.chat_rate_limit_per_minute,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Slow down — you are sending messages too quickly.",
        )

    mod_status, mod_reason = await moderate_chat_message(
        payload.body,
        client=gemini_client,
        settings=settings,
    )

    try:
        msg_resp = persist_chat_message(
            db,
            match_id=match_id,
            user=current_user,
            body=payload.body,
            moderation_status=mod_status,
            moderation_reason=mod_reason,
        )
    except MatchNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found.") from exc
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        db.rollback()
        logger.warning("Failed to persist chat message: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc

    # Broadcast strictly after persistence, and only when approved.
    if msg_resp.moderation_status == "approved":
        await live_event_hub.publish_event(
            match_id,
            {
                "type": "chat",
                "match_id": match_id,
                "message": msg_resp.model_dump(mode="json"),
            },
        )

    return msg_resp


@router.patch(
    "/matches/{match_id}/chat/{message_id}",
    response_model=ChatMessageResponse,
    summary="Moderate a fan chat message (admin only)",
    tags=["admin", "chat"],
)
async def moderate_existing_chat_message(
    payload: ModerateChatRequest,
    match_id: str = Path(..., min_length=1, max_length=100),
    message_id: UUID = Path(...),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ChatMessageResponse:
    """Allow an admin to remove or approve a chat message and notify live subscribers."""
    try:
        updated = update_chat_moderation(
            db,
            match_id=match_id,
            message_id=message_id,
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

    if updated.moderation_status == "removed":
        await live_event_hub.publish_event(
            match_id,
            {
                "type": "chat_removed",
                "match_id": match_id,
                "message_id": str(updated.id),
            },
        )
    else:
        await live_event_hub.publish_event(
            match_id,
            {
                "type": "chat",
                "match_id": match_id,
                "message": updated.model_dump(mode="json"),
            },
        )
    return updated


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
    """Return safe readiness flags, counts, and recent moderated chat messages."""
    settings = get_settings()
    try:
        total_matches = int(db.scalar(select(func.count(Match.id))) or 0)
        total_users = int(db.scalar(select(func.count(User.id))) or 0)
        total_predictions = int(db.scalar(select(func.count(Prediction.id))) or 0)
        total_chat = int(db.scalar(select(func.count(ChatMessage.id))) or 0)
        flagged = list(
            db.scalars(
                select(ChatMessage)
                .options(joinedload(ChatMessage.user))
                .where(ChatMessage.moderation_status.in_(["flagged", "removed"]))
                .order_by(ChatMessage.created_at.desc())
                .limit(25)
            ).all()
        )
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
        flagged_or_removed_messages=[
            to_chat_message_response(msg, msg.user) for msg in flagged
        ],
    )
