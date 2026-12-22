"""Transactional cricket ball simulator strictly scoped to the demo match.

Uses clearly labelled fictional demo rosters and marks every generated delivery
with is_simulated=True. On PostgreSQL, coordinates across multiple backend
instances using transaction-level advisory locks (compatible with Supavisor
transaction pooling) plus a persisted interval check against the latest ball.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import random
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, joinedload

from app.models.ball import Ball
from app.models.innings import Innings
from app.models.match import Match
from app.services.matches import MatchNotFoundError
from app.services.scorecard import ILLEGAL_EXTRA_TYPES, ScorecardSummary, calculate_scorecard

DEMO_MATCH_ID = "demo"

# Clearly labelled fictional demo rosters (used ONLY for match id='demo').
DEMO_ROSTERS: dict[str, dict[str, tuple[str, ...]]] = {
    "KBS": {
        "batters": (
            "Aarav Demo",
            "Vihaan Demo",
            "Rohan Demo",
            "Kabir Demo",
            "Arjun Demo",
            "Dev Demo",
            "Karan Demo",
            "Nikhil Demo",
            "Siddharth Demo",
            "Pranav Demo",
            "Raghav Demo",
        ),
        "bowlers": (
            "Vikram Demo",
            "Raghav Demo",
            "Pranav Demo",
            "Siddharth Demo",
            "Nikhil Demo",
        ),
    },
    "NTC": {
        "batters": (
            "Ishan Demo",
            "Reyansh Demo",
            "Aditya Demo",
            "Manav Demo",
            "Harsh Demo",
            "Tarun Demo",
            "Yash Demo",
            "Deepak Demo",
            "Surya Demo",
            "Kunal Demo",
            "Varun Demo",
        ),
        "bowlers": (
            "Varun Demo",
            "Kunal Demo",
            "Surya Demo",
            "Deepak Demo",
            "Tarun Demo",
        ),
    },
}

_FALLBACK_BATTERS = tuple(f"Demo Batter {i}" for i in range(1, 12))
_FALLBACK_BOWLERS = tuple(f"Demo Bowler {i}" for i in range(1, 6))

_WICKET_TYPES = ("bowled", "caught", "lbw", "run_out", "stumped")


class SimulationNotAllowedError(PermissionError):
    """Raised when simulation is requested for a non-demo match."""


class SimulationConflictError(RuntimeError):
    """Raised when a manual step cannot run because the match/innings is complete."""


@dataclass(frozen=True)
class DeliveryOutcome:
    """Validated single delivery outcome before persistence."""

    batsman_runs: int = 0
    extras: int = 0
    extra_type: str | None = None
    is_wicket: bool = False
    wicket_type: str | None = None
    is_legal_delivery: bool = True

    @property
    def total_runs(self) -> int:
        return self.batsman_runs + self.extras


@dataclass(frozen=True)
class SimulationStepResult:
    """Result returned after committing a simulated demo delivery."""

    ball: Ball
    innings_number: int
    scorecard: ScorecardSummary
    innings_completed: bool
    match_completed: bool


OutcomeGenerator = Callable[[random.Random], DeliveryOutcome]


def _validate_outcome(outcome: DeliveryOutcome) -> None:
    if outcome.batsman_runs < 0 or outcome.extras < 0 or outcome.total_runs < 0:
        raise ValueError("Delivery run values must be non-negative.")
    if outcome.extra_type in ILLEGAL_EXTRA_TYPES and outcome.is_legal_delivery:
        raise ValueError(f"'{outcome.extra_type}' cannot be marked as a legal delivery.")
    if outcome.wicket_type is not None and not outcome.is_wicket:
        raise ValueError("wicket_type requires is_wicket=True.")


def choose_demo_outcome(rng: random.Random) -> DeliveryOutcome:
    """Sample a weighted, cricket-law-valid delivery outcome."""
    roll = rng.random()

    if roll < 0.28:
        return DeliveryOutcome(batsman_runs=0, is_legal_delivery=True)
    if roll < 0.56:
        return DeliveryOutcome(batsman_runs=1, is_legal_delivery=True)
    if roll < 0.67:
        return DeliveryOutcome(batsman_runs=2, is_legal_delivery=True)
    if roll < 0.70:
        return DeliveryOutcome(batsman_runs=3, is_legal_delivery=True)
    if roll < 0.80:
        return DeliveryOutcome(batsman_runs=4, is_legal_delivery=True)
    if roll < 0.85:
        return DeliveryOutcome(batsman_runs=6, is_legal_delivery=True)
    if roll < 0.90:
        # Wide (occasionally extra runs ran on a wide)
        wide_extras = 1 if rng.random() < 0.85 else rng.choice((2, 5))
        return DeliveryOutcome(
            batsman_runs=0,
            extras=wide_extras,
            extra_type="wide",
            is_legal_delivery=False,
        )
    if roll < 0.93:
        # No-ball (may include runs off the bat)
        bat_runs = rng.choice((0, 1, 2, 4, 6))
        return DeliveryOutcome(
            batsman_runs=bat_runs,
            extras=1,
            extra_type="no_ball",
            is_legal_delivery=False,
        )
    if roll < 0.95:
        return DeliveryOutcome(
            batsman_runs=0,
            extras=rng.choice((1, 2, 4)),
            extra_type="bye",
            is_legal_delivery=True,
        )
    if roll < 0.97:
        return DeliveryOutcome(
            batsman_runs=0,
            extras=rng.choice((1, 2, 4)),
            extra_type="leg_bye",
            is_legal_delivery=True,
        )
    return DeliveryOutcome(
        batsman_runs=0,
        extras=0,
        is_wicket=True,
        wicket_type=rng.choice(_WICKET_TYPES),
        is_legal_delivery=True,
    )


def _get_roster(team_short_name: str) -> dict[str, tuple[str, ...]]:
    roster = DEMO_ROSTERS.get(team_short_name.strip().upper())
    if roster is not None:
        return roster
    return {"batters": _FALLBACK_BATTERS, "bowlers": _FALLBACK_BOWLERS}


def _ensure_crease_state(innings: Innings) -> tuple[str, str, str, int]:
    batting_roster = _get_roster(innings.batting_team.short_name)["batters"]
    bowling_roster = _get_roster(innings.bowling_team.short_name)["bowlers"]

    striker = innings.striker_name or batting_roster[0]
    non_striker = innings.non_striker_name or batting_roster[1]
    bowler = innings.bowler_name or bowling_roster[0]
    next_idx = innings.next_batter_index if innings.next_batter_index >= 2 else 2

    innings.striker_name = striker
    innings.non_striker_name = non_striker
    innings.bowler_name = bowler
    innings.next_batter_index = next_idx
    return striker, non_striker, bowler, next_idx


def _next_bowler(bowling_short_name: str, current_bowler: str) -> str:
    bowlers = _get_roster(bowling_short_name)["bowlers"]
    if len(bowlers) <= 1:
        return current_bowler
    if current_bowler in bowlers:
        idx = bowlers.index(current_bowler)
        return bowlers[(idx + 1) % len(bowlers)]
    return bowlers[0]


def _should_rotate_strike(outcome: DeliveryOutcome) -> bool:
    if outcome.is_wicket:
        return False
    if outcome.extra_type == "wide":
        # Rotate only on additional runs beyond the 1-run wide penalty.
        return max(outcome.extras - 1, 0) % 2 == 1
    if outcome.extra_type in {"bye", "leg_bye"}:
        return outcome.extras % 2 == 1
    # Normal delivery or no-ball: rotate on odd runs off the bat.
    return outcome.batsman_runs % 2 == 1


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _try_acquire_pg_advisory_lock(db: Session, match_id: str) -> bool:
    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        return True
    acquired = db.execute(
        text("SELECT pg_try_advisory_xact_lock(hashtext(:lock_key))"),
        {"lock_key": f"krikbuzz-sim:{match_id}"},
    ).scalar_one()
    return bool(acquired)


def generate_next_demo_ball(
    db: Session,
    match_id: str = DEMO_MATCH_ID,
    *,
    rng: random.Random | None = None,
    outcome_generator: OutcomeGenerator = choose_demo_outcome,
    min_interval_seconds: float | None = None,
    allow_scheduled_start: bool = False,
) -> SimulationStepResult | None:
    """Generate, validate, and atomically persist one simulated delivery for match 'demo'.

    Returns None when another instance holds the lock, interval has not elapsed,
    or the match/innings is already completed.
    """
    if match_id != DEMO_MATCH_ID:
        raise SimulationNotAllowedError("Simulation is restricted to match id 'demo'.")

    if not _try_acquire_pg_advisory_lock(db, match_id):
        return None

    if db.get_bind().dialect.name == "postgresql":
        # Lock only the base matches row; PostgreSQL disallows FOR UPDATE on outer joins.
        locked_id = db.scalar(
            select(Match.id).where(Match.id == match_id).with_for_update()
        )
        if locked_id is None:
            raise MatchNotFoundError(f"Match '{match_id}' was not found.")

    match = db.scalars(
        select(Match)
        .options(
            joinedload(Match.innings).joinedload(Innings.batting_team),
            joinedload(Match.innings).joinedload(Innings.bowling_team),
        )
        .where(Match.id == match_id)
    ).unique().first()
    if match is None:
        raise MatchNotFoundError(f"Match '{match_id}' was not found.")
    if match.match_status == "completed":
        return None
    if match.match_status == "scheduled":
        if not allow_scheduled_start:
            return None
        match.match_status = "live"

    if min_interval_seconds is not None and min_interval_seconds > 0:
        last_created_at = db.scalar(
            select(func.max(Ball.created_at)).where(Ball.match_id == match.id)
        )
        if last_created_at is not None:
            elapsed = (datetime.now(timezone.utc) - _ensure_utc(last_created_at)).total_seconds()
            if elapsed < max(min_interval_seconds - 0.25, 0.0):
                return None

    sorted_innings = sorted(match.innings, key=lambda item: item.innings_number)
    active_innings = next(
        (inn for inn in sorted_innings if inn.innings_number == match.current_innings),
        None,
    )
    if active_innings is None or active_innings.is_completed:
        return None

    striker, non_striker, bowler, next_batter_idx = _ensure_crease_state(active_innings)

    existing_innings_balls = list(
        db.scalars(
            select(Ball)
            .where(Ball.innings_id == active_innings.id)
            .order_by(Ball.sequence_number.asc())
        ).all()
    )
    pre_scorecard = calculate_scorecard(existing_innings_balls)

    max_seq = db.scalar(select(func.max(Ball.sequence_number)).where(Ball.match_id == match.id))
    next_seq = (int(max_seq) if max_seq is not None else 0) + 1

    over_number = pre_scorecard.legal_balls // 6
    deliveries_in_over = sum(1 for b in existing_innings_balls if b.over_number == over_number)
    ball_in_over = deliveries_in_over + 1

    outcome = outcome_generator(rng or random.Random())
    _validate_outcome(outcome)

    dismissal_details: dict[str, Any] | None = None
    if outcome.is_wicket:
        dismissal_details = {
            "kind": outcome.wicket_type or "bowled",
            "dismissed_batter": striker,
            "simulated": True,
        }

    ball = Ball(
        match_id=match.id,
        innings_id=active_innings.id,
        sequence_number=next_seq,
        over_number=over_number,
        ball_in_over=ball_in_over,
        batsman_runs=outcome.batsman_runs,
        extras=outcome.extras,
        total_runs=outcome.total_runs,
        extra_type=outcome.extra_type,
        is_wicket=outcome.is_wicket,
        wicket_type=outcome.wicket_type,
        is_legal_delivery=outcome.is_legal_delivery,
        striker_name=striker,
        non_striker_name=non_striker,
        bowler_name=bowler,
        is_simulated=True,
        dismissal_details=dismissal_details,
        created_at=datetime.now(timezone.utc),
    )
    db.add(ball)
    db.flush()

    post_scorecard = calculate_scorecard([*existing_innings_balls, ball])
    active_innings.total_runs = post_scorecard.total_runs
    active_innings.wickets = post_scorecard.wickets
    active_innings.legal_balls = post_scorecard.legal_balls
    active_innings.extras = post_scorecard.extras

    # 1. Wicket replacement
    if outcome.is_wicket and post_scorecard.wickets < 10:
        batting_roster = _get_roster(active_innings.batting_team.short_name)["batters"]
        if next_batter_idx < len(batting_roster):
            striker = batting_roster[next_batter_idx]
            next_batter_idx += 1
        else:
            striker = f"Demo Batter {next_batter_idx + 1}"
            next_batter_idx += 1

    # 2. Odd-run strike rotation
    if _should_rotate_strike(outcome):
        striker, non_striker = non_striker, striker

    # 3. Over completion: end-of-over strike change and bowler rotation
    if outcome.is_legal_delivery and post_scorecard.legal_balls % 6 == 0:
        striker, non_striker = non_striker, striker
        bowler = _next_bowler(active_innings.bowling_team.short_name, bowler)

    active_innings.striker_name = striker
    active_innings.non_striker_name = non_striker
    active_innings.bowler_name = bowler
    active_innings.next_batter_index = next_batter_idx

    # 4. Innings & match completion rules
    all_out = post_scorecard.wickets >= 10
    overs_complete = post_scorecard.legal_balls >= match.overs_limit * 6
    target_chased = (
        active_innings.target_runs is not None
        and post_scorecard.total_runs >= active_innings.target_runs
    )

    innings_completed = all_out or overs_complete or target_chased
    match_completed = False
    if innings_completed:
        active_innings.is_completed = True
        next_innings = next(
            (inn for inn in sorted_innings if inn.innings_number == active_innings.innings_number + 1),
            None,
        )
        if next_innings is not None:
            match.current_innings = next_innings.innings_number
            next_innings.target_runs = post_scorecard.total_runs + 1
            _ensure_crease_state(next_innings)
        else:
            match.match_status = "completed"
            match_completed = True

    innings_number = active_innings.innings_number
    db.commit()
    db.refresh(ball)

    return SimulationStepResult(
        ball=ball,
        innings_number=innings_number,
        scorecard=post_scorecard,
        innings_completed=innings_completed,
        match_completed=match_completed,
    )
