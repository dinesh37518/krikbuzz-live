"""PostgreSQL persistence adapter compatible with migration 0007.

Strict isolation & safety:
- Targets ONLY public.external_matches, public.external_match_scorecards, public.cricket_sync_state.
- Never reads or writes public.matches or demo simulator tables.
- Checks table existence via to_regclass() before querying so the application stays safely
  operational in memory mode until migration 0007 is explicitly approved and applied.
- Protects completed/abandoned/postponed results, newer provider timestamps, populated scores,
  and populated scorecards against stale or partial concurrent overwrites.
"""

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import logging
import threading
from typing import Any, Literal
import weakref

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import database_manager

logger = logging.getLogger(__name__)

_MATCH_UPSERT_CHUNK_SIZE = 100
_STATUS_CONFIDENCE_RANK: dict[str, int] = {"verified": 2, "low": 1, "unverified": 0}
_TERMINAL_MATCH_STATUSES = frozenset({"completed", "abandoned", "postponed"})

SyncStateWriteStatus = Literal[
    "committed",
    "skipped_memory_mode",
    "stale_fence",
    "schema_missing",
    "invalid_fence",
    "db_error",
]


@dataclass(frozen=True)
class SyncServicePersistResult:
    """Explicit outcome for atomic sync-state + external-match persistence."""

    status: SyncStateWriteStatus
    matches_written: int = 0

    @property
    def committed(self) -> bool:
        return self.status == "committed"


@dataclass(frozen=True)
class SyncStateSchemaCapabilities:
    """Optional column availability on public.cricket_sync_state (migrations 0009/0010)."""

    has_quota_day: bool = False
    has_leader_fence: bool = False


@dataclass(frozen=True)
class MatchBatchUpsertResult:
    """Outcome counts for a deduplicated, chunked external-match upsert batch."""

    attempted: int = 0
    affected: int = 0
    skipped: int | None = None


ScorecardBundleWriteStatus = Literal[
    "committed",
    "stale_fence",
    "schema_missing",
    "invalid_fence",
]


@dataclass(frozen=True)
class ScorecardBundlePersistResult:
    """Outcome for atomic external_matches + external_match_scorecards persistence."""

    status: ScorecardBundleWriteStatus = "committed"
    match_written: int = 0
    scorecard_written: bool = False


@dataclass(frozen=True)
class ScorecardDbState:
    """Committed scorecard snapshot plus its persisted fencing token (None if row absent)."""

    scorecard: "ExternalMatchScorecard | None" = None
    progress: tuple[int, int, int] | None = None
    scorecard_fence: int | None = None

from app.services.cricket_data.base import (
    ExternalBattingEntry,
    ExternalBowlingEntry,
    ExternalFallOfWicket,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ExternalTeam,
    ProviderStatusSnapshot,
)

_MATCH_INSERT_COLUMNS: tuple[str, ...] = (
    "id",
    "provider",
    "provider_match_id",
    "name",
    "match_status",
    "status_text",
    "match_format",
    "category",
    "is_womens",
    "tournament_name",
    "country",
    "venue",
    "scheduled_at",
    "scheduled_has_time",
    "match_number_label",
    "series_match_number",
    "series_total_matches",
    "home_team_name",
    "home_team_short",
    "home_team_logo_url",
    "home_team_is_placeholder",
    "away_team_name",
    "away_team_short",
    "away_team_logo_url",
    "away_team_is_placeholder",
    "scores_json",
    "target_runs",
    "toss_info",
    "result_summary",
    "winner",
    "source_endpoint",
    "source_updated_at",
    "last_provider_fetch_at",
    "last_successful_sync_at",
    "provider_updated_at",
    "status_confidence",
    "status_reason",
    "raw_status_json",
)
_MATCH_JSONB_COLUMNS = frozenset({"scores_json", "raw_status_json"})
# Operational fetch/sync metadata excluded from content fingerprints; still written in full on upsert.
_MATCH_OPERATIONAL_METADATA_COLUMNS = frozenset(
    {
        "source_endpoint",
        "source_updated_at",
        "last_provider_fetch_at",
        "last_successful_sync_at",
    }
)
_MATCH_CONTENT_FINGERPRINT_COLUMNS: tuple[str, ...] = tuple(
    col for col in _MATCH_INSERT_COLUMNS if col not in _MATCH_OPERATIONAL_METADATA_COLUMNS
)
_MATCH_OPERATIONAL_FINGERPRINT_COLUMNS: tuple[str, ...] = tuple(
    col for col in _MATCH_INSERT_COLUMNS if col in _MATCH_OPERATIONAL_METADATA_COLUMNS
)
# Endpoint provenance inside raw_status_json mirrors source_endpoint and alternates across endpoints.
_RAW_STATUS_OPERATIONAL_KEYS = frozenset({"endpoint"})

# Allow postponed -> live/upcoming only when strictly newer authoritative timestamps prove resumption.
_POSTPONED_CAN_TRANSITION_SQL = """(
    public.external_matches.match_status = 'postponed'
    AND EXCLUDED.match_status IN ('live', 'upcoming')
    AND (
        (
            EXCLUDED.provider_updated_at IS NOT NULL
            AND public.external_matches.provider_updated_at IS NOT NULL
            AND EXCLUDED.provider_updated_at > public.external_matches.provider_updated_at
        )
        OR (
            (
                EXCLUDED.provider_updated_at IS NULL
                OR public.external_matches.provider_updated_at IS NULL
            )
            AND EXCLUDED.last_provider_fetch_at IS NOT NULL
            AND (
                public.external_matches.last_provider_fetch_at IS NULL
                OR EXCLUDED.last_provider_fetch_at > public.external_matches.last_provider_fetch_at
            )
        )
    )
)"""

# completed/abandoned remain unconditionally terminal; postponed stays frozen unless resumption is proven.
_PRESERVE_STATUS_SQL = f"""(
    (
        public.external_matches.match_status IN ('completed', 'abandoned')
        AND EXCLUDED.match_status NOT IN ('completed', 'abandoned')
    )
    OR (
        public.external_matches.match_status = 'postponed'
        AND EXCLUDED.match_status NOT IN ('completed', 'abandoned', 'postponed')
        AND NOT {_POSTPONED_CAN_TRANSITION_SQL}
    )
)"""

