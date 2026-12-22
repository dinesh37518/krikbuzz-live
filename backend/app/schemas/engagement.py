"""Pydantic schemas for over predictions, leaderboards, fan chat, and admin overview."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CreatePredictionRequest(BaseModel):
    """Submit a run prediction for an upcoming over in the current innings."""

    model_config = ConfigDict(extra="forbid")

    target_over_number: int | None = Field(
        default=None,
        ge=0,
        le=49,
        description="Zero-based target over index (e.g., 0 = Over 1). Defaults to the next open over.",
    )
    predicted_runs: int = Field(ge=0, le=60, description="Predicted total runs (including extras) in that over.")


class PredictionResponse(BaseModel):
    """Persisted user over prediction."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    match_id: str
    innings_id: UUID
    innings_number: int
    user_id: UUID
    target_over_number: int
    predicted_runs: int
    actual_runs: int | None = None
    points_awarded: int
    status: Literal["pending", "scored", "void"]
    scored_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PredictionListResponse(BaseModel):
    """User's predictions plus current server-side open over window metadata."""

    match_id: str
    current_innings_number: int | None = None
    open_target_over_number: int | None = None
    predictions: list[PredictionResponse]


class LeaderboardEntryResponse(BaseModel):
    """Public aggregated prediction ranking entry (never exposes email or credentials)."""

    rank: int
    user_id: UUID
    user_name: str
    total_points: int
    scored_predictions: int
    exact_hits: int


class LeaderboardResponse(BaseModel):
    """Aggregated match or global prediction leaderboard."""

    match_id: str | None = None
    entries: list[LeaderboardEntryResponse]


class CreateChatMessageRequest(BaseModel):
    """Submit a fan chat message for a match."""

    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, max_length=400)

    @field_validator("body")
    @classmethod
    def sanitize_body(cls, value: str) -> str:
        cleaned = " ".join(value.replace("\r", " ").replace("\n", " ").split()).strip()
        if not cleaned:
            raise ValueError("Message cannot be empty.")
        return cleaned


class ChatMessageResponse(BaseModel):
    """Public-safe chat message payload."""

    id: UUID
    match_id: str
    user_id: UUID
    user_name: str
    user_role: Literal["fan", "admin"]
    body: str
    moderation_status: Literal["approved", "flagged", "removed"]
    moderation_reason: str | None = None
    created_at: datetime


class ChatHistoryResponse(BaseModel):
    """Ordered fan chat history for a match."""

    match_id: str
    messages: list[ChatMessageResponse]


class ModerateChatRequest(BaseModel):
    """Admin moderation update for a fan chat message."""

    model_config = ConfigDict(extra="forbid")

    moderation_status: Literal["approved", "removed"]
    moderation_reason: str | None = Field(default=None, max_length=200)


class AdminOverviewResponse(BaseModel):
    """Sanitized operational overview for the admin dashboard (no secrets)."""

    simulator_state: Literal["running", "paused", "stopped"]
    database_connected: bool
    redis_connected: bool
    gemini_configured: bool
    websocket_connections: int
    total_matches: int
    total_users: int
    total_predictions: int
    total_chat_messages: int
    flagged_or_removed_messages: list[ChatMessageResponse]
