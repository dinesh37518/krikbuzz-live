"""Public read-only match endpoints and admin-only demo simulation control."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin, require_authenticated_user
from app.core.config import get_settings
from app.db.session import DatabaseUnavailableError, get_db
from app.models.user import User
from app.schemas.auth import ErrorResponse
from app.schemas.match import (
    AskMatchRequest,
    AskMatchResponse,
    BallHistoryResponse,
    CommentaryHistoryResponse,
    InningsHighlightItem,
    InningsSummaryResponse,
    MatchDetailResponse,
    MatchSummaryResponse,
    SimulateRequest,
    SimulateResponse,
)
from app.services.ai_match import (
    answer_match_question,
    ask_rate_limiter,
    build_match_context,
)
from app.services.gemini import GeminiError, gemini_client
from app.services.innings_summary import (
    InningsNotFoundError,
    generate_innings_summary,
    get_innings_summary,
)
from app.services.matches import (
    MatchNotFoundError,
    get_match_balls,
    get_match_commentary,
    get_match_detail,
    list_public_matches,
    to_ball_response,
    to_scorecard_response,
)
from app.services.predictions import score_completed_overs
from app.services.simulator import (
    DEMO_MATCH_ID,
    SimulationNotAllowedError,
    generate_next_demo_ball,
)
from app.websocket.hub import build_ball_event, live_event_hub
from app.workers.commentary import CommentaryJob, commentary_worker
from app.workers.simulator import demo_simulator_worker

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get(
    "/matches",
    response_model=list[MatchSummaryResponse],
    summary="List persisted matches",
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Database is unavailable.",
        },
    },
)
def get_public_matches(db: Session = Depends(get_db)) -> list[MatchSummaryResponse]:
    """Return persisted public match summaries derived from ball records."""
    try:
        return list_public_matches(db, include_demo=get_settings().simulator_enabled)
    except DatabaseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc
    except SQLAlchemyError as exc:
        logger.warning("Failed to load public matches: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


@router.get(
    "/matches/{match_id}",
    response_model=MatchDetailResponse,
    summary="Get match details and derived innings scorecards",
    responses={
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "Match not found.",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Database is unavailable.",
        },
    },
)
def read_match_detail(
    match_id: str = Path(..., min_length=1, max_length=100, description="Stable match ID (e.g., demo)."),
    db: Session = Depends(get_db),
) -> MatchDetailResponse:
    """Return match metadata, teams, current scorecard, and per-innings breakdowns."""
    try:
        return get_match_detail(db, match_id)
    except MatchNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Match not found.",
        ) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc
    except SQLAlchemyError as exc:
        logger.warning("Failed to load match details: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


@router.get(
    "/matches/{match_id}/balls",
    response_model=BallHistoryResponse,
    summary="Get ball-by-ball history after a sequence number",
    responses={
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "Match not found.",
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid match_id or since sequence value.",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Database is unavailable.",
        },
    },
)
def read_match_balls(
    match_id: str = Path(..., min_length=1, max_length=100, description="Stable match ID (e.g., demo)."),
    since: int = Query(
        default=0,
        ge=0,
        description="Return persisted balls with sequence_number strictly greater than this value.",
    ),
    db: Session = Depends(get_db),
) -> BallHistoryResponse:
    """Return ordered deliveries strictly after the requested sequence number."""
    try:
        return get_match_balls(db, match_id, since=since)
    except MatchNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Match not found.",
        ) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc
    except SQLAlchemyError as exc:
        logger.warning("Failed to load match balls: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


@router.post(
    "/matches/{match_id}/simulate",
    response_model=SimulateResponse,
    summary="Control the demo match ball simulator (admin only)",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "Authentication required.",
        },
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "Admin access required or non-demo match rejected.",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "Demo match not found.",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "Match or current innings is already completed.",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Database or authentication configuration unavailable.",
        },
    },
)
async def simulate_demo_match(
    payload: SimulateRequest,
    match_id: str = Path(..., min_length=1, max_length=100, description="Must be 'demo'."),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> SimulateResponse:
    """Admin-only control endpoint for stepping, starting, pausing, or stopping match 'demo'."""
    if match_id != DEMO_MATCH_ID:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Simulation control is restricted to the demo match.",
        )

    if payload.action == "start":
        started = await demo_simulator_worker.start(get_settings())
        detail = (
            "Demo simulator started."
            if started
            else "Demo simulator is already running."
        )
        return SimulateResponse(
            match_id=match_id,
            action="start",
            simulator_state=demo_simulator_worker.state,
            generated=False,
            detail=detail,
        )

    if payload.action == "pause":
        await demo_simulator_worker.pause()
        return SimulateResponse(
            match_id=match_id,
            action="pause",
            simulator_state=demo_simulator_worker.state,
            generated=False,
            detail="Demo simulator paused.",
        )

    if payload.action == "stop":
        await demo_simulator_worker.stop()
        return SimulateResponse(
            match_id=match_id,
            action="stop",
            simulator_state=demo_simulator_worker.state,
            generated=False,
            detail="Demo simulator stopped.",
        )

    try:
        result = generate_next_demo_ball(
            db,
            match_id,
            min_interval_seconds=None,
            allow_scheduled_start=True,
        )
    except SimulationNotAllowedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Simulation control is restricted to the demo match.",
        ) from exc
    except MatchNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Match not found.",
        ) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.warning("Failed to simulate demo delivery: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc

    if result is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Match or current innings is already completed.",
        )

    ball_resp = to_ball_response(result.ball, result.innings_number)
    # Publish only after PostgreSQL commit inside generate_next_demo_ball succeeded.
    await live_event_hub.publish_ball(match_id, build_ball_event(ball_resp))
    # Score any predictions for overs that just completed.
    try:
        scored_events = score_completed_overs(db, match_id)
        for scored in scored_events:
            await live_event_hub.publish_event(
                scored.match_id,
                {
                    "type": "prediction_scored",
                    "event_id": (
                        f"prediction_scored:{scored.match_id}:"
                        f"{scored.innings_number}:{scored.target_over_number}"
                    ),
                    "match_id": scored.match_id,
                    "innings": scored.innings_number,
                    "over": scored.over,
                    "actual_runs": scored.actual_runs,
                    "actual_bucket": scored.actual_bucket,
                    "scored_count": scored.scored_count,
                },
            )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.warning("Prediction scoring after step failed (%s).", type(exc).__name__)
    # Queue non-blocking AI commentary strictly AFTER live ball publication.
    if get_settings().commentary_enabled:
        commentary_worker.enqueue(
            CommentaryJob(
                match_id=match_id,
                ball_id=result.ball.id,
                sequence_number=result.ball.sequence_number,
            )
        )

    detail_msg = "Simulated demo delivery persisted."
    if result.match_completed:
        detail_msg = "Simulated demo delivery persisted; match completed."
    elif result.innings_completed:
        detail_msg = "Simulated demo delivery persisted; innings completed."

    return SimulateResponse(
        match_id=match_id,
        action="step",
        simulator_state=demo_simulator_worker.state,
        generated=True,
        ball=ball_resp,
        scorecard=to_scorecard_response(result.scorecard),
        detail=detail_msg,
    )


@router.get(
    "/matches/{match_id}/commentary",
    response_model=CommentaryHistoryResponse,
    summary="Get persisted AI commentary ordered by ball sequence",
    responses={
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "Match not found.",
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid match_id or since sequence value.",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Database is unavailable.",
        },
    },
)
def read_match_commentary(
    match_id: str = Path(..., min_length=1, max_length=100, description="Stable match ID (e.g., demo)."),
    since: int = Query(
        default=0,
        ge=0,
        description="Return commentary records with sequence_number strictly greater than this value.",
    ),
    db: Session = Depends(get_db),
) -> CommentaryHistoryResponse:
    """Return persisted commentary records (including status) strictly after since."""
    try:
        return get_match_commentary(db, match_id, since=since)
    except MatchNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Match not found.",
        ) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc
    except SQLAlchemyError as exc:
        logger.warning("Failed to load match commentary: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc


@router.post(
    "/matches/{match_id}/ask",
    response_model=AskMatchResponse,
    summary="Ask the Match AI a question grounded strictly in stored match data",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "Authentication required.",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "Match not found.",
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid or empty/oversized question.",
        },
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "model": ErrorResponse,
            "description": "Rate limit exceeded.",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Database or AI service unavailable.",
        },
    },
)
async def ask_the_match(
    payload: AskMatchRequest,
    match_id: str = Path(..., min_length=1, max_length=100, description="Stable match ID (e.g., demo)."),
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
) -> AskMatchResponse:
    """Answer a match-related question exclusively from verified PostgreSQL records."""
    settings = get_settings()
    allowed = await ask_rate_limiter.allow(
        current_user.id,
        settings.ask_rate_limit_per_minute,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many questions. Please try again in a minute.",
        )

    try:
        context = build_match_context(db, match_id)
    except MatchNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Match not found.",
        ) from exc
    except DatabaseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc
    except SQLAlchemyError as exc:
        logger.warning("Failed to build match context: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc

    try:
        answer = await answer_match_question(
            context,
            payload.question,
            client=gemini_client,
            settings=settings,
        )
    except GeminiError as exc:
        logger.warning("Ask the Match AI failed (%s).", exc.category)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI assistant is currently unavailable.",
        ) from exc

    return AskMatchResponse(answer=answer)


def _to_innings_summary_response(row) -> InningsSummaryResponse:
    return InningsSummaryResponse(
        id=row.id,
        match_id=row.match_id,
        innings_id=row.innings_id,
        innings_number=row.innings_number,
        source_sequence_boundary=row.source_sequence_boundary,
        final_score=row.final_score,
        final_wickets=row.final_wickets,
        final_overs=row.final_overs,
        overview_text=row.overview_text,
        highlights=[
            InningsHighlightItem(**item)
            for item in (row.highlights_json or [])
        ],
        status=row.status,
        model_name=row.model_name,
        error_category=row.error_category,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.get(
    "/matches/{match_id}/innings/{innings_number}/summary",
    response_model=InningsSummaryResponse,
    summary="Get persisted grounded AI innings summary (Bonus G2)",
    responses={
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "Match, innings, or summary not found.",
        },
    },
)
def read_innings_summary(
    match_id: str = Path(..., min_length=1, max_length=100),
    innings_number: int = Path(..., ge=1, le=4),
    db: Session = Depends(get_db),
) -> InningsSummaryResponse:
    """Return the latest persisted innings summary with three evidence-supported highlights."""
    try:
        row = get_innings_summary(db, match_id, innings_number)
    except (MatchNotFoundError, InningsNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Innings summary has not been generated yet.",
        )
    return _to_innings_summary_response(row)


@router.post(
    "/matches/{match_id}/innings/{innings_number}/summary",
    response_model=InningsSummaryResponse,
    summary="Generate and persist a grounded innings summary (Bonus G2, idempotent)",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "Authentication required.",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "Match or innings not found.",
        },
    },
)
async def create_or_refresh_innings_summary(
    match_id: str = Path(..., min_length=1, max_length=100),
    innings_number: int = Path(..., ge=1, le=4),
    _current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
) -> InningsSummaryResponse:
    """Idempotently compute three evidence-supported highlights for the requested innings."""
    settings = get_settings()
    try:
        row = await generate_innings_summary(
            db,
            match_id,
            innings_number,
            client=gemini_client,
            settings=settings,
        )
    except (MatchNotFoundError, InningsNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return _to_innings_summary_response(row)
