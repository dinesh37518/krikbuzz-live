"""Pydantic schemas for normalized global cricket matches, status, and unified scorecards."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

ExternalStatus = Literal["live", "upcoming", "completed", "abandoned", "postponed", "unknown"]
ExternalFormat = Literal["TEST", "ODI", "LIST_A", "T20", "T10", "OTHER"]
ExternalCategory = Literal["international", "domestic", "franchise", "other"]
StatusConfidence = Literal["verified", "low", "unverified"]
FreshnessStatus = Literal["FRESH", "DELAYED", "STALE", "UNKNOWN"]


class ExternalTeamSchema(BaseModel):
    name: str
    short_name: str | None = None
    logo_url: str | None = None
    is_placeholder: bool = False


class ExternalInningsScoreSchema(BaseModel):
    inning: str
    runs: int | None = None
    wickets: int | None = None
    overs: str | None = None


class ExternalMatchSchema(BaseModel):
    id: str
    provider: str
    provider_match_id: str
    name: str
    match_status: ExternalStatus
    status_text: str | None = None
    match_format: ExternalFormat
    category: ExternalCategory
    is_womens: bool
    tournament_name: str | None = None
    country: str | None = None
    venue: str | None = None
    scheduled_at: datetime | None = None
    home_team: ExternalTeamSchema
    away_team: ExternalTeamSchema
    scores: list[ExternalInningsScoreSchema]
    target_runs: int | None = None
    toss_info: str | None = None
    result_summary: str | None = None
    winner: str | None = None
    source_updated_at: datetime | None = None
    source_endpoint: str | None = None
    last_provider_fetch_at: datetime | None = None
    last_successful_sync_at: datetime | None = None
    provider_updated_at: datetime | None = None
    is_stale: bool = False
    data_age_seconds: int | None = None
    freshness_status: FreshnessStatus = "UNKNOWN"
    status_confidence: StatusConfidence = "unverified"
    status_reason: str | None = None
    match_number_label: str | None = None
    series_match_number: int | None = None
    series_total_matches: int | None = None
    series_position_in_cache: int | None = None
    series_listed_count: int | None = None
    series_display_label: str | None = None
    scheduled_has_time: bool = True
    raw_status: dict[str, Any] = {}


class ProviderStatusSchema(BaseModel):
    provider: str
    is_configured: bool
    status: Literal["not_configured", "idle", "healthy", "stale", "rate_limited", "unavailable"]
    attribution: str
    last_live_sync_at: datetime | None = None
    last_fixture_sync_at: datetime | None = None
    last_completed_sync_at: datetime | None = None
    hits_today: int | None = None
    hits_limit: int | None = None
    error_category: str | None = None
    cached_match_count: int = 0
    unverified_count: int = 0
    retry_after_seconds: int | None = None
    persistence_mode: Literal["database", "memory"] = "memory"
    scorecard_hit_cost: int = 10
    scorecard_min_remaining_hits: int = 15
    live_stale_seconds: int = 900
    last_attempted_fetch_at: datetime | None = None
    next_live_refresh_at: datetime | None = None
    current_refresh_interval_seconds: int | None = None
    scheduler_state: Literal["running", "idle", "stopped", "paused_quota", "backing_off"] = "idle"
    live_match_count: int = 0
    stale_match_count: int = 0


class ActiveMatchDiagnosticSchema(BaseModel):
    match_id: str
    name: str
    tournament_name: str | None = None
    provider_status: str | None = None
    normalized_status: ExternalStatus
    innings_phase: str
    freshness_status: FreshnessStatus
    is_stale: bool
    data_age_seconds: int | None = None
    last_successful_fetch_at: datetime | None = None
    provider_updated_at: datetime | None = None
    last_attempted_fetch_at: datetime | None = None
    last_known_innings: str | None = None
    last_known_overs: str | None = None
    scorecard_cached: bool = False
    scorecard_behind_live: bool = False
    refresh_skip_reason: str | None = None


class GlobalDiagnosticsResponse(BaseModel):
    provider: str
    is_configured: bool
    connectivity: str
    scheduler_state: str
    last_successful_fetch_at: datetime | None = None
    last_attempted_fetch_at: datetime | None = None
    next_scheduled_refresh_at: datetime | None = None
    local_last_live_sync_at: datetime | None = None
    local_cache_age_seconds: int | None = None
    shared_last_live_sync_at: datetime | None = None
    shared_last_attempted_fetch_at: datetime | None = None
    shared_next_scheduled_refresh_at: datetime | None = None
    standby_last_hydrated_at: datetime | None = None
    standby_hydration_status: Literal["not_attempted", "ok", "skipped_memory_mode", "error"] = "not_attempted"
    standby_hydration_error: str | None = None
    current_refresh_interval_seconds: int | None = None
    fixture_refresh_interval_seconds: int
    live_match_count: int
    stale_match_count: int
    active_provider_fresh_count: int = 0
    active_provider_stale_count: int = 0
    active_provider_unknown_count: int = 0
    inactive_provider_stale_count: int = 0
    inactive_provider_excluded_count: int = 0
    cached_match_count: int
    quarantined_match_count: int = 0
    cache_age_seconds: int | None = None
    hits_today: int | None = None
    hits_limit: int | None = None
    hits_remaining: int | None = None
    available_hits: int | None = None
    refresh_skip_reason: str | None = None
    manual_refresh_cooldown_remaining_seconds: int = 0
    recent_errors: list[dict[str, str]] = []
    persistence_mode: Literal["database", "memory"] = "memory"
    last_db_persist_status: str = "not_attempted"
    redis_status: str = "not_configured"
    coordination_status: Literal["connected", "reconnecting", "degraded", "unavailable"] = "unavailable"
    active_matches: list[ActiveMatchDiagnosticSchema] = []


class ManualRefreshResponse(BaseModel):
    refreshed: bool
    reason: str
    matches_updated: int = 0
    hits_today: int | None = None
    hits_limit: int | None = None
    retry_after_seconds: int | None = None


class GlobalMatchListResponse(BaseModel):
    provider_status: ProviderStatusSchema
    tournaments: list[str]
    total: int
    page: int
    page_size: int
    matches: list[ExternalMatchSchema]


class ExternalBattingEntrySchema(BaseModel):
    player_name: str
    dismissal: str | None = None
    runs: int | None = None
    balls: int | None = None
    fours: int | None = None
    sixes: int | None = None
    strike_rate: float | None = None
    provider_player_id: str | None = None


class ExternalBowlingEntrySchema(BaseModel):
    player_name: str
    overs: str | None = None
    maidens: int | None = None
    runs: int | None = None
    wickets: int | None = None
    economy: float | None = None
    wides: int | None = None
    no_balls: int | None = None
    provider_player_id: str | None = None


class ExternalFallOfWicketSchema(BaseModel):
    label: str


class ExternalScorecardInningsSchema(BaseModel):
    inning: str
    batting: list[ExternalBattingEntrySchema]
    bowling: list[ExternalBowlingEntrySchema]
    extras_total: int | None = None
    extras_detail: str | None = None
    total_summary: str | None = None
    fall_of_wickets: list[ExternalFallOfWicketSchema]


class UnifiedScorecardResponse(BaseModel):
    source: Literal["simulator", "provider"]
    match_id: str
    provider: str | None = None
    attribution: str | None = None
    is_demo: bool = False
    ball_by_ball_available: bool = False
    ball_by_ball: list[str] = []
    partnerships: list[str] = []
    toss_info: str | None = None
    result_summary: str | None = None
    winner: str | None = None
    player_of_the_match: str | None = None
    fetched_at: datetime | None = None
    global_score_fetched_at: datetime | None = None
    scorecard_behind_live: bool = False
    scorecard_ahead_of_live: bool = False
    refresh_scheduled: bool = False
    next_refresh_at: datetime | None = None
    innings: list[ExternalScorecardInningsSchema] = []
    demo_innings: list[dict[str, Any]] = []


class OverSummaryPointSchema(BaseModel):
    over: int
    runs: int
    cumulative_runs: int
    wickets: int
    cumulative_wickets: int
    boundaries_fours: int = 0
    boundaries_sixes: int = 0
    extras: int = 0
    run_rate: float
    required_run_rate: float | None = None


class PhaseBreakdownItemSchema(BaseModel):
    phase: str
    overs_range: str
    runs: int
    wickets: int
    fours: int = 0
    sixes: int = 0
    run_rate: float


class WicketTimelineEventSchema(BaseModel):
    wicket_number: int
    over_ball: str | None = None
    batter: str | None = None
    bowler: str | None = None
    team_score: str | None = None
    dismissal: str | None = None


class PartnershipAnalyticsSchema(BaseModel):
    wicket_number: int | None = None
    label: str
    batter_one: str | None = None
    batter_two: str | None = None
    runs: int | None = None
    balls: int | None = None
    duration: str | None = None


class BoundaryDistributionSchema(BaseModel):
    dot_balls: int | None = None
    singles_twos_threes: int | None = None
    fours: int = 0
    sixes: int = 0
    extras_balls: int | None = None
    fours_runs: int = 0
    sixes_runs: int = 0


class InningsAnalyticsSchema(BaseModel):
    innings_number: int
    label: str
    batting_team: str
    total_runs: int | None = None
    wickets: int | None = None
    overs: str | None = None
    run_rate: float | None = None
    target_runs: int | None = None
    runs_remaining: int | None = None
    required_run_rate: float | None = None
    is_super_over: bool = False
    overs_summary: list[OverSummaryPointSchema] = []
    phase_breakdown: list[PhaseBreakdownItemSchema] = []
    wicket_timeline: list[WicketTimelineEventSchema] = []
    partnerships: list[PartnershipAnalyticsSchema] = []
    boundary_distribution: BoundaryDistributionSchema | None = None


class MatchAnalyticsResponse(BaseModel):
    match_id: str
    source: Literal["simulator", "provider"]
    match_format: str | None = None
    is_demo: bool = False
    has_over_by_over: bool = False
    has_wickets_timeline: bool = False
    has_partnerships: bool = False
    has_boundaries: bool = False
    shot_zone_available: bool = False
    attribution: str | None = None
    innings: list[InningsAnalyticsSchema] = []
    unavailable_reason: str | None = None


class ExternalMatchUpdateItemSchema(BaseModel):
    """Factual score/status snapshot update (distinct from ball-by-ball commentary)."""

    id: str
    seq: int | None = None
    match_id: str
    fingerprint: str
    update_kind: Literal["snapshot", "innings_change", "status_change", "result"]
    match_status: ExternalStatus
    innings_label: str | None = None
    score_summary: str | None = None
    headline_text: str
    ai_commentary: str | None = None
    ai_model_name: str | None = None
    provider_fetch_at: datetime | None = None
    created_at: datetime
    is_persisted: bool = True


class ExternalMatchUpdatesResponse(BaseModel):
    """Snapshot-based Live Match Updates feed for an external provider match."""

    match_id: str
    source: Literal["persisted_snapshots", "current_snapshot"]
    persistence_ready: bool
    is_ball_by_ball: bool = False
    updates: list[ExternalMatchUpdateItemSchema] = []
    has_more: bool = False
    oldest_seq: int | None = None
    note: str | None = None
