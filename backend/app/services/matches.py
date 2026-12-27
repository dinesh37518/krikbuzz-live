"""Query services for public match summaries, match details, and ball-by-ball history."""

from uuid import UUID

from sqlalchemy import case, select
from sqlalchemy.orm import Session, joinedload

from app.models.ball import Ball
from app.models.commentary import BallCommentary
from app.models.innings import Innings
from app.models.match import Match
from app.schemas.match import (
    BallHistoryResponse,
    BallResponse,
    CommentaryHistoryResponse,
    CommentaryItemResponse,
    ExtrasBreakdownResponse,
    InningsScorecardResponse,
    MatchDetailResponse,
    MatchSummaryResponse,
    ScorecardResponse,
    TeamSummary,
)
from app.services.scorecard import (
    ScorecardSummary,
    calculate_innings_scorecards,
    calculate_scorecard,
)


class MatchNotFoundError(LookupError):
    """Raised when a requested match ID does not exist in PostgreSQL."""


def to_scorecard_response(summary: ScorecardSummary) -> ScorecardResponse:
    """Convert an internal ScorecardSummary dataclass to its API schema."""
    breakdown = summary.extras_breakdown
    return ScorecardResponse(
        total_runs=summary.total_runs,
        batsman_runs=summary.batsman_runs,
        wickets=summary.wickets,
        legal_balls=summary.legal_balls,
        extras=summary.extras,
        extras_breakdown=ExtrasBreakdownResponse(
            wide=breakdown.wide,
            no_ball=breakdown.no_ball,
            bye=breakdown.bye,
            leg_bye=breakdown.leg_bye,
            penalty=breakdown.penalty,
            other=breakdown.other,
            total=breakdown.total,
        ),
        overs=summary.overs,
        run_rate=summary.run_rate,
    )


def to_ball_response(ball: Ball, innings_number: int) -> BallResponse:
    """Convert an ORM Ball row into its API response using dedicated player columns."""
    details = ball.dismissal_details if isinstance(ball.dismissal_details, dict) else None
    return BallResponse(
        id=ball.id,
        match_id=ball.match_id,
        innings_id=ball.innings_id,
        innings_number=innings_number,
        sequence_number=ball.sequence_number,
        over_number=ball.over_number,
        ball_in_over=ball.ball_in_over,
        striker=ball.striker_name,
        non_striker=ball.non_striker_name,
        batter=ball.striker_name,
        bowler=ball.bowler_name,
        batsman_runs=ball.batsman_runs,
        extras=ball.extras,
        total_runs=ball.total_runs,
        extra_type=ball.extra_type,
        is_wicket=ball.is_wicket,
        wicket_type=ball.wicket_type,
        is_legal_delivery=ball.is_legal_delivery,
        is_simulated=ball.is_simulated,
        dismissal_details=details,
        created_at=ball.created_at,
    )


def list_public_matches(db: Session, *, include_demo: bool = True) -> list[MatchSummaryResponse]:
    """Return all persisted matches with live scorecards derived from ball records.

    Uses batched queries (no N+1 per-match ball lookups). When include_demo is
    False, the internal demo simulator match is excluded from public listings.
    """
    status_order = case(
        (Match.match_status == "live", 0),
        (Match.match_status == "scheduled", 1),
        else_=2,
    )

    stmt = (
        select(Match)
        .options(
            joinedload(Match.home_team),
            joinedload(Match.away_team),
            joinedload(Match.innings).joinedload(Innings.batting_team),
        )
        .order_by(status_order, Match.scheduled_at.asc(), Match.id.asc())
    )
    if not include_demo:
        stmt = stmt.where(Match.id != "demo")

    matches = list(db.scalars(stmt).unique().all())
    if not matches:
        return []

    current_innings_by_match: dict[str, Innings] = {}
    innings_ids: list[UUID] = []
    for match in matches:
        active_innings = next(
            (inn for inn in match.innings if inn.innings_number == match.current_innings),
            None,
        )
        if active_innings is not None:
            current_innings_by_match[match.id] = active_innings
            innings_ids.append(active_innings.id)

    scorecards_by_innings: dict[UUID, ScorecardSummary] = {}
    if innings_ids:
        balls = db.scalars(
            select(Ball)
            .where(Ball.innings_id.in_(innings_ids))
            .order_by(Ball.innings_id.asc(), Ball.sequence_number.asc())
        ).all()
        scorecards_by_innings = calculate_innings_scorecards(balls)

    empty_scorecard = calculate_scorecard(())
    summaries: list[MatchSummaryResponse] = []
    for match in matches:
        active_innings = current_innings_by_match.get(match.id)
        if active_innings is not None:
            sc = scorecards_by_innings.get(active_innings.id, empty_scorecard)
            batting_team = TeamSummary.model_validate(active_innings.batting_team)
        else:
            sc = empty_scorecard
            batting_team = None

        sc_resp = to_scorecard_response(sc)
        summaries.append(
            MatchSummaryResponse(
                id=match.id,
                competition_name=match.competition_name,
                venue=match.venue,
                home_team=TeamSummary.model_validate(match.home_team),
                away_team=TeamSummary.model_validate(match.away_team),
                batting_team=batting_team,
                match_status=match.match_status,  # type: ignore[arg-type]
                current_innings=match.current_innings,
                score=sc_resp.total_runs,
                wickets=sc_resp.wickets,
                legal_balls=sc_resp.legal_balls,
                extras=sc_resp.extras,
                extras_breakdown=sc_resp.extras_breakdown,
                overs=sc_resp.overs,
                run_rate=sc_resp.run_rate,
                scheduled_at=match.scheduled_at,
            )
        )

    return summaries