_UPSERT_MATCH_ON_CONFLICT_SQL = f"""
    ON CONFLICT (id) DO UPDATE SET
        name = EXCLUDED.name,
        match_status = CASE
            WHEN {_PRESERVE_STATUS_SQL}
                THEN public.external_matches.match_status
            ELSE EXCLUDED.match_status
        END,
        status_text = CASE
            WHEN {_PRESERVE_STATUS_SQL}
                THEN public.external_matches.status_text
            ELSE COALESCE(EXCLUDED.status_text, public.external_matches.status_text)
        END,
        match_format = CASE
            WHEN EXCLUDED.match_format = 'OTHER' AND public.external_matches.match_format <> 'OTHER'
                THEN public.external_matches.match_format
            ELSE EXCLUDED.match_format
        END,
        category = CASE
            WHEN EXCLUDED.category = 'other' AND public.external_matches.category <> 'other'
                THEN public.external_matches.category
            ELSE EXCLUDED.category
        END,
        is_womens = (EXCLUDED.is_womens OR public.external_matches.is_womens),
        tournament_name = COALESCE(EXCLUDED.tournament_name, public.external_matches.tournament_name),
        country = COALESCE(EXCLUDED.country, public.external_matches.country),
        venue = COALESCE(EXCLUDED.venue, public.external_matches.venue),
        scheduled_at = CASE
            WHEN EXCLUDED.scheduled_at IS NOT NULL AND EXCLUDED.scheduled_has_time
                THEN EXCLUDED.scheduled_at
            WHEN public.external_matches.scheduled_at IS NOT NULL AND public.external_matches.scheduled_has_time
                THEN public.external_matches.scheduled_at
            ELSE COALESCE(EXCLUDED.scheduled_at, public.external_matches.scheduled_at)
        END,
        scheduled_has_time = (
            (EXCLUDED.scheduled_at IS NOT NULL AND EXCLUDED.scheduled_has_time)
            OR (public.external_matches.scheduled_at IS NOT NULL AND public.external_matches.scheduled_has_time)
        ),
        match_number_label = COALESCE(EXCLUDED.match_number_label, public.external_matches.match_number_label),
        series_match_number = COALESCE(EXCLUDED.series_match_number, public.external_matches.series_match_number),
        series_total_matches = COALESCE(EXCLUDED.series_total_matches, public.external_matches.series_total_matches),
        home_team_name = CASE
            WHEN EXCLUDED.home_team_is_placeholder AND NOT public.external_matches.home_team_is_placeholder
                THEN public.external_matches.home_team_name
            ELSE EXCLUDED.home_team_name
        END,
        home_team_short = COALESCE(EXCLUDED.home_team_short, public.external_matches.home_team_short),
        home_team_logo_url = COALESCE(EXCLUDED.home_team_logo_url, public.external_matches.home_team_logo_url),
        home_team_is_placeholder = (
            EXCLUDED.home_team_is_placeholder AND public.external_matches.home_team_is_placeholder
        ),
        away_team_name = CASE
            WHEN EXCLUDED.away_team_is_placeholder AND NOT public.external_matches.away_team_is_placeholder
                THEN public.external_matches.away_team_name
            ELSE EXCLUDED.away_team_name
        END,
        away_team_short = COALESCE(EXCLUDED.away_team_short, public.external_matches.away_team_short),
        away_team_logo_url = COALESCE(EXCLUDED.away_team_logo_url, public.external_matches.away_team_logo_url),
        away_team_is_placeholder = (
            EXCLUDED.away_team_is_placeholder AND public.external_matches.away_team_is_placeholder
        ),
        scores_json = CASE
            WHEN public.external_matches.match_status IN ('completed', 'abandoned')
                 AND EXCLUDED.match_status NOT IN ('completed', 'abandoned')
                 AND jsonb_array_length(public.external_matches.scores_json) > 0
                THEN public.external_matches.scores_json
            WHEN public.external_matches.last_provider_fetch_at IS NOT NULL
                 AND EXCLUDED.last_provider_fetch_at IS NOT NULL
                 AND EXCLUDED.last_provider_fetch_at < public.external_matches.last_provider_fetch_at
                 AND jsonb_array_length(public.external_matches.scores_json) > 0
                THEN public.external_matches.scores_json
            WHEN jsonb_array_length(EXCLUDED.scores_json) > 0
                 AND jsonb_array_length(EXCLUDED.scores_json) >= jsonb_array_length(public.external_matches.scores_json)
                THEN EXCLUDED.scores_json
            WHEN jsonb_array_length(public.external_matches.scores_json) = 0
                THEN EXCLUDED.scores_json
            ELSE public.external_matches.scores_json
        END,
        target_runs = COALESCE(EXCLUDED.target_runs, public.external_matches.target_runs),
        toss_info = COALESCE(EXCLUDED.toss_info, public.external_matches.toss_info),
        result_summary = COALESCE(EXCLUDED.result_summary, public.external_matches.result_summary),
        winner = COALESCE(EXCLUDED.winner, public.external_matches.winner),
        source_endpoint = CASE
            WHEN {_PRESERVE_STATUS_SQL}
                THEN public.external_matches.source_endpoint
            ELSE COALESCE(EXCLUDED.source_endpoint, public.external_matches.source_endpoint)
        END,
        source_updated_at = COALESCE(
            GREATEST(public.external_matches.source_updated_at, EXCLUDED.source_updated_at),
            EXCLUDED.source_updated_at,
            public.external_matches.source_updated_at
        ),
        last_provider_fetch_at = COALESCE(
            GREATEST(public.external_matches.last_provider_fetch_at, EXCLUDED.last_provider_fetch_at),
            EXCLUDED.last_provider_fetch_at,
            public.external_matches.last_provider_fetch_at
        ),
        last_successful_sync_at = COALESCE(
            GREATEST(public.external_matches.last_successful_sync_at, EXCLUDED.last_successful_sync_at),
            EXCLUDED.last_successful_sync_at,
            public.external_matches.last_successful_sync_at
        ),
        provider_updated_at = COALESCE(
            GREATEST(public.external_matches.provider_updated_at, EXCLUDED.provider_updated_at),
            EXCLUDED.provider_updated_at,
            public.external_matches.provider_updated_at
        ),
        status_confidence = CASE
            WHEN {_PRESERVE_STATUS_SQL}
                THEN public.external_matches.status_confidence
            ELSE EXCLUDED.status_confidence
        END,
        status_reason = CASE
            WHEN {_PRESERVE_STATUS_SQL}
                THEN public.external_matches.status_reason
            ELSE EXCLUDED.status_reason
        END,
        raw_status_json = CASE
            WHEN {_PRESERVE_STATUS_SQL}
                THEN public.external_matches.raw_status_json
            ELSE public.external_matches.raw_status_json || EXCLUDED.raw_status_json
        END
    WHERE (
        EXCLUDED.provider_updated_at IS NULL
        OR public.external_matches.provider_updated_at IS NULL
        OR EXCLUDED.provider_updated_at >= public.external_matches.provider_updated_at
    )
"""

_MATCH_INSERT_COLS_SQL = ", ".join(_MATCH_INSERT_COLUMNS)
_MATCH_SINGLE_VALUES_SQL = ", ".join(
    f"CAST(:{col} AS jsonb)" if col in _MATCH_JSONB_COLUMNS else f":{col}"
    for col in _MATCH_INSERT_COLUMNS
)

_UPSERT_MATCH_SQL = text(
    f"INSERT INTO public.external_matches ({_MATCH_INSERT_COLS_SQL}) "
    f"VALUES ({_MATCH_SINGLE_VALUES_SQL}) "
    f"{_UPSERT_MATCH_ON_CONFLICT_SQL}"
)

_SYNC_STATE_SCHEMA_CAPS_SQL = text(
    """
    SELECT
        COALESCE(bool_or(column_name = 'quota_utc_day'), false) AS has_quota_day,
        COALESCE(bool_or(column_name = 'leader_fence'), false) AS has_leader_fence
    FROM information_schema.columns
    WHERE table_schema = 'public'
      AND table_name = 'cricket_sync_state'
      AND column_name IN ('quota_utc_day', 'leader_fence')
    """
)

_SCORECARD_FENCE_SCHEMA_SQL = text(
    """
    SELECT (
        EXISTS (
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'external_match_scorecards'
              AND column_name = 'scorecard_fence'
        )
        AND to_regclass('public.external_match_scorecards_fence_seq') IS NOT NULL
    ) AS has_scorecard_fence
    """
)

_SCHEMA_CACHE_LOCK = threading.Lock()
_SYNC_STATE_SCHEMA_CACHE: weakref.WeakKeyDictionary[Any, SyncStateSchemaCapabilities] = (
    weakref.WeakKeyDictionary()
)
_SCORECARD_FENCE_SCHEMA_CACHE: weakref.WeakKeyDictionary[Any, bool] = (
    weakref.WeakKeyDictionary()
)


def invalidate_sync_state_schema_cache(engine: Any | None = None) -> None:
    """Clear positively cached cricket_sync_state and scorecard fence schema flags."""
    with _SCHEMA_CACHE_LOCK:
        if engine is None:
            _SYNC_STATE_SCHEMA_CACHE.clear()
            _SCORECARD_FENCE_SCHEMA_CACHE.clear()
            return
        try:
            _SYNC_STATE_SCHEMA_CACHE.pop(engine, None)
            _SCORECARD_FENCE_SCHEMA_CACHE.pop(engine, None)
        except TypeError:
            pass


database_manager.register_dispose_hook(invalidate_sync_state_schema_cache)

_UPSERT_SCORECARD_SQL = text(
    """
    INSERT INTO public.external_match_scorecards (
        match_id, innings_json, partnerships_json,
        ball_by_ball_available, ball_by_ball_json,
        toss_info, result_summary, winner, player_of_the_match,
        progress_json, scorecard_fence, fetched_at
    ) VALUES (
        :match_id,
        CAST(:innings_json AS jsonb),
        CAST(:partnerships_json AS jsonb),
        :bbb_available,
        CAST(:bbb_json AS jsonb),
        :toss_info,
        :result_summary,
        :winner,
        :player_of_the_match,
        CAST(:progress_json AS jsonb),
        :scorecard_fence,
        :fetched_at
    )
    ON CONFLICT (match_id) DO UPDATE SET
        innings_json = CASE
            WHEN jsonb_array_length(EXCLUDED.innings_json) > 0
                THEN EXCLUDED.innings_json
            ELSE public.external_match_scorecards.innings_json
        END,
        partnerships_json = CASE
            WHEN jsonb_array_length(EXCLUDED.partnerships_json) > 0
                THEN EXCLUDED.partnerships_json
            ELSE public.external_match_scorecards.partnerships_json
        END,
        ball_by_ball_available = (
            EXCLUDED.ball_by_ball_available OR public.external_match_scorecards.ball_by_ball_available
        ),
        ball_by_ball_json = CASE
            WHEN jsonb_array_length(EXCLUDED.ball_by_ball_json) > 0
                THEN EXCLUDED.ball_by_ball_json
            ELSE public.external_match_scorecards.ball_by_ball_json
        END,
        toss_info = COALESCE(EXCLUDED.toss_info, public.external_match_scorecards.toss_info),
        result_summary = COALESCE(EXCLUDED.result_summary, public.external_match_scorecards.result_summary),
        winner = COALESCE(EXCLUDED.winner, public.external_match_scorecards.winner),
        player_of_the_match = COALESCE(
            EXCLUDED.player_of_the_match,
            public.external_match_scorecards.player_of_the_match
        ),
        progress_json = CASE
            WHEN EXCLUDED.progress_json IS NULL
                THEN public.external_match_scorecards.progress_json
            WHEN public.external_match_scorecards.progress_json IS NULL
                THEN EXCLUDED.progress_json
            WHEN COALESCE(EXCLUDED.progress_json->>'innings', '') ~ '^[0-9]+$'
                 AND COALESCE(EXCLUDED.progress_json->>'balls', '') ~ '^[0-9]+$'
                 AND COALESCE(EXCLUDED.progress_json->>'runs', '') ~ '^[0-9]+$'
                 AND COALESCE(public.external_match_scorecards.progress_json->>'innings', '') ~ '^[0-9]+$'
                 AND COALESCE(public.external_match_scorecards.progress_json->>'balls', '') ~ '^[0-9]+$'
                 AND COALESCE(public.external_match_scorecards.progress_json->>'runs', '') ~ '^[0-9]+$'
                 AND (
                     (EXCLUDED.progress_json->>'innings')::int,
                     (EXCLUDED.progress_json->>'balls')::int,
                     (EXCLUDED.progress_json->>'runs')::int
                 ) >= (
                     (public.external_match_scorecards.progress_json->>'innings')::int,
                     (public.external_match_scorecards.progress_json->>'balls')::int,
                     (public.external_match_scorecards.progress_json->>'runs')::int
                 )
                THEN EXCLUDED.progress_json
            ELSE public.external_match_scorecards.progress_json
        END,
        scorecard_fence = EXCLUDED.scorecard_fence,
        fetched_at = GREATEST(public.external_match_scorecards.fetched_at, EXCLUDED.fetched_at)
    WHERE EXCLUDED.scorecard_fence > public.external_match_scorecards.scorecard_fence
    RETURNING scorecard_fence
    """
)

