"""Pydantic schemas for Phase 10 platform APIs (capabilities, series, teams, players, stats, AI)."""

from typing import Any, Literal

from pydantic import BaseModel, Field


class PlatformCapabilitiesResponse(BaseModel):
    capabilities: dict[str, bool]
    providers: list[dict[str, Any]]
    conflicts: list[dict[str, Any]]
    coverage_warning: str


class SeriesSummarySchema(BaseModel):
    id: str
    name: str
    provider: str
    attribution: str
    categories: list[str]
    formats: list[str]
    is_womens: bool
    match_count: int
    live_count: int
    upcoming_count: int
    completed_count: int
    teams: list[str]
    venues: list[str]


class SeriesListResponse(BaseModel):
    total: int
    series: list[SeriesSummarySchema]


class TeamSummarySchema(BaseModel):
    id: str
    name: str
    short_name: str | None = None
    logo_url: str | None = None
    logo_source: str | None = None
    logo_license_note: str | None = None
    entity_type: str = "domestic_team"
    country: str | None = None
    competition: str | None = None
    directory_only: bool = False
    is_womens: bool
    categories: list[str]
    formats: list[str]
    series: list[str]
    match_count: int
    live_count: int
    upcoming_count: int
    completed_count: int
    wins_in_synced: int
    provider: str
    attribution: str


class TeamListResponse(BaseModel):
    total: int
    teams: list[TeamSummarySchema]
    scope_note: str


class PlayerListResponse(BaseModel):
    total: int
    cached_scorecards_count: int
    players: list[dict[str, Any]]
    note: str


class HonestUnavailableResponse(BaseModel):
    available: bool = False
    items: list[dict[str, Any]] = []
    reason: str
    attribution: str | None = None


class PlatformSearchResponse(BaseModel):
    query: str
    matches_total: int
    matches: list[dict[str, Any]]
    series: list[dict[str, Any]]
    teams: list[dict[str, Any]]
    players: list[dict[str, Any]]
    cached_scorecards_count: int
    attribution: str


class PlatformAiAskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)
    match_id: str | None = Field(default=None, max_length=160)
    series_id: str | None = Field(default=None, max_length=160)


class PlatformAiAskResponse(BaseModel):
    answer: str
    grounded_records_used: int
    attribution: str
    response_status: Literal["answered", "ambiguous", "insufficient_data"] = "answered"
    selected_match: dict[str, Any] | None = None
    candidate_matches: list[dict[str, Any]] = []
    supporting_facts: list[str] = []
    unavailable_details: list[str] = []
    retrieval_summary: dict[str, Any] = {}
