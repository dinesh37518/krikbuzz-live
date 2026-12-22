"""Pure cricket scorecard calculation helpers derived from persisted ball rows."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

ILLEGAL_EXTRA_TYPES = frozenset({"wide", "no_ball"})
VALID_EXTRA_TYPES = frozenset({"wide", "no_ball", "bye", "leg_bye", "penalty"})


class BallLike(Protocol):
    """Minimal protocol satisfied by ORM Ball records and test doubles."""

    batsman_runs: int
    extras: int
    total_runs: int
    extra_type: str | None
    is_wicket: bool
    is_legal_delivery: bool


class InningsBallLike(BallLike, Protocol):
    """Ball protocol including innings_id for multi-innings separation."""

    innings_id: UUID


@dataclass(frozen=True)
class ExtrasBreakdown:
    """Extras runs grouped by cricket extra category."""

    wide: int = 0
    no_ball: int = 0
    bye: int = 0
    leg_bye: int = 0
    penalty: int = 0
    other: int = 0

    @property
    def total(self) -> int:
        return self.wide + self.no_ball + self.bye + self.leg_bye + self.penalty + self.other


@dataclass(frozen=True)
class ScorecardSummary:
    """Authoritative innings scorecard metrics derived from ball records."""

    total_runs: int
    batsman_runs: int
    wickets: int
    legal_balls: int
    extras: int
    extras_breakdown: ExtrasBreakdown
    overs: str
    run_rate: float


def format_overs(legal_balls: int) -> str:
    """Format legal ball count in cricket notation (e.g., 64 -> '10.4', not '10.67')."""
    if legal_balls < 0:
        raise ValueError("legal_balls must be non-negative.")
    completed_overs, remaining_balls = divmod(legal_balls, 6)
    return f"{completed_overs}.{remaining_balls}"


def calculate_run_rate(total_runs: int, legal_balls: int) -> float:
    """Compute run rate as total_runs / (legal_balls / 6), rounded to 2 decimals."""
    if total_runs < 0 or legal_balls < 0:
        raise ValueError("total_runs and legal_balls must be non-negative.")
    if legal_balls == 0:
        return 0.0
    overs_decimal = legal_balls / 6.0
    return round(total_runs / overs_decimal, 2)


def calculate_scorecard(balls: Iterable[BallLike]) -> ScorecardSummary:
    """Aggregate scorecard totals and extras breakdown from persisted deliveries."""
    total_runs = 0
    batsman_runs = 0
    extras = 0
    wickets = 0
    legal_balls = 0
    wide = 0
    no_ball = 0
    bye = 0
    leg_bye = 0
    penalty = 0
    other_extras = 0

    for ball in balls:
        if ball.batsman_runs < 0 or ball.extras < 0 or ball.total_runs < 0:
            raise ValueError("Ball run values must be non-negative.")
        if ball.total_runs != ball.batsman_runs + ball.extras:
            raise ValueError("Ball total_runs must equal batsman_runs + extras.")
        if ball.extra_type is not None and ball.extra_type not in VALID_EXTRA_TYPES:
            raise ValueError(f"Unsupported extra_type '{ball.extra_type}'.")
        if ball.extra_type in ILLEGAL_EXTRA_TYPES and ball.is_legal_delivery:
            raise ValueError(
                f"Illegal extra_type '{ball.extra_type}' cannot be marked as a legal delivery."
            )

        batsman_runs += ball.batsman_runs
        extras += ball.extras
        total_runs += ball.total_runs

        if ball.extras > 0:
            if ball.extra_type == "wide":
                wide += ball.extras
            elif ball.extra_type == "no_ball":
                no_ball += ball.extras
            elif ball.extra_type == "bye":
                bye += ball.extras
            elif ball.extra_type == "leg_bye":
                leg_bye += ball.extras
            elif ball.extra_type == "penalty":
                penalty += ball.extras
            else:
                other_extras += ball.extras

        if ball.is_legal_delivery:
            legal_balls += 1
        if ball.is_wicket:
            wickets += 1

    breakdown = ExtrasBreakdown(
        wide=wide,
        no_ball=no_ball,
        bye=bye,
        leg_bye=leg_bye,
        penalty=penalty,
        other=other_extras,
    )
    return ScorecardSummary(
        total_runs=total_runs,
        batsman_runs=batsman_runs,
        wickets=wickets,
        legal_balls=legal_balls,
        extras=extras,
        extras_breakdown=breakdown,
        overs=format_overs(legal_balls),
        run_rate=calculate_run_rate(total_runs, legal_balls),
    )


def calculate_innings_scorecards(
    balls: Iterable[InningsBallLike],
) -> dict[UUID, ScorecardSummary]:
    """Compute separate scorecards per innings_id so deliveries never mix across innings."""
    grouped: dict[UUID, list[InningsBallLike]] = defaultdict(list)
    for ball in balls:
        grouped[ball.innings_id].append(ball)
    return {
        innings_id: calculate_scorecard(innings_balls)
        for innings_id, innings_balls in grouped.items()
    }