_UPSERT_SYNC_STATE_SQL_WITH_QUOTA_DAY = text(
    """
    INSERT INTO public.cricket_sync_state (
        provider, status, last_live_sync_at, last_fixture_sync_at,
        last_completed_sync_at, last_attempted_fetch_at, next_live_refresh_at,
        scheduler_state, hits_today, hits_limit, quota_utc_day, error_category
    ) VALUES (
        :provider, :status, :last_live_sync_at, :last_fixture_sync_at,
        :last_completed_sync_at, :last_attempted_fetch_at, :next_live_refresh_at,
        :scheduler_state, :hits_today, :hits_limit, :quota_utc_day, :error_category
    )
    ON CONFLICT (provider) DO UPDATE SET
        status = EXCLUDED.status,
        last_live_sync_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_live_sync_at, EXCLUDED.last_live_sync_at),
            EXCLUDED.last_live_sync_at,
            public.cricket_sync_state.last_live_sync_at
        ),
        last_fixture_sync_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_fixture_sync_at, EXCLUDED.last_fixture_sync_at),
            EXCLUDED.last_fixture_sync_at,
            public.cricket_sync_state.last_fixture_sync_at
        ),
        last_completed_sync_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_completed_sync_at, EXCLUDED.last_completed_sync_at),
            EXCLUDED.last_completed_sync_at,
            public.cricket_sync_state.last_completed_sync_at
        ),
        last_attempted_fetch_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_attempted_fetch_at, EXCLUDED.last_attempted_fetch_at),
            EXCLUDED.last_attempted_fetch_at,
            public.cricket_sync_state.last_attempted_fetch_at
        ),
        next_live_refresh_at = EXCLUDED.next_live_refresh_at,
        scheduler_state = EXCLUDED.scheduler_state,
        hits_today = CASE
            WHEN EXCLUDED.hits_today IS NULL OR EXCLUDED.quota_utc_day IS NULL
                THEN public.cricket_sync_state.hits_today
            WHEN public.cricket_sync_state.quota_utc_day IS NULL
                 OR EXCLUDED.quota_utc_day > public.cricket_sync_state.quota_utc_day
                 OR EXCLUDED.leader_fence > public.cricket_sync_state.leader_fence
                THEN EXCLUDED.hits_today
            WHEN EXCLUDED.quota_utc_day = public.cricket_sync_state.quota_utc_day
                THEN COALESCE(
                    GREATEST(public.cricket_sync_state.hits_today, EXCLUDED.hits_today),
                    EXCLUDED.hits_today,
                    public.cricket_sync_state.hits_today
                )
            ELSE public.cricket_sync_state.hits_today
        END,
        quota_utc_day = CASE
            WHEN EXCLUDED.hits_today IS NULL OR EXCLUDED.quota_utc_day IS NULL
                THEN public.cricket_sync_state.quota_utc_day
            WHEN public.cricket_sync_state.quota_utc_day IS NULL
                 OR EXCLUDED.quota_utc_day >= public.cricket_sync_state.quota_utc_day
                THEN EXCLUDED.quota_utc_day
            ELSE public.cricket_sync_state.quota_utc_day
        END,
        hits_limit = CASE
            WHEN EXCLUDED.hits_limit IS NULL
                THEN public.cricket_sync_state.hits_limit
            WHEN public.cricket_sync_state.quota_utc_day IS NULL
                 OR EXCLUDED.quota_utc_day IS NULL
                 OR EXCLUDED.quota_utc_day >= public.cricket_sync_state.quota_utc_day
                THEN EXCLUDED.hits_limit
            ELSE public.cricket_sync_state.hits_limit
        END,
        error_category = EXCLUDED.error_category
    """
)

# Pre-migration-0009 fallback: compares UTC day derived from stored sync timestamps so
# GREATEST(hits_today) never retains a previous UTC day's higher count.
_UPSERT_SYNC_STATE_SQL_LEGACY = text(
    """
    INSERT INTO public.cricket_sync_state (
        provider, status, last_live_sync_at, last_fixture_sync_at,
        last_completed_sync_at, last_attempted_fetch_at, next_live_refresh_at,
        scheduler_state, hits_today, hits_limit, error_category
    ) VALUES (
        :provider, :status, :last_live_sync_at, :last_fixture_sync_at,
        :last_completed_sync_at, :last_attempted_fetch_at, :next_live_refresh_at,
        :scheduler_state, :hits_today, :hits_limit, :error_category
    )
    ON CONFLICT (provider) DO UPDATE SET
        status = EXCLUDED.status,
        last_live_sync_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_live_sync_at, EXCLUDED.last_live_sync_at),
            EXCLUDED.last_live_sync_at,
            public.cricket_sync_state.last_live_sync_at
        ),
        last_fixture_sync_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_fixture_sync_at, EXCLUDED.last_fixture_sync_at),
            EXCLUDED.last_fixture_sync_at,
            public.cricket_sync_state.last_fixture_sync_at
        ),
        last_completed_sync_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_completed_sync_at, EXCLUDED.last_completed_sync_at),
            EXCLUDED.last_completed_sync_at,
            public.cricket_sync_state.last_completed_sync_at
        ),
        last_attempted_fetch_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_attempted_fetch_at, EXCLUDED.last_attempted_fetch_at),
            EXCLUDED.last_attempted_fetch_at,
            public.cricket_sync_state.last_attempted_fetch_at
        ),
        next_live_refresh_at = EXCLUDED.next_live_refresh_at,
        scheduler_state = EXCLUDED.scheduler_state,
        hits_today = CASE
            WHEN EXCLUDED.hits_today IS NULL OR CAST(:quota_utc_day AS date) IS NULL
                THEN public.cricket_sync_state.hits_today
            WHEN COALESCE(
                public.cricket_sync_state.last_completed_sync_at,
                public.cricket_sync_state.last_live_sync_at,
                public.cricket_sync_state.last_fixture_sync_at
            ) IS NULL
                THEN EXCLUDED.hits_today
            WHEN CAST(:quota_utc_day AS date) > (
                COALESCE(
                    public.cricket_sync_state.last_completed_sync_at,
                    public.cricket_sync_state.last_live_sync_at,
                    public.cricket_sync_state.last_fixture_sync_at
                ) AT TIME ZONE 'UTC'
            )::date
                THEN EXCLUDED.hits_today
            WHEN CAST(:quota_utc_day AS date) = (
                COALESCE(
                    public.cricket_sync_state.last_completed_sync_at,
                    public.cricket_sync_state.last_live_sync_at,
                    public.cricket_sync_state.last_fixture_sync_at
                ) AT TIME ZONE 'UTC'
            )::date
                THEN COALESCE(
                    GREATEST(public.cricket_sync_state.hits_today, EXCLUDED.hits_today),
                    EXCLUDED.hits_today,
                    public.cricket_sync_state.hits_today
                )
            ELSE public.cricket_sync_state.hits_today
        END,
        hits_limit = COALESCE(EXCLUDED.hits_limit, public.cricket_sync_state.hits_limit),
        error_category = EXCLUDED.error_category
    """
)

