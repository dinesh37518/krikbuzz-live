"""Over-based run-bucket prediction rules (10/3/0), transactional locking, and leaderboards.

Product contract:
- Buckets: '0-5', '6-10', '11+' (ordered indices 0, 1, 2).
- Scoring: exact bucket = 10 pts, adjacent bucket = 3 pts, non-adjacent bucket = 0 pts.
- Submission payload: {'innings': 1, 'over': 2, 'bucket': '6-10'} (1-based innings & over).
- Partial innings-ending over policy: an over is scored ONLY once it reaches 6 legal deliveries.
  If an innings completes before an over reaches 6 legal deliveries (all-out or target chased),
  predictions targeting that incomplete or unbowled over are marked status='void' (0 pts) so
  incomplete overs are never silently scored as full-over totals.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from sqlalchemy import case, func, select, update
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
    PredictionBucket,
    PredictionListResponse,
    PredictionResponse,
)
from app.services.matches import MatchNotFoundError

PREDICTION_BUCKETS: tuple[PredictionBucket, ...] = ("0-5", "6-10", "11+")
_BUCKET_INDEX: dict[str, int] = {"0-5": 0, "6-10": 1, "11+": 2}

EXACT_BUCKET_POINTS = 10
ADJACENT_BUCKET_POINTS = 3
NON_ADJACENT_BUCKET_POINTS = 0


class PredictionClosedError(ValueError):
    """Raised when a prediction window is closed, mismatched, or the match is finished."""


class DuplicatePredictionError(ValueError):
    """Raised when the user already submitted a prediction for that innings and over."""


@dataclass(frozen=True)
class ScoredPredictionEvent:
    """Represents a newly settled over whose predictions committed to PostgreSQL."""

    match_id: str
    innings_number: int
    over: int
    target_over_number: int
    actual_runs: int
    actual_bucket: PredictionBucket
    scored_count: int


def runs_to_bucket(runs: int) -> PredictionBucket:
    """Map total runs scored in a completed over (including extras) to its bucket."""
    if runs < 0:
        raise ValueError("Runs cannot be negative.")
    if runs <= 5:
        return "0-5"
    if runs <= 10:
        return "6-10"
    return "11+"


def calculate_bucket_points(
    predicted_bucket: str,
    actual_bucket: str,
) -> Literal[0, 3, 10]:
    """Score a bucket prediction: exact=10, adjacent=3, non-adjacent=0."""
    if predicted_bucket not in _BUCKET_INDEX or actual_bucket not in _BUCKET_INDEX:
        raise ValueError("Invalid prediction bucket.")
    distance = abs(_BUCKET_INDEX[predicted_bucket] - _BUCKET_INDEX[actual_bucket])
    if distance == 0:
        return EXACT_BUCKET_POINTS
    if distance == 1:
        return ADJACENT_BUCKET_POINTS
    return NON_ADJACENT_BUCKET_POINTS


def _compute_open_over_zero_based(
    match: Match,
    active_innings: Innings,
    balls: list[Ball],
) -> int | None:
    """Return next zero-based over number open for predictions, or None if closed."""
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
        innings=innings_number,
        over=pred.target_over_number + 1,
        user_id=pred.user_id,
        bucket=pred.predicted_bucket,  # type: ignore[arg-type]
        actual_runs=pred.actual_runs,
        actual_bucket=pred.actual_bucket,  # type: ignore[arg-type]
        points_awarded=pred.points_awarded,
        status=pred.status,  # type: ignore[arg-type]
        scored_at=pred.scored_at,
        created_at=pred.created_at,
        updated_at=pred.updated_at,
    )


def list_user_predictions(db: Session, match_id: str, user_id: UUID) -> PredictionListResponse:
    """Return the authenticated user's predictions and the next open 1-based over."""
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

    open_over_1based: int | None = None
    if active_innings is not None:
        inn_balls = list(
            db.scalars(select(Ball).where(Ball.innings_id == active_innings.id)).all()
        )
        open_zero = _compute_open_over_zero_based(match, active_innings, inn_balls)
        open_over_1based = open_zero + 1 if open_zero is not None else None

    preds = list(
        db.scalars(
            select(Prediction)
            .where(Prediction.match_id == match.id, Prediction.user_id == user_id)
            .order_by(Prediction.created_at.desc(), Prediction.target_over_number.desc())
        ).all()
    )

    return PredictionListResponse(
        match_id=match.id,
        current_innings=active_innings.innings_number if active_innings else None,
        open_over=open_over_1based,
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
    innings: int,
    over: int,
    bucket: PredictionBucket,
) -> PredictionResponse:
    """Lock match/innings rows transactionally and persist one bucket prediction."""
    if bucket not in _BUCKET_INDEX:
        raise ValueError("Bucket must be one of '0-5', '6-10', or '11+'.")

    is_postgres = db.get_bind().dialect.name == "postgresql"
    if is_postgres:
        # Serialize against concurrent delivery inserts (simulator locks the same matches row).
        locked_match_id = db.scalar(
            select(Match.id).where(Match.id == match_id).with_for_update()
        )
        if locked_match_id is None:
            raise MatchNotFoundError(f"Match '{match_id}' was not found.")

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

    if innings != active_innings.innings_number:
        raise PredictionClosedError(
            f"Only predictions for the active innings ({active_innings.innings_number}) are accepted."
        )

    if is_postgres:
        db.scalar(
            select(Innings.id).where(Innings.id == active_innings.id).with_for_update()
        )

    inn_balls = list(
        db.scalars(select(Ball).where(Ball.innings_id == active_innings.id)).all()
    )
    open_over_zero = _compute_open_over_zero_based(match, active_innings, inn_balls)
    if open_over_zero is None:
        raise PredictionClosedError("No upcoming overs remain open for predictions.")

    target_over_zero = over - 1
    if target_over_zero < open_over_zero:
        raise PredictionClosedError(f"Over {over} has already started or finished.")
    if target_over_zero >= match.overs_limit:
        raise PredictionClosedError(
            f"Over {over} exceeds this match's {match.overs_limit}-over limit."
        )

    prediction = Prediction(
        match_id=match.id,
        innings_id=active_innings.id,
        user_id=user_id,
        target_over_number=target_over_zero,
        predicted_runs=None,
        predicted_bucket=bucket,
        points_awarded=0,
        status="pending",
    )
    db.add(prediction)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise DuplicatePredictionError(
            f"You already submitted a prediction for Innings {innings}, Over {over}."
        ) from exc
    db.refresh(prediction)
    return _to_prediction_response(prediction, active_innings.innings_number)


