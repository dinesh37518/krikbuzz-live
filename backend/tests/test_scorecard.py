"""Unit tests for the pure cricket scorecard calculation engine."""

from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest

from app.services.scorecard import (
    calculate_innings_scorecards,
    calculate_run_rate,
    calculate_scorecard,
    format_overs,
)


@dataclass
class FakeBall:
    batsman_runs: int = 0
    extras: int = 0
    total_runs: int | None = None
    extra_type: str | None = None
    is_wicket: bool = False
    is_legal_delivery: bool = True
    innings_id: UUID | None = None

    def __post_init__(self) -> None:
        if self.total_runs is None:
            self.total_runs = self.batsman_runs + self.extras


def test_empty_innings_returns_zeroed_scorecard() -> None:
    summary = calculate_scorecard([])

    assert summary.total_runs == 0
    assert summary.batsman_runs == 0
    assert summary.wickets == 0
    assert summary.legal_balls == 0
    assert summary.extras == 0
    assert summary.extras_breakdown.total == 0
    assert summary.overs == "0.0"
    assert summary.run_rate == 0.0


def test_normal_deliveries_and_boundaries() -> None:
    balls = [
        FakeBall(batsman_runs=0),
        FakeBall(batsman_runs=1),
        FakeBall(batsman_runs=2),
        FakeBall(batsman_runs=3),
        FakeBall(batsman_runs=4),
        FakeBall(batsman_runs=6),
    ]
    summary = calculate_scorecard(balls)

    assert summary.total_runs == 16
    assert summary.batsman_runs == 16
    assert summary.extras == 0
    assert summary.extras_breakdown.total == 0
    assert summary.wickets == 0
    assert summary.legal_balls == 6
    assert summary.overs == "1.0"
    assert summary.run_rate == 16.0


def test_wides_and_no_balls_do_not_increment_legal_balls() -> None:
    balls = [
        FakeBall(batsman_runs=0, extras=1, extra_type="wide", is_legal_delivery=False),
        FakeBall(batsman_runs=0, extras=5, extra_type="wide", is_legal_delivery=False),
        FakeBall(batsman_runs=4, extras=1, extra_type="no_ball", is_legal_delivery=False),
        FakeBall(batsman_runs=2, extras=0, is_legal_delivery=True),
    ]
    summary = calculate_scorecard(balls)

    assert summary.total_runs == 13
    assert summary.batsman_runs == 6
    assert summary.extras == 7
    assert summary.extras_breakdown.wide == 6
    assert summary.extras_breakdown.no_ball == 1
    assert summary.extras_breakdown.total == 7
    assert summary.legal_balls == 1
    assert summary.overs == "0.1"
    assert summary.run_rate == 78.0


def test_byes_leg_byes_and_penalty_extras_breakdown() -> None:
    balls = [
        FakeBall(batsman_runs=0, extras=2, extra_type="bye", is_legal_delivery=True),
        FakeBall(batsman_runs=0, extras=1, extra_type="leg_bye", is_legal_delivery=True),
        FakeBall(batsman_runs=0, extras=5, extra_type="penalty", is_legal_delivery=True),
        FakeBall(batsman_runs=1, extras=1, extra_type=None, is_legal_delivery=True),
    ]
    summary = calculate_scorecard(balls)

    assert summary.total_runs == 10
    assert summary.batsman_runs == 1
    assert summary.extras == 9
    assert summary.extras_breakdown.bye == 2
    assert summary.extras_breakdown.leg_bye == 1
    assert summary.extras_breakdown.penalty == 5
    assert summary.extras_breakdown.other == 1
    assert summary.extras_breakdown.total == 9
    assert summary.legal_balls == 4
    assert summary.overs == "0.4"
    assert summary.run_rate == 15.0


def test_wickets_respect_stored_event_flag() -> None:
    balls = [
        FakeBall(batsman_runs=0, is_wicket=True, is_legal_delivery=True),
        FakeBall(batsman_runs=0, extras=1, extra_type="wide", is_wicket=True, is_legal_delivery=False),
        FakeBall(batsman_runs=1, is_wicket=False, is_legal_delivery=True),
    ]
    summary = calculate_scorecard(balls)

    assert summary.wickets == 2
    assert summary.legal_balls == 2
    assert summary.overs == "0.2"
    assert summary.total_runs == 2
    assert summary.batsman_runs == 1
    assert summary.extras == 1