# Migration-0010 fenced variants: atomic leader_fence >= existing check inside the
# same transaction. For unfenced non-leader callers (leader_fence = 0), CHECK
# (leader_fence >= 0) ensures 0 >= existing holds only when existing = 0.
_UPSERT_SYNC_STATE_SQL_WITH_QUOTA_DAY_AND_FENCE = text(
    """
    INSERT INTO public.cricket_sync_state (
        provider, status, last_live_sync_at, last_fixture_sync_at,
        last_completed_sync_at, last_attempted_fetch_at, next_live_refresh_at,
        scheduler_state, hits_today, hits_limit, quota_utc_day, leader_fence,
        error_category
    ) VALUES (
        :provider, :status, :last_live_sync_at, :last_fixture_sync_at,
        :last_completed_sync_at, :last_attempted_fetch_at, :next_live_refresh_at,
        :scheduler_state, :hits_today, :hits_limit, :quota_utc_day, :leader_fence,
        :error_category
    )
    ON CONFLICT (provider) DO UPDATE SET
        status = EXCLUDED.status,
        last_live_sync_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_live_sync_at, EXCLUDED.last_live_sync_at),
            EXCLUDED.last_live_sync_at,
            public.cricket_sync_state.last_live_sync_at
        ),
        last_fixture_sync_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_fixture_sync_at, EXCLUDED.last_fixture_sync_at),
            EXCLUDED.last_fixture_sync_at,
            public.cricket_sync_state.last_fixture_sync_at
        ),
        last_completed_sync_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_completed_sync_at, EXCLUDED.last_completed_sync_at),
            EXCLUDED.last_completed_sync_at,
            public.cricket_sync_state.last_completed_sync_at
        ),
        last_attempted_fetch_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_attempted_fetch_at, EXCLUDED.last_attempted_fetch_at),
            EXCLUDED.last_attempted_fetch_at,
            public.cricket_sync_state.last_attempted_fetch_at
        ),
        next_live_refresh_at = EXCLUDED.next_live_refresh_at,
        scheduler_state = EXCLUDED.scheduler_state,
        hits_today = CASE
            WHEN EXCLUDED.hits_today IS NULL OR EXCLUDED.quota_utc_day IS NULL
                THEN public.cricket_sync_state.hits_today
            WHEN public.cricket_sync_state.quota_utc_day IS NULL
                 OR EXCLUDED.quota_utc_day > public.cricket_sync_state.quota_utc_day
                 OR EXCLUDED.leader_fence > public.cricket_sync_state.leader_fence
                THEN EXCLUDED.hits_today
            WHEN EXCLUDED.quota_utc_day = public.cricket_sync_state.quota_utc_day
                THEN COALESCE(
                    GREATEST(public.cricket_sync_state.hits_today, EXCLUDED.hits_today),
                    EXCLUDED.hits_today,
                    public.cricket_sync_state.hits_today
                )
            ELSE public.cricket_sync_state.hits_today
        END,
        quota_utc_day = CASE
            WHEN EXCLUDED.hits_today IS NULL OR EXCLUDED.quota_utc_day IS NULL
                THEN public.cricket_sync_state.quota_utc_day
            WHEN public.cricket_sync_state.quota_utc_day IS NULL
                 OR EXCLUDED.quota_utc_day >= public.cricket_sync_state.quota_utc_day
                THEN EXCLUDED.quota_utc_day
            ELSE public.cricket_sync_state.quota_utc_day
        END,
        hits_limit = CASE
            WHEN EXCLUDED.hits_limit IS NULL
                THEN public.cricket_sync_state.hits_limit
            WHEN public.cricket_sync_state.quota_utc_day IS NULL
                 OR EXCLUDED.quota_utc_day IS NULL
                 OR EXCLUDED.quota_utc_day >= public.cricket_sync_state.quota_utc_day
                THEN EXCLUDED.hits_limit
            ELSE public.cricket_sync_state.hits_limit
        END,
        leader_fence = EXCLUDED.leader_fence,
        error_category = EXCLUDED.error_category
    WHERE EXCLUDED.leader_fence >= public.cricket_sync_state.leader_fence
    RETURNING leader_fence
    """
)

# Fenced fallback when migration 0010 is applied before migration 0009.
_UPSERT_SYNC_STATE_SQL_LEGACY_WITH_FENCE = text(
    """
    INSERT INTO public.cricket_sync_state (
        provider, status, last_live_sync_at, last_fixture_sync_at,
        last_completed_sync_at, last_attempted_fetch_at, next_live_refresh_at,
        scheduler_state, hits_today, hits_limit, leader_fence, error_category
    ) VALUES (
        :provider, :status, :last_live_sync_at, :last_fixture_sync_at,
        :last_completed_sync_at, :last_attempted_fetch_at, :next_live_refresh_at,
        :scheduler_state, :hits_today, :hits_limit, :leader_fence, :error_category
    )
    ON CONFLICT (provider) DO UPDATE SET
        status = EXCLUDED.status,
        last_live_sync_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_live_sync_at, EXCLUDED.last_live_sync_at),
            EXCLUDED.last_live_sync_at,
            public.cricket_sync_state.last_live_sync_at
        ),
        last_fixture_sync_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_fixture_sync_at, EXCLUDED.last_fixture_sync_at),
            EXCLUDED.last_fixture_sync_at,
            public.cricket_sync_state.last_fixture_sync_at
        ),
        last_completed_sync_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_completed_sync_at, EXCLUDED.last_completed_sync_at),
            EXCLUDED.last_completed_sync_at,
            public.cricket_sync_state.last_completed_sync_at
        ),
        last_attempted_fetch_at = COALESCE(
            GREATEST(public.cricket_sync_state.last_attempted_fetch_at, EXCLUDED.last_attempted_fetch_at),
            EXCLUDED.last_attempted_fetch_at,
            public.cricket_sync_state.last_attempted_fetch_at
        ),
        next_live_refresh_at = EXCLUDED.next_live_refresh_at,
        scheduler_state = EXCLUDED.scheduler_state,
        hits_today = CASE
            WHEN EXCLUDED.hits_today IS NULL OR CAST(:quota_utc_day AS date) IS NULL
                THEN public.cricket_sync_state.hits_today
            WHEN COALESCE(
                public.cricket_sync_state.last_completed_sync_at,
                public.cricket_sync_state.last_live_sync_at,
                public.cricket_sync_state.last_fixture_sync_at
            ) IS NULL
                THEN EXCLUDED.hits_today
            WHEN CAST(:quota_utc_day AS date) > (
                COALESCE(
                    public.cricket_sync_state.last_completed_sync_at,
                    public.cricket_sync_state.last_live_sync_at,
                    public.cricket_sync_state.last_fixture_sync_at
                ) AT TIME ZONE 'UTC'
            )::date
                 OR EXCLUDED.leader_fence > public.cricket_sync_state.leader_fence
                THEN EXCLUDED.hits_today
            WHEN CAST(:quota_utc_day AS date) = (
                COALESCE(
                    public.cricket_sync_state.last_completed_sync_at,
                    public.cricket_sync_state.last_live_sync_at,
                    public.cricket_sync_state.last_fixture_sync_at
                ) AT TIME ZONE 'UTC'
            )::date
                THEN COALESCE(
                    GREATEST(public.cricket_sync_state.hits_today, EXCLUDED.hits_today),
                    EXCLUDED.hits_today,
                    public.cricket_sync_state.hits_today
                )
            ELSE public.cricket_sync_state.hits_today
        END,
        hits_limit = COALESCE(EXCLUDED.hits_limit, public.cricket_sync_state.hits_limit),
        leader_fence = EXCLUDED.leader_fence,
        error_category = EXCLUDED.error_category
    WHERE EXCLUDED.leader_fence >= public.cricket_sync_state.leader_fence
    RETURNING leader_fence
    """
)

_MATCH_SELECT_COLS = """
    id, provider, provider_match_id, name, match_status, status_text,
    match_format, category, is_womens, tournament_name, country, venue,
    scheduled_at, scheduled_has_time, match_number_label, series_match_number,
    series_total_matches, home_team_name, home_team_short, home_team_logo_url,
    home_team_is_placeholder, away_team_name, away_team_short,
    away_team_logo_url, away_team_is_placeholder, scores_json, target_runs,
    toss_info, result_summary, winner, source_endpoint, source_updated_at,
    last_provider_fetch_at, last_successful_sync_at, provider_updated_at,
    status_confidence, status_reason, raw_status_json
"""


def external_tables_exist(session: Session) -> bool:
    """Safely check whether migration 0007 tables exist without aborting transactions."""
    row = session.execute(
        text(
            """
            SELECT (
                to_regclass('public.external_matches') IS NOT NULL
                AND to_regclass('public.external_match_scorecards') IS NOT NULL
                AND to_regclass('public.cricket_sync_state') IS NOT NULL
            ) AS ready
            """
        )
    ).scalar()
    return bool(row)


def _session_engine_key(session: Session) -> Any | None:
    """Resolve the underlying SQLAlchemy Engine for positive-only schema capability caching."""
    get_bind = getattr(session, "get_bind", None)
    if not callable(get_bind):
        return None
    try:
        bind = get_bind()
    except Exception:
        return None
    if bind is None:
        return None
    engine = getattr(bind, "engine", bind)
    try:
        weakref.ref(engine)
    except TypeError:
        return None
    return engine