def score_completed_overs(db: Session, match_id: str) -> list[ScoredPredictionEvent]:
    """Idempotently settle pending predictions with row locks; never scores partial overs.

    Completed overs (legal_balls >= 6) are scored with 10/3/0 bucket rules.
    Incomplete or unbowled overs when an innings finishes are marked 'void' (0 pts).
    """
    is_postgres = db.get_bind().dialect.name == "postgresql"
    if is_postgres:
        locked_id = db.scalar(
            select(Match.id).where(Match.id == match_id).with_for_update()
        )
        if locked_id is None:
            return []

    stmt = (
        select(Prediction)
        .where(
            Prediction.match_id == match_id,
            Prediction.status == "pending",
        )
        .order_by(Prediction.id.asc())
    )
    if is_postgres:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)

    pending = list(db.scalars(stmt).all())
    if not pending:
        return []

    innings_ids = {p.innings_id for p in pending}
    innings_by_id = {
        inn.id: inn
        for inn in db.scalars(select(Innings).where(Innings.id.in_(innings_ids))).all()
    }
    balls = list(db.scalars(select(Ball).where(Ball.innings_id.in_(innings_ids))).all())

    over_runs: dict[tuple[UUID, int], int] = {}
    over_legal_balls: dict[tuple[UUID, int], int] = {}
    for ball in balls:
        key = (ball.innings_id, ball.over_number)
        over_runs[key] = over_runs.get(key, 0) + ball.total_runs
        if ball.is_legal_delivery:
            over_legal_balls[key] = over_legal_balls.get(key, 0) + 1

    now = datetime.now(timezone.utc)
    grouped_events: dict[tuple[int, int, int, PredictionBucket], int] = {}
    changed = False

    for pred in pending:
        inn = innings_by_id.get(pred.innings_id)
        if inn is None:
            continue
        key = (pred.innings_id, pred.target_over_number)
        legal_count = over_legal_balls.get(key, 0)

        if legal_count >= 6:
            actual = over_runs.get(key, 0)
            bucket = runs_to_bucket(actual)
            pts = calculate_bucket_points(pred.predicted_bucket, bucket)
            # Atomic conditional transition guarantees exactly-once scoring even without FOR UPDATE.
            res = db.execute(
                update(Prediction)
                .where(Prediction.id == pred.id, Prediction.status == "pending")
                .values(
                    actual_runs=actual,
                    actual_bucket=bucket,
                    points_awarded=pts,
                    status="scored",
                    scored_at=now,
                )
            )
            if res.rowcount == 1:
                changed = True
                ev_key = (inn.innings_number, pred.target_over_number, actual, bucket)
                grouped_events[ev_key] = grouped_events.get(ev_key, 0) + 1
        elif inn.is_completed:
            # Explicit product rule: incomplete or unbowled innings-ending overs are voided.
            res = db.execute(
                update(Prediction)
                .where(Prediction.id == pred.id, Prediction.status == "pending")
                .values(
                    actual_runs=None,
                    actual_bucket=None,
                    points_awarded=0,
                    status="void",
                    scored_at=now,
                )
            )
            if res.rowcount == 1:
                changed = True

    if changed:
        db.commit()

    return [
        ScoredPredictionEvent(
            match_id=match_id,
            innings_number=innings_num,
            over=over_num + 1,
            target_over_number=over_num,
            actual_runs=actual,
            actual_bucket=bucket,
            scored_count=count,
        )
        for (innings_num, over_num, actual, bucket), count in sorted(grouped_events.items())
    ]


def get_leaderboard(
    db: Session,
    *,
    match_id: str | None = None,
    limit: int = 25,
) -> LeaderboardResponse:
    """Aggregate prediction rankings from scored predictions (10-pt exact hits, no emails)."""
    if match_id is not None:
        exists = db.scalar(select(Match.id).where(Match.id == match_id))
        if exists is None:
            raise MatchNotFoundError(f"Match '{match_id}' was not found.")

    exact_case = case((Prediction.points_awarded == EXACT_BUCKET_POINTS, 1), else_=0)
    adjacent_case = case((Prediction.points_awarded == ADJACENT_BUCKET_POINTS, 1), else_=0)
    stmt = (
        select(
            User.id.label("user_id"),
            User.name.label("user_name"),
            func.coalesce(func.sum(Prediction.points_awarded), 0).label("total_points"),
            func.count(Prediction.id).label("scored_predictions"),
            func.coalesce(func.sum(exact_case), 0).label("exact_hits"),
            func.coalesce(func.sum(adjacent_case), 0).label("adjacent_hits"),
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
            func.sum(adjacent_case).desc(),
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
            adjacent_hits=int(row.adjacent_hits or 0),
        )
        for idx, row in enumerate(rows, start=1)
    ]
    return LeaderboardResponse(match_id=match_id, entries=entries)
