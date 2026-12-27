"""Pydantic schemas for bucket-based over predictions, leaderboards, chat, and admin overview."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

PredictionBucket = Literal["0-5", "6-10", "11+"]
ChatModerationStatus = Literal["approved", "pending_review", "flagged", "rejected", "removed"]


class CreatePredictionRequest(BaseModel):
    """Submit a bucket prediction for an upcoming over: {'innings':1,'over':2,'bucket':'6-10'}."""

    model_config = ConfigDict(extra="forbid")

    innings: int = Field(ge=1, le=2, description="1-based innings number (must match current innings).")
    over: int = Field(ge=1, le=50, description="1-based display over number (e.g., over=2 targets balls.over_number=1).")
    bucket: PredictionBucket = Field(description="Predicted run bucket: '0-5', '6-10', or '11+'.")


class PredictionResponse(BaseModel):
    """Persisted user over-bucket prediction."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    match_id: str
    innings_id: UUID
    innings: int
    over: int
    user_id: UUID
    bucket: PredictionBucket
    actual_runs: int | None = None
    actual_bucket: PredictionBucket | None = None
    points_awarded: int
    status: Literal["pending", "scored", "void"]
    scored_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PredictionListResponse(BaseModel):
    """User's predictions plus current server-side open over window metadata."""

    match_id: str
    current_innings: int | None = None
    open_over: int | None = None
    predictions: list[PredictionResponse]


class LeaderboardEntryResponse(BaseModel):
    """Public aggregated prediction ranking entry (never exposes email or credentials)."""

    rank: int
    user_id: UUID
    user_name: str
    total_points: int
    scored_predictions: int
    exact_hits: int
    adjacent_hits: int = 0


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
    moderation_status: ChatModerationStatus
    moderation_reason: str | None = None
    reviewed_by: UUID | None = None
    reviewed_at: datetime | None = None
    created_at: datetime
    seq: int | None = None
    moderation_rev: int | None = None


class ChatRemovalTombstone(BaseModel):
    """UUID-only removal tombstone paired with its exact moderation revision."""

    id: UUID
    moderation_rev: int


class ChatHistoryResponse(BaseModel):
    """Ordered fan chat history with independent seq and moderation_rev cursors."""

    match_id: str
    messages: list[ChatMessageResponse]
    has_more: bool = False
    has_more_messages: bool = False
    has_more_mod_changes: bool = False
    oldest_seq: int | None = None
    latest_seq: int | None = None
    latest_mod_rev: int | None = None
    removed_message_ids: list[UUID] = Field(default_factory=list)
    removed_tombstones: list[ChatRemovalTombstone] = Field(default_factory=list)
    cursor_supported: bool = False


class ModerateChatRequest(BaseModel):
    """Admin moderation decision for a chat message."""

    model_config = ConfigDict(extra="forbid")

    moderation_status: Literal["approved", "rejected", "removed"]
    moderation_reason: str | None = Field(default=None, max_length=200)


class ModerationQueueResponse(BaseModel):
    """Paginated admin moderation queue response with pending_review count."""

    items: list[ChatMessageResponse]
    total: int
    pending_review_count: int
    page: int
    page_size: int
    has_more: bool
    status_filter: Literal["all", "pending_review", "flagged", "rejected", "removed", "approved"]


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
    pending_review_count: int = 0
    moderation_queue_total: int = 0
    flagged_or_removed_messages: list[ChatMessageResponse]