def get_sync_state_schema_capabilities(session: Session) -> SyncStateSchemaCapabilities:
    """Detect quota_utc_day (0009) and leader_fence (0010) in one query, caching True flags only."""
    engine = _session_engine_key(session)
    cached: SyncStateSchemaCapabilities | None = None
    if engine is not None:
        with _SCHEMA_CACHE_LOCK:
            cached = _SYNC_STATE_SCHEMA_CACHE.get(engine)
        if cached is not None and cached.has_quota_day and cached.has_leader_fence:
            return cached

    row = session.execute(_SYNC_STATE_SCHEMA_CAPS_SQL).mappings().first()
    detected_quota = bool(row["has_quota_day"]) if row is not None else False
    detected_fence = bool(row["has_leader_fence"]) if row is not None else False
    caps = SyncStateSchemaCapabilities(
        has_quota_day=(cached.has_quota_day if cached is not None else False) or detected_quota,
        has_leader_fence=(cached.has_leader_fence if cached is not None else False) or detected_fence,
    )
    if engine is not None and (caps.has_quota_day or caps.has_leader_fence):
        with _SCHEMA_CACHE_LOCK:
            _SYNC_STATE_SCHEMA_CACHE[engine] = caps
    return caps


def sync_state_has_quota_day_column(session: Session) -> bool:
    """Safely check whether optional migration 0009 quota_utc_day column is present."""
    return get_sync_state_schema_capabilities(session).has_quota_day


def sync_state_has_leader_fence_column(session: Session) -> bool:
    """Safely check whether migration 0010 leader_fence column is present."""
    return get_sync_state_schema_capabilities(session).has_leader_fence


def scorecard_fencing_schema_ready(session: Session) -> bool:
    """Detect migration 0013 column AND sequence, caching positive results per engine only."""
    engine = _session_engine_key(session)
    if engine is not None:
        with _SCHEMA_CACHE_LOCK:
            if _SCORECARD_FENCE_SCHEMA_CACHE.get(engine) is True:
                return True
    ready = bool(session.execute(_SCORECARD_FENCE_SCHEMA_SQL).scalar())
    if engine is not None and ready:
        with _SCHEMA_CACHE_LOCK:
            _SCORECARD_FENCE_SCHEMA_CACHE[engine] = True
    return ready


def allocate_scorecard_fence(session: Session) -> int | None:
    """Allocate a globally monotonic, WAL-durable fencing token via PostgreSQL nextval().

    Returns None when migration 0013 (column or sequence) is not yet applied.
    Database and permission errors propagate so callers fail closed.
    """
    if not scorecard_fencing_schema_ready(session):
        return None
    token = session.execute(
        text("SELECT nextval('public.external_match_scorecards_fence_seq')")
    ).scalar()
    if isinstance(token, bool) or not isinstance(token, int) or token <= 0:
        raise ValueError("Allocated scorecard_fence sequence token is invalid.")
    return token


def _parse_quota_utc_day(value: str | date | None) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    text_val = value.strip()
    if len(text_val) != 10:
        return None
    try:
        return date.fromisoformat(text_val)
    except ValueError:
        return None


def _match_to_params(match: ExternalMatch) -> dict[str, Any]:
    raw_status = dict(match.raw_status or {})
    raw_status["scheduled_has_time"] = bool(match.scheduled_has_time)
    if match.match_number_label is not None:
        raw_status["match_number_label"] = match.match_number_label
    if match.series_match_number is not None:
        raw_status["series_match_number"] = match.series_match_number
    if match.series_total_matches is not None:
        raw_status["series_total_matches"] = match.series_total_matches
    return {
        "id": match.id,
        "provider": match.provider,
        "provider_match_id": match.provider_match_id,
        "name": match.name,
        "match_status": match.match_status,
        "status_text": match.status_text,
        "match_format": match.match_format,
        "category": match.category,
        "is_womens": match.is_womens,
        "tournament_name": match.tournament_name,
        "country": match.country,
        "venue": match.venue,
        "scheduled_at": match.scheduled_at,
        "scheduled_has_time": bool(match.scheduled_has_time),
        "match_number_label": match.match_number_label,
        "series_match_number": match.series_match_number,
        "series_total_matches": match.series_total_matches,
        "home_team_name": match.home_team.name,
        "home_team_short": match.home_team.short_name,
        "home_team_logo_url": match.home_team.logo_url,
        "home_team_is_placeholder": match.home_team.is_placeholder,
        "away_team_name": match.away_team.name,
        "away_team_short": match.away_team.short_name,
        "away_team_logo_url": match.away_team.logo_url,
        "away_team_is_placeholder": match.away_team.is_placeholder,
        "scores_json": json.dumps([asdict(s) for s in match.scores]),
        "target_runs": match.target_runs,
        "toss_info": match.toss_info,
        "result_summary": match.result_summary,
        "winner": match.winner,
        "source_endpoint": match.source_endpoint,
        "source_updated_at": match.source_updated_at,
        "last_provider_fetch_at": match.last_provider_fetch_at,
        "last_successful_sync_at": match.last_successful_sync_at,
        "provider_updated_at": match.provider_updated_at,
        "status_confidence": match.status_confidence,
        "status_reason": match.status_reason,
        "raw_status_json": json.dumps(raw_status),
    }


def _row_to_external_match(row: Any) -> ExternalMatch:
    raw_scores = row["scores_json"] if isinstance(row["scores_json"], list) else []
    scores = tuple(
        ExternalInningsScore(
            inning=str(s.get("inning") or "Innings"),
            runs=s.get("runs"),
            wickets=s.get("wickets"),
            overs=s.get("overs"),
        )
        for s in raw_scores
        if isinstance(s, dict)
    )
    raw_status = row["raw_status_json"] if isinstance(row["raw_status_json"], dict) else {}
    label = row["match_number_label"] or (
        raw_status.get("match_number_label") if isinstance(raw_status.get("match_number_label"), str) else None
    )
    s_num = row["series_match_number"] if row["series_match_number"] is not None else (
        raw_status.get("series_match_number") if isinstance(raw_status.get("series_match_number"), int) else None
    )
    s_tot = row["series_total_matches"] if row["series_total_matches"] is not None else (
        raw_status.get("series_total_matches") if isinstance(raw_status.get("series_total_matches"), int) else None
    )
    has_time = row["scheduled_has_time"] if row["scheduled_has_time"] is not None else bool(
        raw_status.get("scheduled_has_time", True)
    )
    return ExternalMatch(
        id=row["id"],
        provider=row["provider"],
        provider_match_id=row["provider_match_id"],
        name=row["name"],
        match_status=row["match_status"],
        status_text=row["status_text"],
        match_format=row["match_format"],
        category=row["category"],
        is_womens=bool(row["is_womens"]),
        tournament_name=row["tournament_name"],
        country=row["country"],
        venue=row["venue"],
        scheduled_at=row["scheduled_at"],
        home_team=ExternalTeam(
            name=row["home_team_name"],
            short_name=row["home_team_short"],
            logo_url=row["home_team_logo_url"],
            is_placeholder=bool(row["home_team_is_placeholder"]),
        ),
        away_team=ExternalTeam(
            name=row["away_team_name"],
            short_name=row["away_team_short"],
            logo_url=row["away_team_logo_url"],
            is_placeholder=bool(row["away_team_is_placeholder"]),
        ),
        scores=scores,
        target_runs=row["target_runs"],
        toss_info=row["toss_info"],
        result_summary=row["result_summary"],
        winner=row["winner"],
        source_endpoint=row["source_endpoint"],
        source_updated_at=row["source_updated_at"],
        last_provider_fetch_at=row["last_provider_fetch_at"],
        last_successful_sync_at=row["last_successful_sync_at"],
        provider_updated_at=row["provider_updated_at"],
        status_confidence=row["status_confidence"],
        status_reason=row["status_reason"],
        match_number_label=label,
        series_match_number=s_num,
        series_total_matches=s_tot,
        series_display_label=label,
        scheduled_has_time=bool(has_time),
        raw_status=raw_status,
    )


