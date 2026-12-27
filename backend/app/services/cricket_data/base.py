"""Provider-independent interfaces, normalized models, and sanitized error types."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

ExternalMatchStatus = Literal["live", "upcoming", "completed", "abandoned", "postponed", "unknown"]
ExternalMatchFormat = Literal["TEST", "ODI", "LIST_A", "T20", "T10", "OTHER"]
ExternalMatchCategory = Literal["international", "domestic", "franchise", "other"]
StatusConfidence = Literal["verified", "low", "unverified"]
FreshnessStatus = Literal["FRESH", "DELAYED", "STALE", "UNKNOWN"]
SchedulerState = Literal["running", "idle", "stopped", "paused_quota", "backing_off"]
ProviderHealthState = Literal[
    "not_configured",
    "idle",
    "healthy",
    "stale",
    "rate_limited",
    "unavailable",
]


class CricketDataError(RuntimeError):
    """Base exception for sanitized external cricket-data provider errors."""

    category: str = "provider_error"

    def __init__(
        self,
        message: str = "",
        *,
        attempts_made: int = 0,
        uncertain_attempts: int = 0,
    ) -> None:
        super().__init__(message)
        self.attempts_made = (
            max(0, attempts_made)
            if isinstance(attempts_made, int) and not isinstance(attempts_made, bool)
            else 0
        )
        self.uncertain_attempts = (
            max(0, uncertain_attempts)
            if isinstance(uncertain_attempts, int) and not isinstance(uncertain_attempts, bool)
            else 0
        )


class CricketDataAuthError(CricketDataError):
    """Raised when provider API key is missing or rejected (401/403)."""

    category = "auth_error"


class CricketDataRateLimitError(CricketDataError):
    """Raised when provider quota is exhausted or HTTP 429 is returned."""

    category = "rate_limited"

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float | None = None,
        attempts_made: int = 0,
        uncertain_attempts: int = 0,
    ) -> None:
        super().__init__(
            message,
            attempts_made=attempts_made,
            uncertain_attempts=uncertain_attempts,
        )
        self.retry_after_seconds = retry_after_seconds


class CricketDataQuotaGuardError(CricketDataRateLimitError):
    """Raised when an expensive endpoint (e.g., 10-hit scorecard) is blocked to protect quota."""

    category = "scorecard_quota_guard"


class CricketDataSyncDisabledError(CricketDataError):
    """Raised when provider fetching is blocked because CRICKET_SYNC_ENABLED=false."""

    category = "sync_disabled"


class CricketDataCoordinationError(CricketDataError):
    """Raised when Redis distributed coordination is unavailable or contended."""

    category = "coordination_unavailable"


class CricketDataPersistenceError(CricketDataError):
    """Raised when a fetched provider artifact fails durable PostgreSQL persistence."""

    category = "persistence_failed"


class CricketDataTimeoutError(CricketDataError):
    """Raised when provider HTTP call exceeds configured timeout."""

    category = "timeout"


class CricketDataNotFoundError(CricketDataError):
    """Raised when provider reports a requested resource (e.g. scorecard) does not exist."""

    category = "not_found"


class CricketDataUnavailableError(CricketDataError):
    """Raised on network errors, 5xx responses, or invalid upstream payloads."""

    category = "unavailable"


@dataclass(frozen=True)
class ProviderQuotaInfo:
    """Usage telemetry reported by provider response envelopes."""

    hits_today: int | None = None
    hits_limit: int | None = None


@dataclass(frozen=True)
class ExternalTeam:
    """Normalized external team representation."""

    name: str
    short_name: str | None = None
    logo_url: str | None = None
    is_placeholder: bool = False


@dataclass(frozen=True)
class ExternalInningsScore:
    """Normalized innings score summary supplied by the provider."""

    inning: str
    runs: int | None = None
    wickets: int | None = None
    overs: str | None = None


@dataclass(frozen=True)
class ExternalMatch:
    """Normalized global cricket match summary (strictly separated from demo data)."""

    id: str
    provider: str
    provider_match_id: str
    name: str
    match_status: ExternalMatchStatus
    status_text: str | None
    match_format: ExternalMatchFormat
    category: ExternalMatchCategory
    is_womens: bool
    tournament_name: str | None
    country: str | None
    venue: str | None
    scheduled_at: datetime | None
    home_team: ExternalTeam
    away_team: ExternalTeam
    scores: tuple[ExternalInningsScore, ...] = ()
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
    raw_status: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class ExternalBattingEntry:
    """Normalized batting line item from a provider scorecard."""

    player_name: str
    dismissal: str | None = None
    runs: int | None = None
    balls: int | None = None
    fours: int | None = None
    sixes: int | None = None
    strike_rate: float | None = None
    provider_player_id: str | None = None


@dataclass(frozen=True)
class ExternalBowlingEntry:
    """Normalized bowling line item from a provider scorecard."""

    player_name: str
    overs: str | None = None
    maidens: int | None = None
    runs: int | None = None
    wickets: int | None = None
    economy: float | None = None
    wides: int | None = None
    no_balls: int | None = None
    provider_player_id: str | None = None


@dataclass(frozen=True)
class ExternalFallOfWicket:
    """Normalized fall-of-wicket entry when supplied."""

    label: str


@dataclass(frozen=True)
class ExternalScorecardInnings:
    """Normalized scorecard for one innings."""

    inning: str
    batting: tuple[ExternalBattingEntry, ...] = ()
    bowling: tuple[ExternalBowlingEntry, ...] = ()
    extras_total: int | None = None
    extras_detail: str | None = None
    total_summary: str | None = None
    fall_of_wickets: tuple[ExternalFallOfWicket, ...] = ()


@dataclass(frozen=True)
class ExternalMatchScorecard:
    """Normalized detailed match scorecard (honestly flags unavailable BBB/partnerships)."""

    match_id: str
    provider: str
    provider_match_id: str
    innings: tuple[ExternalScorecardInnings, ...] = ()
    partnerships: tuple[str, ...] = ()
    ball_by_ball_available: bool = False
    ball_by_ball: tuple[str, ...] = ()
    toss_info: str | None = None
    result_summary: str | None = None
    winner: str | None = None
    player_of_the_match: str | None = None
    fetched_at: datetime | None = None


@dataclass(frozen=True)
class ProviderListResponse:
    """Pair of normalized matches and optional quota telemetry."""

    matches: list[ExternalMatch] = field(default_factory=list)
    quota: ProviderQuotaInfo = field(default_factory=ProviderQuotaInfo)
    attempts_made: int = 0
    uncertain_attempts: int = 0


@dataclass(frozen=True)
class ProviderScorecardResponse:
    """Normalized scorecard plus optional quota telemetry."""

    scorecard: ExternalMatchScorecard
    match: ExternalMatch | None = None
    quota: ProviderQuotaInfo = field(default_factory=ProviderQuotaInfo)
    attempts_made: int = 0
    uncertain_attempts: int = 0


@dataclass(frozen=True)
class ProviderStatusSnapshot:
    """Sanitized status payload for API responses (never includes secrets)."""

    provider: str
    is_configured: bool
    status: ProviderHealthState
    attribution: str
    last_live_sync_at: datetime | None = None
    last_fixture_sync_at: datetime | None = None
    last_completed_sync_at: datetime | None = None
    hits_today: int | None = None
    hits_limit: int | None = None
    quota_utc_day: str | None = None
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
    scheduler_state: SchedulerState = "idle"
    live_match_count: int = 0
    stale_match_count: int = 0


class CricketDataProvider(Protocol):
    """Abstract provider interface enabling future provider swaps."""

    provider_name: str
    attribution: str

    async def fetch_current_matches(self) -> ProviderListResponse:
        """Fetch ongoing/live and recently active matches."""

    async def fetch_fixtures(self) -> ProviderListResponse:
        """Fetch upcoming and recent fixture listings."""

    async def fetch_match_scorecard(self, provider_match_id: str) -> ProviderScorecardResponse:
        """Fetch detailed scorecard metadata for a single match."""
