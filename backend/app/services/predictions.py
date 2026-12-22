"""Over-based run prediction rules, idempotent scoring, and leaderboard queries."""

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.models.ball import Ball
from app.models.innings import Innings
from app.models.match import Match
from app.models.prediction import Prediction
from app.models.user import User
from app.schemas.engagement import (
    LeaderboardEntryResponse,
    LeaderboardResponse,
    PredictionListResponse,
    PredictionResponse,
)
from app.services.matches import MatchNotFoundError


class PredictionClosedError(ValueError):
    """Raised when a prediction window is closed, invalid, or the match is finished."""


class DuplicatePredictionError(ValueError):
    """Raised when the user already submitted a prediction for that innings over."""


@dataclass(frozen=True)
class ScoredPredictionEvent:
    """Represents a newly scored prediction ready to broadcast to match subscribers."""

    match_id: str
    innings_number: int
    target_over_number: int
    actual_runs: int
    scored_count: int


def calculate_prediction_points(predicted_runs: int, actual_runs: int) -> int:
    """Transparent deterministic scoring rubric for over run predictions."""
    diff = abs(predicted_runs - actual_runs)
    if diff == 0:
        return 100
    if diff == 1:
        return 60
    if diff == 2:
        return 35
    if diff <= 4:
        return 15
    return 0


def _compute_open_over(match: Match, active_innings: Innings, balls: list[Ball]) -> int | None:
    """Return the next zero-based over number open for predictions, or None if closed."""
    if match.match_status == "completed" or active_innings.is_completed:
        return None
    if not balls:
        return 0 if match.overs_limit > 0 else None
    max_started_over = max(b.over_number for b in balls)
    next_over = max_started_over + 1
    if next_over >= match.overs_limit:
        return None
    return next_over


def _to_prediction_response(pred: Prediction, innings_number: int) -> PredictionResponse:
    return PredictionResponse(
        id=pred.id,
        match_id=pred.match_id,
        innings_id=pred.innings_id,
        innings_number=innings_number,
        user_id=pred.user_id,
        target_over_number=pred.target_over_number,
        predicted_runs=pred.predicted_runs,
        actual_runs=pred.actual_runs,
        points_awarded=pred.points_awarded,
        status=pred.status,  # type: ignore[arg-type]
        scored_at=pred.scored_at,
        created_at=pred.created_at,
        updated_at=pred.updated_at,
    )


def list_user_predictions(db: Session, match_id: str, user_id: UUID) -> PredictionListResponse:
    """Return the authenticated user's predictions for a match and the next open over."""
    match = (
        db.scalars(
            select(Match)
            .options(joinedload(Match.innings))
            .where(Match.id == match_id)
        )
        .unique()
        .first()
    )
    if match is None:
        raise MatchNotFoundError(f"Match '{match_id}' was not found.")

    innings_num_by_id = {inn.id: inn.innings_number for inn in match.innings}
    active_innings = next(
        (inn for inn in match.innings if inn.innings_number == match.current_innings),
        None,
    )

    open_over: int | None = None
    if active_innings is not None:
        inn_balls = list(
            db.scalars(select(Ball).where(Ball.innings_id == active_innings.id)).all()
        )
        open_over = _compute_open_over(match, active_innings, inn_balls)

    preds = list(
        db.scalars(
            select(Prediction)
            .where(Prediction.match_id == match.id, Prediction.user_id == user_id)
            .order_by(Prediction.created_at.desc(), Prediction.target_over_number.desc())
        ).all()
    )

    return PredictionListResponse(
        match_id=match.id,
        current_innings_number=active_innings.innings_number if active_innings else None,
        open_target_over_number=open_over,
        predictions=[
            _to_prediction_response(p, innings_num_by_id.get(p.innings_id, match.current_innings))
            for p in preds
        ],
    )


def create_prediction(
    db: Session,
    match_id: str,
    user_id: UUID,
    *,
    predicted_runs: int,
    target_over_number: int | None = None,
) -> PredictionResponse:
    """Create a locked prediction for an upcoming over in the active innings."""
    match = (
        db.scalars(
            select(Match)
            .options(joinedload(Match.innings))
            .where(Match.id == match_id)
        )
        .unique()
        .first()
    )
    if match is None:
        raise MatchNotFoundError(f"Match '{match_id}' was not found.")

    active_innings = next(
        (inn for inn in match.innings if inn.innings_number == match.current_innings),
        None,
    )
    if active_innings is None or match.match_status == "completed" or active_innings.is_completed:
        raise PredictionClosedError("Predictions are closed for this match.")

    inn_balls = list(
        db.scalars(select(Ball).where(Ball.innings_id == active_innings.id)).all()
    )
    open_over = _compute_open_over(match, active_innings, inn_balls)
    if open_over is None:
        raise PredictionClosedError("No upcoming overs remain open for predictions.")

    resolved_over = open_over if target_over_number is None else target_over_number
    if resolved_over < open_over:
        raise PredictionClosedError(
            f"Over {resolved_over + 1} has already started or finished."
        )
    if resolved_over >= match.overs_limit:
        raise PredictionClosedError(
            f"Over {resolved_over + 1} exceeds this match's {match.overs_limit}-over limit."
        )

    prediction = Prediction(
        match_id=match.id,
        innings_id=active_innings.id,
        user_id=user_id,
        target_over_number=resolved_over,
        predicted_runs=predicted_runs,
        points_awarded=0,
        status="pending",
    )
    db.add(prediction)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise DuplicatePredictionError(
            f"You already submitted a prediction for Over {resolved_over + 1}."
        ) from exc
    db.refresh(prediction)
    return _to_prediction_response(prediction, active_innings.innings_number)