def _row_to_external_scorecard(row: Any) -> tuple[ExternalMatchScorecard, tuple[int, int, int] | None]:
    raw_inns = row["innings_json"] if isinstance(row["innings_json"], list) else []
    inns: list[ExternalScorecardInnings] = []
    for sc in raw_inns:
        if not isinstance(sc, dict):
            continue
        bats = tuple(
            ExternalBattingEntry(
                player_name=str(b.get("player_name") or ""),
                dismissal=b.get("dismissal"),
                runs=b.get("runs"),
                balls=b.get("balls"),
                fours=b.get("fours"),
                sixes=b.get("sixes"),
                strike_rate=b.get("strike_rate"),
                provider_player_id=b.get("provider_player_id"),
            )
            for b in (sc.get("batting") or [])
            if isinstance(b, dict) and b.get("player_name")
        )
        bowls = tuple(
            ExternalBowlingEntry(
                player_name=str(bw.get("player_name") or ""),
                overs=bw.get("overs"),
                maidens=bw.get("maidens"),
                runs=bw.get("runs"),
                wickets=bw.get("wickets"),
                economy=bw.get("economy"),
                wides=bw.get("wides"),
                no_balls=bw.get("no_balls"),
                provider_player_id=bw.get("provider_player_id"),
            )
            for bw in (sc.get("bowling") or [])
            if isinstance(bw, dict) and bw.get("player_name")
        )
        fows = tuple(
            ExternalFallOfWicket(label=str(f.get("label") or ""))
            for f in (sc.get("fall_of_wickets") or [])
            if isinstance(f, dict) and f.get("label")
        )
        inns.append(
            ExternalScorecardInnings(
                inning=str(sc.get("inning") or "Innings"),
                batting=bats,
                bowling=bowls,
                extras_total=sc.get("extras_total"),
                extras_detail=sc.get("extras_detail"),
                total_summary=sc.get("total_summary"),
                fall_of_wickets=fows,
            )
        )
    pid = row["match_id"].split(":", 1)[-1] if ":" in row["match_id"] else row["match_id"]
    provider = row["match_id"].split(":", 1)[0] if ":" in row["match_id"] else "cricketdata"
    progress_raw = row["progress_json"] if isinstance(row["progress_json"], dict) else None
    progress_tuple: tuple[int, int, int] | None = None
    if progress_raw is not None:
        try:
            progress_tuple = (
                int(progress_raw.get("innings", 0)),
                int(progress_raw.get("balls", 0)),
                int(progress_raw.get("runs", 0)),
            )
        except (TypeError, ValueError):
            progress_tuple = None
    scorecard = ExternalMatchScorecard(
        match_id=row["match_id"],
        provider=provider,
        provider_match_id=pid,
        innings=tuple(inns),
        partnerships=tuple(row["partnerships_json"] or ()),
        ball_by_ball_available=bool(row["ball_by_ball_available"]),
        ball_by_ball=tuple(row["ball_by_ball_json"] or ()),
        toss_info=row["toss_info"],
        result_summary=row["result_summary"],
        winner=row["winner"],
        player_of_the_match=row["player_of_the_match"],
        fetched_at=row["fetched_at"],
    )
    return scorecard, progress_tuple


def _to_utc_datetime(value: datetime | None) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _normalize_fingerprint_value(
    col: str,
    val: Any,
    *,
    strip_raw_status_keys: frozenset[str] = frozenset(),
) -> Any:
    if isinstance(val, datetime):
        utc_val = _to_utc_datetime(val)
        return utc_val.isoformat() if utc_val is not None else None
    if col in _MATCH_JSONB_COLUMNS and isinstance(val, str):
        try:
            parsed = json.loads(val)
        except ValueError:
            return val
        if col == "raw_status_json" and strip_raw_status_keys and isinstance(parsed, dict):
            parsed = {k: v for k, v in parsed.items() if k not in strip_raw_status_keys}
        return json.dumps(parsed, sort_keys=True, separators=(",", ":"))
    if isinstance(val, (bool, int, float, str)) or val is None:
        return val
    return str(val)


def _fingerprint_columns(
    match: ExternalMatch,
    columns: tuple[str, ...],
    *,
    strip_raw_status_keys: frozenset[str] = frozenset(),
) -> str:
    params = _match_to_params(match)
    normalized = {
        col: _normalize_fingerprint_value(
            col,
            params[col],
            strip_raw_status_keys=strip_raw_status_keys,
        )
        for col in columns
    }
    payload = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def match_content_fingerprint(match: ExternalMatch) -> str:
    """Return a deterministic SHA-256 hex fingerprint of persisted cricket-content columns.

    Covers 34 content columns (including provider_updated_at) while excluding the 4 volatile
    fetch/sync metadata columns and raw_status_json['endpoint'] so unchanged provider polls
    and endpoint alternation do not defeat delta persistence.
    """
    return _fingerprint_columns(
        match,
        _MATCH_CONTENT_FINGERPRINT_COLUMNS,
        strip_raw_status_keys=_RAW_STATUS_OPERATIONAL_KEYS,
    )


def match_operational_fingerprint(match: ExternalMatch) -> str:
    """Return a deterministic SHA-256 hex fingerprint of the 4 operational fetch/sync columns."""
    return _fingerprint_columns(match, _MATCH_OPERATIONAL_FINGERPRINT_COLUMNS)


def match_persistence_fingerprint(match: ExternalMatch) -> str:
    """Return a deterministic SHA-256 hex fingerprint of all 38 persisted match columns."""
    return _fingerprint_columns(match, _MATCH_INSERT_COLUMNS)


def _match_precedence_key(match: ExternalMatch) -> tuple[int, int, float, int, float, int, int]:
    """Deterministic tie-breaker preferring verified, newer, terminal, score-bearing rows."""
    conf_rank = _STATUS_CONFIDENCE_RANK.get(match.status_confidence, 0)
    prov_dt = _to_utc_datetime(match.provider_updated_at)
    fetch_dt = _to_utc_datetime(match.last_provider_fetch_at)
    is_terminal = 1 if match.match_status in _TERMINAL_MATCH_STATUSES else 0
    return (
        conf_rank,
        1 if prov_dt is not None else 0,
        prov_dt.timestamp() if prov_dt is not None else float("-inf"),
        1 if fetch_dt is not None else 0,
        fetch_dt.timestamp() if fetch_dt is not None else float("-inf"),
        is_terminal,
        len(match.scores),
    )


def _prepare_match_upsert_params(matches: list[ExternalMatch]) -> list[dict[str, Any]]:
    """Filter, deduplicate across id & (provider, provider_match_id), and sort by id ASC."""
    by_id: dict[str, ExternalMatch] = {}
    by_provider_key: dict[tuple[str, str], str] = {}

    for match in matches:
        if match.id == "demo" or match.id != f"{match.provider}:{match.provider_match_id}":
            continue
        provider_key = (match.provider, match.provider_match_id)
        existing_by_id = by_id.get(match.id)
        existing_pk_id = by_provider_key.get(provider_key)
        existing_by_pk = by_id.get(existing_pk_id) if existing_pk_id is not None else None

        cand_key = _match_precedence_key(match)
        if existing_by_id is not None:
            if cand_key <= _match_precedence_key(existing_by_id):
                logger.warning(
                    "Resolved duplicate external match id '%s' by retaining higher-precedence record.",
                    match.id,
                )
                continue
            logger.warning(
                "Resolved duplicate external match id '%s' by promoting higher-precedence record.",
                match.id,
            )
        if existing_by_pk is not None and existing_by_pk.id != match.id:
            if cand_key <= _match_precedence_key(existing_by_pk):
                logger.warning(
                    "Resolved conflicting external match provider identity for '%s' by retaining '%s'.",
                    match.id,
                    existing_by_pk.id,
                )
                continue
            logger.warning(
                "Resolved conflicting external match provider identity by replacing '%s' with '%s'.",
                existing_by_pk.id,
                match.id,
            )

        if existing_by_id is not None:
            old_pk = (existing_by_id.provider, existing_by_id.provider_match_id)
            if old_pk != provider_key and by_provider_key.get(old_pk) == existing_by_id.id:
                del by_provider_key[old_pk]
        if existing_by_pk is not None and existing_by_pk.id != match.id:
            by_id.pop(existing_by_pk.id, None)

        by_id[match.id] = match
        by_provider_key[provider_key] = match.id

    ordered = sorted(by_id.values(), key=lambda m: m.id)
    return [_match_to_params(m) for m in ordered]


def _build_match_upsert_batch_sql(row_count: int) -> tuple[Any, list[str]]:
    """Build a parameterized multi-row INSERT ... VALUES (...), (...) ON CONFLICT statement."""
    value_groups: list[str] = []
    for idx in range(row_count):
        placeholders = [
            f"CAST(:{col}_{idx} AS jsonb)" if col in _MATCH_JSONB_COLUMNS else f":{col}_{idx}"
            for col in _MATCH_INSERT_COLUMNS
        ]
        value_groups.append(f"({', '.join(placeholders)})")
    stmt = text(
        f"INSERT INTO public.external_matches ({_MATCH_INSERT_COLS_SQL}) "
        f"VALUES {', '.join(value_groups)} "
        f"{_UPSERT_MATCH_ON_CONFLICT_SQL}"
    )
    return stmt, value_groups


def upsert_external_matches_with_counts(
    session: Session,
    matches: list[ExternalMatch],
    *,
    commit: bool = True,
) -> MatchBatchUpsertResult:
    """Persist external matches in deterministic multi-row chunks (max 100 rows/statement)."""
    valid_params = _prepare_match_upsert_params(matches)
    attempted = len(valid_params)
    if attempted == 0:
        return MatchBatchUpsertResult(attempted=0, affected=0, skipped=0)

    total_affected = 0
    rowcount_exact = True
    try:
        for start in range(0, attempted, _MATCH_UPSERT_CHUNK_SIZE):
            chunk = valid_params[start : start + _MATCH_UPSERT_CHUNK_SIZE]
            if len(chunk) == 1:
                result = session.execute(_UPSERT_MATCH_SQL, chunk[0])
            else:
                stmt, _groups = _build_match_upsert_batch_sql(len(chunk))
                flat_params: dict[str, Any] = {}
                for idx, row_params in enumerate(chunk):
                    for col in _MATCH_INSERT_COLUMNS:
                        flat_params[f"{col}_{idx}"] = row_params[col]
                result = session.execute(stmt, flat_params)

            rc = getattr(result, "rowcount", None)
            if isinstance(rc, int) and not isinstance(rc, bool) and rc >= 0:
                total_affected += min(rc, len(chunk))
            else:
                rowcount_exact = False
                total_affected += len(chunk)

        if commit:
            session.commit()
    except BaseException:
        if commit:
            session.rollback()
        raise

    skipped = (attempted - total_affected) if rowcount_exact else None
    return MatchBatchUpsertResult(
        attempted=attempted,
        affected=total_affected,
        skipped=skipped,
    )