@pytest.mark.parametrize(
    ("legal_balls", "expected_overs"),
    [
        (0, "0.0"),
        (5, "0.5"),
        (6, "1.0"),
        (7, "1.1"),
        (12, "2.0"),
        (18, "3.0"),
        (64, "10.4"),
    ],
)
def test_multiple_overs_cricket_notation(legal_balls: int, expected_overs: str) -> None:
    balls = [FakeBall(batsman_runs=1) for _ in range(legal_balls)]
    summary = calculate_scorecard(balls)

    assert format_overs(legal_balls) == expected_overs
    assert summary.overs == expected_overs
    assert summary.legal_balls == legal_balls


def test_run_rate_uses_exact_legal_balls_fraction() -> None:
    # 75 runs in 64 legal balls (10.4 overs) = 75 / (64/6) = 7.03125 -> 7.03
    assert calculate_run_rate(75, 64) == 7.03
    assert calculate_run_rate(1, 0) == 0.0


def test_zero_legal_balls_with_extras_has_zero_run_rate() -> None:
    balls = [
        FakeBall(batsman_runs=0, extras=1, extra_type="wide", is_legal_delivery=False),
    ]
    summary = calculate_scorecard(balls)

    assert summary.total_runs == 1
    assert summary.legal_balls == 0
    assert summary.overs == "0.0"
    assert summary.run_rate == 0.0
    assert summary.extras_breakdown.wide == 1


def test_multiple_innings_stay_strictly_separated() -> None:
    inn1_id = uuid4()
    inn2_id = uuid4()
    balls = [
        FakeBall(innings_id=inn1_id, batsman_runs=4, is_legal_delivery=True),
        FakeBall(innings_id=inn2_id, batsman_runs=0, extras=1, extra_type="wide", is_legal_delivery=False),
        FakeBall(innings_id=inn1_id, batsman_runs=6, is_wicket=False, is_legal_delivery=True),
        FakeBall(innings_id=inn2_id, batsman_runs=2, is_wicket=True, is_legal_delivery=True),
    ]
    grouped = calculate_innings_scorecards(balls)  # type: ignore[arg-type]

    assert set(grouped.keys()) == {inn1_id, inn2_id}
    assert grouped[inn1_id].total_runs == 10
    assert grouped[inn1_id].legal_balls == 2
    assert grouped[inn1_id].overs == "0.2"
    assert grouped[inn1_id].wickets == 0
    assert grouped[inn1_id].extras == 0

    assert grouped[inn2_id].total_runs == 3
    assert grouped[inn2_id].batsman_runs == 2
    assert grouped[inn2_id].extras == 1
    assert grouped[inn2_id].extras_breakdown.wide == 1
    assert grouped[inn2_id].legal_balls == 1
    assert grouped[inn2_id].overs == "0.1"
    assert grouped[inn2_id].wickets == 1


def test_rejects_inconsistent_or_invalid_ball_values() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        calculate_scorecard([FakeBall(batsman_runs=-1, extras=0, total_runs=-1)])

    with pytest.raises(ValueError, match="must equal"):
        calculate_scorecard([FakeBall(batsman_runs=4, extras=1, total_runs=4)])

    with pytest.raises(ValueError, match="Unsupported extra_type"):
        calculate_scorecard([FakeBall(batsman_runs=0, extras=1, extra_type="mystery")])

    with pytest.raises(ValueError, match="Illegal extra_type"):
        calculate_scorecard(
            [FakeBall(batsman_runs=0, extras=1, extra_type="wide", is_legal_delivery=True)]
        )
    with pytest.raises(ValueError, match="Illegal extra_type"):
        calculate_scorecard(
            [FakeBall(batsman_runs=0, extras=1, extra_type="no_ball", is_legal_delivery=True)]
        )
