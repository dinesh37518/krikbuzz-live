"""Pydantic schemas for public match summaries, details, ball history, and simulation."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TeamSummary(BaseModel):
    """Public team metadata included in match responses."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    short_name: str
    logo_url: str | None = None


class ExtrasBreakdownResponse(BaseModel):
    """Categorized extras run totals derived from persisted balls."""

    wide: int = 0
    no_ball: int = 0
    bye: int = 0
    leg_bye: int = 0
    penalty: int = 0
    other: int = 0
    total: int = 0


class ScorecardResponse(BaseModel):
    """Derived cricket scorecard for an innings."""

    total_runs: int
    batsman_runs: int
    wickets: int
    legal_balls: int
    extras: int
    extras_breakdown: ExtrasBreakdownResponse
    overs: str
    run_rate: float


class InningsScorecardResponse(BaseModel):
    """Per-innings metadata paired with its independently derived scorecard."""

    id: UUID
    innings_number: int
    batting_team: TeamSummary
    bowling_team: TeamSummary
    is_completed: bool
    striker: str | None = None
    non_striker: str | None = None
    bowler: str | None = None
    target_runs: int | None = None
    runs_remaining: int | None = None
    balls_remaining: int | None = None
    required_run_rate: float | None = None
    scorecard: ScorecardResponse


class MatchSummaryResponse(BaseModel):
    """Public landing-page match summary derived from persisted DB rows."""

    id: str
    competition_name: str
    venue: str
    home_team: TeamSummary
    away_team: TeamSummary
    batting_team: TeamSummary | None = None
    match_status: Literal["scheduled", "live", "completed"]
    current_innings: int
    score: int
    wickets: int
    legal_balls: int
    extras: int
    extras_breakdown: ExtrasBreakdownResponse
    overs: str
    run_rate: float
    scheduled_at: datetime


class MatchDetailResponse(MatchSummaryResponse):
    """Detailed match payload including current scorecard and all innings breakdowns."""

    bowling_team: TeamSummary | None = None
    overs_limit: int = 20
    target_runs: int | None = None
    runs_remaining: int | None = None
    balls_remaining: int | None = None
    required_run_rate: float | None = None
    current_scorecard: ScorecardResponse | None = None
    innings: list[InningsScorecardResponse]
    created_at: datetime
    updated_at: datetime


class BallResponse(BaseModel):
    """Single persisted delivery exposed for live feeds and catch-up replay."""

    id: UUID
    match_id: str
    innings_id: UUID
    innings_number: int
    sequence_number: int
    over_number: int
    ball_in_over: int
    striker: str | None = None
    non_striker: str | None = None
    batter: str | None = None
    bowler: str | None = None
    batsman_runs: int
    extras: int
    total_runs: int
    extra_type: str | None = None
    is_wicket: bool
    wicket_type: str | None = None
    is_legal_delivery: bool
    is_simulated: bool = False
    dismissal_details: dict[str, Any] | None = None
    created_at: datetime


class BallHistoryResponse(BaseModel):
    """Response envelope for GET /api/matches/{id}/balls?since={seq}."""

    balls: list[BallResponse]


class SimulateRequest(BaseModel):
    """Admin simulation control request."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["step", "start", "pause", "stop"] = "step"


class SimulateResponse(BaseModel):
    """Result of an admin simulation control action."""

    match_id: str
    action: Literal["step", "start", "pause", "stop"]
    simulator_state: Literal["running", "paused", "stopped"]
    generated: bool = False
    ball: BallResponse | None = None
    scorecard: ScorecardResponse | None = None
    detail: str


class CommentaryItemResponse(BaseModel):
    """Persisted per-ball commentary record with explicit generation status."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    match_id: str
    ball_id: UUID
    sequence_number: int
    status: Literal["pending", "completed", "failed"]
    commentary: str | None = None
    model_name: str | None = None
    attempts: int
    error_category: str | None = None
    created_at: datetime
    updated_at: datetime


class CommentaryHistoryResponse(BaseModel):
    """Response envelope for GET /api/matches/{match_id}/commentary?since={seq}."""

    commentary: list[CommentaryItemResponse]


class AskMatchRequest(BaseModel):
    """Authenticated fan/admin question grounded in stored match data."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=3, max_length=500)

    @field_validator("question")
    @classmethod
    def check_question(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Question must be at least 3 characters long.")
        return cleaned


class AskMatchResponse(BaseModel):
    """Grounded Ask the Match answer response."""

    answer: str


class InningsHighlightItem(BaseModel):
    """One evidence-supported innings highlight (G2)."""

    category: str
    title: str
    detail: str
    evidence: str


class InningsSummaryResponse(BaseModel):
    """Persisted innings-end AI summary with exactly three supported highlights when completed."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    match_id: str
    innings_id: UUID
    innings_number: int
    source_sequence_boundary: int
    final_score: int
    final_wickets: int
    final_overs: str
    overview_text: str | None = None
    highlights: list[InningsHighlightItem]
    status: Literal["completed", "insufficient_data", "failed"]
    model_name: str | None = None
    error_category: str | None = None
    created_at: datetime
    updated_at: datetime