def upsert_external_matches(
    session: Session,
    matches: list[ExternalMatch],
    *,
    commit: bool = True,
) -> int:
    """Persist normalized external matches idempotently inside the caller's transaction."""
    return upsert_external_matches_with_counts(session, matches, commit=commit).affected


def load_external_matches(session: Session) -> list[ExternalMatch]:
    """Restore persisted external matches after backend restart."""
    rows = session.execute(
        text(
            f"""
            SELECT {_MATCH_SELECT_COLS}
            FROM public.external_matches
            ORDER BY scheduled_at ASC NULLS LAST, id ASC
            """
        )
    ).mappings()
    return [_row_to_external_match(row) for row in rows]


def search_persisted_external_matches(
    session: Session,
    *,
    teams: tuple[str, ...] = (),
    match_id: str | None = None,
    limit: int = 80,
) -> list[ExternalMatch]:
    """Bounded, indexed read of persisted external matches for Ask Match AI."""
    if match_id:
        row = session.execute(
            text(f"SELECT {_MATCH_SELECT_COLS} FROM public.external_matches WHERE id = :id"),
            {"id": match_id},
        ).mappings().first()
        return [_row_to_external_match(row)] if row is not None else []

    if teams:
        clauses: list[str] = []
        params: dict[str, Any] = {"lim": max(1, min(limit, 200))}
        for idx, team in enumerate(teams[:4]):
            key = f"t{idx}"
            params[key] = f"%{team.strip().lower()}%"
            clauses.append(
                f"(lower(home_team_name) LIKE :{key} OR lower(away_team_name) LIKE :{key} "
                f"OR lower(COALESCE(home_team_short, '')) = :eq{idx} "
                f"OR lower(COALESCE(away_team_short, '')) = :eq{idx} "
                f"OR lower(name) LIKE :{key})"
            )
            params[f"eq{idx}"] = team.strip().lower()
        where_sql = " OR ".join(clauses)
        rows = session.execute(
            text(
                f"""
                SELECT {_MATCH_SELECT_COLS}
                FROM public.external_matches
                WHERE {where_sql}
                ORDER BY scheduled_at DESC NULLS LAST, id ASC
                LIMIT :lim
                """
            ),
            params,
        ).mappings()
        return [_row_to_external_match(r) for r in rows]

    rows = session.execute(
        text(
            f"""
            SELECT {_MATCH_SELECT_COLS}
            FROM public.external_matches
            ORDER BY
                CASE match_status
                    WHEN 'live' THEN 0
                    WHEN 'upcoming' THEN 1
                    WHEN 'postponed' THEN 2
                    WHEN 'completed' THEN 3
                    ELSE 4
                END,
                scheduled_at DESC NULLS LAST,
                id ASC
            LIMIT :lim
            """
        ),
        {"lim": max(1, min(limit, 200))},
    ).mappings()
    return [_row_to_external_match(r) for r in rows]


def upsert_external_scorecard(
    session: Session,
    scorecard: ExternalMatchScorecard,
    *,
    progress_key: tuple[int, int, int] | None = None,
    scorecard_fence: int | None = None,
    commit: bool = True,
) -> bool:
    """Persist a fenced scorecard referencing an existing external_matches row safely."""
    if (
        scorecard_fence is None
        or isinstance(scorecard_fence, bool)
        or not isinstance(scorecard_fence, int)
        or scorecard_fence <= 0
    ):
        raise ValueError("A positive integer scorecard_fence token is required.")
    if not scorecard_fencing_schema_ready(session):
        raise ValueError("Migration 0013 scorecard fencing column or sequence is missing.")
    progress_json = (
        json.dumps({"innings": progress_key[0], "balls": progress_key[1], "runs": progress_key[2]})
        if progress_key is not None
        else None
    )
    try:
        written_fence = session.execute(
            _UPSERT_SCORECARD_SQL,
            {
                "match_id": scorecard.match_id,
                "innings_json": json.dumps([asdict(i) for i in scorecard.innings]),
                "partnerships_json": json.dumps(list(scorecard.partnerships)),
                "bbb_available": scorecard.ball_by_ball_available,
                "bbb_json": json.dumps(list(scorecard.ball_by_ball)),
                "toss_info": scorecard.toss_info,
                "result_summary": scorecard.result_summary,
                "winner": scorecard.winner,
                "player_of_the_match": scorecard.player_of_the_match,
                "progress_json": progress_json,
                "scorecard_fence": scorecard_fence,
                "fetched_at": scorecard.fetched_at or datetime.now(timezone.utc),
            },
        ).scalar()
        accepted = written_fence is not None
        if commit:
            if accepted:
                session.commit()
            else:
                session.rollback()
        return accepted
    except BaseException:
        if commit:
            session.rollback()
        raise


def persist_external_scorecard_bundle(
    session: Session,
    *,
    scorecard: ExternalMatchScorecard,
    match_record: ExternalMatch | None = None,
    progress_key: tuple[int, int, int] | None = None,
    scorecard_fence: int | None = None,
) -> ScorecardBundlePersistResult:
    """Atomically fence and upsert a scorecard and optional parent match in one transaction.

    Checks migration 0013 and row-level scorecard_fence BEFORE mutating external_matches,
    and rolls back the entire transaction if a concurrent insert wins with >= scorecard_fence.
    Does not touch public.cricket_sync_state (which remains fenced strictly by leader_fence).
    """
    if (
        scorecard.match_id == "demo"
        or scorecard.match_id != f"{scorecard.provider}:{scorecard.provider_match_id}"
    ):
        raise ValueError("Invalid canonical scorecard match identity.")
    if match_record is not None and (
        match_record.id == "demo"
        or match_record.id != f"{match_record.provider}:{match_record.provider_match_id}"
        or match_record.id != scorecard.match_id
    ):
        raise ValueError("Parent external match record does not match scorecard identity.")
    if (
        scorecard_fence is None
        or isinstance(scorecard_fence, bool)
        or not isinstance(scorecard_fence, int)
        or scorecard_fence <= 0
    ):
        logger.warning(
            "Rejected scorecard bundle write for '%s': invalid scorecard_fence.",
            scorecard.match_id,
        )
        return ScorecardBundlePersistResult(
            status="invalid_fence",
            match_written=0,
            scorecard_written=False,
        )
    if not scorecard_fencing_schema_ready(session):
        logger.warning(
            "Skipped fenced scorecard bundle write for '%s' (fence=%d): migration 0013 column or sequence is absent.",
            scorecard.match_id,
            scorecard_fence,
        )
        return ScorecardBundlePersistResult(
            status="schema_missing",
            match_written=0,
            scorecard_written=False,
        )
    try:
        # Lock existing scorecard row (if any) and reject stale tokens BEFORE touching external_matches.
        existing_fence = session.execute(
            text(
                """
                SELECT scorecard_fence
                FROM public.external_match_scorecards
                WHERE match_id = :match_id
                FOR UPDATE
                """
            ),
            {"match_id": scorecard.match_id},
        ).scalar()
        if existing_fence is not None:
            if isinstance(existing_fence, bool) or not isinstance(existing_fence, int) or existing_fence < 0:
                session.rollback()
                raise ValueError("Persisted scorecard_fence is invalid.")
            if scorecard_fence <= existing_fence:
                session.rollback()
                return ScorecardBundlePersistResult(
                    status="stale_fence",
                    match_written=0,
                    scorecard_written=False,
                )

        match_written = 0
        if match_record is not None:
            match_written = upsert_external_matches(session, [match_record], commit=False)
        scorecard_written = upsert_external_scorecard(
            session,
            scorecard,
            progress_key=progress_key,
            scorecard_fence=scorecard_fence,
            commit=False,
        )
        if not scorecard_written:
            # A concurrent first insert committed >= scorecard_fence; roll back external_matches too.
            session.rollback()
            return ScorecardBundlePersistResult(
                status="stale_fence",
                match_written=0,
                scorecard_written=False,
            )
        session.commit()
        return ScorecardBundlePersistResult(
            status="committed",
            match_written=match_written,
            scorecard_written=True,
        )
    except BaseException:
        session.rollback()
        raise