def score_completed_overs(db: Session, match_id: str) -> list[ScoredPredictionEvent]:
    """Idempotently score pending predictions for any completed overs (or void unbowled ones)."""
    pending = list(
        db.scalars(
            select(Prediction).where(
                Prediction.match_id == match_id,
                Prediction.status == "pending",
            )
        ).all()
    )
    if not pending:
        return []

    innings_ids = {p.innings_id for p in pending}
    innings_rows = list(
        db.scalars(select(Innings).where(Innings.id.in_(innings_ids))).all()
    )
    innings_by_id = {inn.id: inn for inn in innings_rows}

    balls = list(
        db.scalars(select(Ball).where(Ball.innings_id.in_(innings_ids))).all()
    )
    over_runs: dict[tuple[UUID, int], int] = {}
    over_legal_balls: dict[tuple[UUID, int], int] = {}
    over_ball_count: dict[tuple[UUID, int], int] = {}

    for ball in balls:
        key = (ball.innings_id, ball.over_number)
        over_runs[key] = over_runs.get(key, 0) + ball.total_runs
        over_ball_count[key] = over_ball_count.get(key, 0) + 1
        if ball.is_legal_delivery:
            over_legal_balls[key] = over_legal_balls.get(key, 0) + 1

    now = datetime.now(timezone.utc)
    grouped_events: dict[tuple[int, int, int], int] = {}
    changed = False

    for pred in pending:
        inn = innings_by_id.get(pred.innings_id)
        if inn is None:
            continue
        key = (pred.innings_id, pred.target_over_number)
        legal_count = over_legal_balls.get(key, 0)
        total_deliveries = over_ball_count.get(key, 0)

        if legal_count >= 6 or (inn.is_completed and total_deliveries > 0):
            actual = over_runs.get(key, 0)
            pred.actual_runs = actual
            pred.points_awarded = calculate_prediction_points(pred.predicted_runs, actual)
            pred.status = "scored"
            pred.scored_at = now
            changed = True
            ev_key = (inn.innings_number, pred.target_over_number, actual)
            grouped_events[ev_key] = grouped_events.get(ev_key, 0) + 1
        elif inn.is_completed and total_deliveries == 0:
            pred.actual_runs = None
            pred.points_awarded = 0
            pred.status = "void"
            pred.scored_at = now
            changed = True

    if changed:
        db.commit()

    return [
        ScoredPredictionEvent(
            match_id=match_id,
            innings_number=innings_num,
            target_over_number=over_num,
            actual_runs=actual,
            scored_count=count,
        )
        for (innings_num, over_num, actual), count in sorted(grouped_events.items())
    ]


def get_leaderboard(
    db: Session,
    *,
    match_id: str | None = None,
    limit: int = 25,
) -> LeaderboardResponse:
    """Aggregate prediction rankings from scored predictions (no emails exposed)."""
    if match_id is not None:
        exists = db.scalar(select(Match.id).where(Match.id == match_id))
        if exists is None:
            raise MatchNotFoundError(f"Match '{match_id}' was not found.")

    exact_case = case((Prediction.points_awarded == 100, 1), else_=0)
    stmt = (
        select(
            User.id.label("user_id"),
            User.name.label("user_name"),
            func.coalesce(func.sum(Prediction.points_awarded), 0).label("total_points"),
            func.count(Prediction.id).label("scored_predictions"),
            func.coalesce(func.sum(exact_case), 0).label("exact_hits"),
        )
        .join(Prediction, Prediction.user_id == User.id)
        .where(Prediction.status == "scored")
    )
    if match_id is not None:
        stmt = stmt.where(Prediction.match_id == match_id)

    stmt = (
        stmt.group_by(User.id, User.name)
        .order_by(
            func.sum(Prediction.points_awarded).desc(),
            func.sum(exact_case).desc(),
            User.name.asc(),
        )
        .limit(limit)
    )

    rows = db.execute(stmt).all()
    entries = [
        LeaderboardEntryResponse(
            rank=idx,
            user_id=row.user_id,
            user_name=row.user_name,
            total_points=int(row.total_points or 0),
            scored_predictions=int(row.scored_predictions or 0),
            exact_hits=int(row.exact_hits or 0),
        )
        for idx, row in enumerate(rows, start=1)
    ]
    return LeaderboardResponse(match_id=match_id, entries=entries)