def get_match_detail(db: Session, match_id: str) -> MatchDetailResponse:
    """Return full details and independently derived innings scorecards for one match."""
    match = db.scalars(
        select(Match)
        .options(
            joinedload(Match.home_team),
            joinedload(Match.away_team),
            joinedload(Match.innings).joinedload(Innings.batting_team),
            joinedload(Match.innings).joinedload(Innings.bowling_team),
        )
        .where(Match.id == match_id)
    ).unique().first()
    if match is None:
        raise MatchNotFoundError(f"Match '{match_id}' was not found.")

    balls = db.scalars(
        select(Ball)
        .where(Ball.match_id == match.id)
        .order_by(Ball.sequence_number.asc())
    ).all()
    scorecards_by_innings = calculate_innings_scorecards(balls)
    empty_scorecard = calculate_scorecard(())

    innings_responses: list[InningsScorecardResponse] = []
    active_innings: Innings | None = None
    active_scorecard_resp: ScorecardResponse | None = None
    active_chase: tuple[int | None, int | None, int | None, float | None] = (None, None, None, None)

    for inn in sorted(match.innings, key=lambda item: item.innings_number):
        sc_resp = to_scorecard_response(scorecards_by_innings.get(inn.id, empty_scorecard))
        runs_rem: int | None = None
        balls_rem: int | None = None
        req_rr: float | None = None
        if inn.target_runs is not None:
            runs_rem = max(0, inn.target_runs - sc_resp.total_runs)
            total_balls_limit = max(0, match.overs_limit * 6)
            balls_rem = max(0, total_balls_limit - sc_resp.legal_balls)
            if not inn.is_completed and runs_rem > 0 and balls_rem > 0:
                req_rr = round(runs_rem / (balls_rem / 6.0), 2)
            elif runs_rem == 0:
                req_rr = 0.0
        innings_responses.append(
            InningsScorecardResponse(
                id=inn.id,
                innings_number=inn.innings_number,
                batting_team=TeamSummary.model_validate(inn.batting_team),
                bowling_team=TeamSummary.model_validate(inn.bowling_team),
                is_completed=inn.is_completed,
                striker=inn.striker_name,
                non_striker=inn.non_striker_name,
                bowler=inn.bowler_name,
                target_runs=inn.target_runs,
                runs_remaining=runs_rem,
                balls_remaining=balls_rem,
                required_run_rate=req_rr,
                scorecard=sc_resp,
            )
        )
        if inn.innings_number == match.current_innings:
            active_innings = inn
            active_scorecard_resp = sc_resp
            active_chase = (inn.target_runs, runs_rem, balls_rem, req_rr)

    effective_sc = active_scorecard_resp or to_scorecard_response(empty_scorecard)
    batting_team = TeamSummary.model_validate(active_innings.batting_team) if active_innings else None
    bowling_team = TeamSummary.model_validate(active_innings.bowling_team) if active_innings else None

    return MatchDetailResponse(
        id=match.id,
        competition_name=match.competition_name,
        venue=match.venue,
        home_team=TeamSummary.model_validate(match.home_team),
        away_team=TeamSummary.model_validate(match.away_team),
        batting_team=batting_team,
        bowling_team=bowling_team,
        match_status=match.match_status,  # type: ignore[arg-type]
        current_innings=match.current_innings,
        overs_limit=match.overs_limit,
        target_runs=active_chase[0],
        runs_remaining=active_chase[1],
        balls_remaining=active_chase[2],
        required_run_rate=active_chase[3],
        score=effective_sc.total_runs,
        wickets=effective_sc.wickets,
        legal_balls=effective_sc.legal_balls,
        extras=effective_sc.extras,
        extras_breakdown=effective_sc.extras_breakdown,
        overs=effective_sc.overs,
        run_rate=effective_sc.run_rate,
        scheduled_at=match.scheduled_at,
        current_scorecard=active_scorecard_resp,
        innings=innings_responses,
        created_at=match.created_at,
        updated_at=match.updated_at,
    )


def get_match_balls(db: Session, match_id: str, since: int = 0) -> BallHistoryResponse:
    """Return ordered deliveries for match_id with sequence_number strictly greater than since."""
    exists = db.scalar(select(Match.id).where(Match.id == match_id))
    if exists is None:
        raise MatchNotFoundError(f"Match '{match_id}' was not found.")

    rows = db.execute(
        select(Ball, Innings.innings_number)
        .join(Innings, Ball.innings_id == Innings.id)
        .where(Ball.match_id == match_id, Ball.sequence_number > since)
        .order_by(Ball.sequence_number.asc())
    ).all()

    return BallHistoryResponse(
        balls=[to_ball_response(ball, innings_number) for ball, innings_number in rows]
    )


def get_match_commentary(
    db: Session,
    match_id: str,
    since: int = 0,
) -> CommentaryHistoryResponse:
    """Return ordered commentary rows for match_id with sequence_number > since."""
    exists = db.scalar(select(Match.id).where(Match.id == match_id))
    if exists is None:
        raise MatchNotFoundError(f"Match '{match_id}' was not found.")

    rows = db.scalars(
        select(BallCommentary)
        .where(
            BallCommentary.match_id == match_id,
            BallCommentary.sequence_number > since,
        )
        .order_by(BallCommentary.sequence_number.asc())
    ).all()

    return CommentaryHistoryResponse(
        commentary=[CommentaryItemResponse.model_validate(row) for row in rows]
    )