def load_external_scorecard_state_by_match_id(
    session: Session,
    match_id: str,
) -> ScorecardDbState:
    """Load a persisted scorecard and its committed scorecard_fence without swallowing DB errors."""
    row = session.execute(
        text(
            """
            SELECT match_id, innings_json, partnerships_json,
                   ball_by_ball_available, ball_by_ball_json,
                   toss_info, result_summary, winner, player_of_the_match,
                   progress_json, scorecard_fence, fetched_at
            FROM public.external_match_scorecards
            WHERE match_id = :match_id
            """
        ),
        {"match_id": match_id},
    ).mappings().first()
    if row is None:
        return ScorecardDbState(scorecard=None, progress=None, scorecard_fence=None)
    fence = row["scorecard_fence"]
    if isinstance(fence, bool) or not isinstance(fence, int) or fence < 0:
        raise ValueError("Persisted scorecard_fence is invalid.")
    sc, prog = _row_to_external_scorecard(row)
    return ScorecardDbState(scorecard=sc, progress=prog, scorecard_fence=fence)


def load_external_scorecard_by_match_id(
    session: Session,
    match_id: str,
) -> tuple[ExternalMatchScorecard, tuple[int, int, int] | None] | None:
    """Load one persisted scorecard on demand without reading every scorecard."""
    row = session.execute(
        text(
            """
            SELECT match_id, innings_json, partnerships_json,
                   ball_by_ball_available, ball_by_ball_json,
                   toss_info, result_summary, winner, player_of_the_match,
                   progress_json, fetched_at
            FROM public.external_match_scorecards
            WHERE match_id = :match_id
            """
        ),
        {"match_id": match_id},
    ).mappings().first()
    if row is None:
        return None
    return _row_to_external_scorecard(row)


def load_external_scorecards_with_progress(
    session: Session,
) -> tuple[dict[str, ExternalMatchScorecard], dict[str, tuple[int, int, int]]]:
    """Restore persisted scorecards plus progress tuples so completed/live cards survive restarts."""
    rows = session.execute(
        text(
            """
            SELECT match_id, innings_json, partnerships_json,
                   ball_by_ball_available, ball_by_ball_json,
                   toss_info, result_summary, winner, player_of_the_match,
                   progress_json, fetched_at
            FROM public.external_match_scorecards
            """
        )
    ).mappings()
    scorecards: dict[str, ExternalMatchScorecard] = {}
    progress: dict[str, tuple[int, int, int]] = {}
    for row in rows:
        sc, prog = _row_to_external_scorecard(row)
        scorecards[sc.match_id] = sc
        if prog is not None:
            progress[sc.match_id] = prog
    return scorecards, progress


def load_external_scorecards(session: Session) -> dict[str, ExternalMatchScorecard]:
    """Restore persisted scorecards (compatibility wrapper)."""
    scorecards, _progress = load_external_scorecards_with_progress(session)
    return scorecards


def save_sync_state_with_status(
    session: Session,
    snapshot: ProviderStatusSnapshot,
    *,
    fencing_token: int | None = None,
    commit: bool = True,
) -> SyncStateWriteStatus:
    """Persist scheduler/quota health metadata atomically and return an explicit status."""
    if fencing_token is not None:
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token <= 0:
            logger.warning("Rejected cricket_sync_state write with invalid leader fencing token.")
            return "invalid_fence"

    caps = get_sync_state_schema_capabilities(session)
    if fencing_token is not None and not caps.has_leader_fence:
        # Fail closed: never perform an unfenced leader write when migration 0010 is absent.
        logger.warning(
            "Skipped fenced cricket_sync_state write (fence=%d): migration 0010 leader_fence column is absent.",
            fencing_token,
        )
        return "schema_missing"

    quota_day = (
        _parse_quota_utc_day(snapshot.quota_utc_day)
        if snapshot.hits_today is not None
        else None
    )
    has_leader_fence_col = caps.has_leader_fence
    has_quota_day_col = caps.has_quota_day
    params: dict[str, Any] = {
        "provider": snapshot.provider,
        "status": snapshot.status,
        "last_live_sync_at": snapshot.last_live_sync_at,
        "last_fixture_sync_at": snapshot.last_fixture_sync_at,
        "last_completed_sync_at": snapshot.last_completed_sync_at,
        "last_attempted_fetch_at": snapshot.last_attempted_fetch_at,
        "next_live_refresh_at": snapshot.next_live_refresh_at,
        "scheduler_state": snapshot.scheduler_state,
        "hits_today": snapshot.hits_today,
        "hits_limit": snapshot.hits_limit,
        "quota_utc_day": quota_day,
        "error_category": snapshot.error_category,
    }

    if has_leader_fence_col:
        # Unfenced callers pass 0 so they cannot overwrite a row owned by a fenced leader (>= 1).
        effective_fence = fencing_token if fencing_token is not None else 0
        params["leader_fence"] = effective_fence
        sql = (
            _UPSERT_SYNC_STATE_SQL_WITH_QUOTA_DAY_AND_FENCE
            if has_quota_day_col
            else _UPSERT_SYNC_STATE_SQL_LEGACY_WITH_FENCE
        )
        written_fence = session.execute(sql, params).scalar()
        accepted = written_fence is not None
        if not accepted:
            logger.warning(
                "Rejected stale cricket_sync_state write (fence=%d) for provider '%s'.",
                effective_fence,
                snapshot.provider,
            )
            if commit:
                session.rollback()
            return "stale_fence"
        if commit:
            session.commit()
        return "committed"

    sql = _UPSERT_SYNC_STATE_SQL_WITH_QUOTA_DAY if has_quota_day_col else _UPSERT_SYNC_STATE_SQL_LEGACY
    session.execute(sql, params)
    if commit:
        session.commit()
    return "committed"


def save_sync_state(
    session: Session,
    snapshot: ProviderStatusSnapshot,
    *,
    fencing_token: int | None = None,
    commit: bool = True,
) -> bool:
    """Boolean compatibility wrapper around save_sync_state_with_status()."""
    status = save_sync_state_with_status(
        session,
        snapshot,
        fencing_token=fencing_token,
        commit=commit,
    )
    return status == "committed"


def load_sync_state(session: Session, provider: str = "cricketdata") -> ProviderStatusSnapshot | None:
    """Restore persisted scheduler/quota state (never stores credentials)."""
    has_quota_day_col = sync_state_has_quota_day_column(session)
    quota_day_expr = "quota_utc_day" if has_quota_day_col else "NULL::date AS quota_utc_day"
    row = session.execute(
        text(
            f"""
            SELECT provider, status, last_live_sync_at, last_fixture_sync_at,
                   last_completed_sync_at, last_attempted_fetch_at, next_live_refresh_at,
                   scheduler_state, hits_today, hits_limit, {quota_day_expr}, error_category
            FROM public.cricket_sync_state
            WHERE provider = :provider
            """
        ),
        {"provider": provider},
    ).mappings().first()
    if row is None:
        return None
    raw_quota_day = _parse_quota_utc_day(row["quota_utc_day"])
    attribution = (
        "Powered by SportScore"
        if row["provider"] == "sportscore"
        else "Data powered by CricketData.org"
    )
    return ProviderStatusSnapshot(
        provider=row["provider"],
        is_configured=True,
        status=row["status"],
        attribution=attribution,
        last_live_sync_at=row["last_live_sync_at"],
        last_fixture_sync_at=row["last_fixture_sync_at"],
        last_completed_sync_at=row["last_completed_sync_at"],
        last_attempted_fetch_at=row["last_attempted_fetch_at"],
        next_live_refresh_at=row["next_live_refresh_at"],
        scheduler_state=row["scheduler_state"],
        hits_today=row["hits_today"],
        hits_limit=row["hits_limit"],
        quota_utc_day=raw_quota_day.isoformat() if raw_quota_day is not None else None,
        error_category=row["error_category"],
        persistence_mode="database",
    )


def persist_sync_service_state(
    session: Session,
    service: Any,
    settings: Any | None = None,
    *,
    fencing_token: int | None = None,
    matches: list[ExternalMatch] | None = None,
) -> SyncServicePersistResult:
    """Atomically fence sync state and persist dirty (or full) match records in one TX."""
    try:
        # Acquire row lock and verify leader_fence on cricket_sync_state FIRST so a stale
        # leader rolls back cleanly before mutating any public.external_matches rows.
        write_status = save_sync_state_with_status(
            session,
            service.get_status(settings),
            fencing_token=fencing_token,
            commit=False,
        )
        if write_status != "committed":
            session.rollback()
            return SyncServicePersistResult(status=write_status, matches_written=0)
        records = service.export_all_records() if matches is None else matches
        written = upsert_external_matches(session, records, commit=False) if records else 0
        session.commit()
        return SyncServicePersistResult(status="committed", matches_written=written)
    except BaseException:
        session.rollback()
        raise


def hydrate_sync_service_from_db(session: Session, service: Any) -> tuple[int, int, int]:
    """Restore persisted matches, scorecards, progress tuples, and sync state."""
    records = load_external_matches(session)
    scorecards, progress = load_external_scorecards_with_progress(session)
    state = load_sync_state(session, service.provider.provider_name)
    verified, quarantined = service.hydrate_from_records(
        records,
        sync_state=state,
        scorecards=scorecards,
        scorecard_progress=progress,
    )
    return verified, quarantined, len(scorecards)
