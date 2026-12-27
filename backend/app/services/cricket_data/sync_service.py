"""Orchestration, throttling, deduplication, and background sync for real cricket data."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
import inspect
import logging
import re
import threading
import time
from typing import Any, Literal

from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError

from app.core.config import Settings, get_settings
from app.core.timezone import ist_date_iso
from app.db.session import DatabaseUnavailableError, database_manager
from app.services.cricket_data.base import (
    CricketDataAuthError,
    CricketDataCoordinationError,
    CricketDataError,
    CricketDataNotFoundError,
    CricketDataPersistenceError,
    CricketDataProvider,
    CricketDataQuotaGuardError,
    CricketDataRateLimitError,
    CricketDataSyncDisabledError,
    CricketDataTimeoutError,
    ExternalMatch,
    ExternalMatchScorecard,
    ProviderHealthState,
    ProviderStatusSnapshot,
    SchedulerState,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.coordinator import (
    CricketDataCoordinator,
    DistributedReservation,
    LEADER_RENEW_INTERVAL_SECONDS,
    LeaderLease,
    SCORECARD_LOCK_RENEW_INTERVAL_SECONDS,
    ScorecardLockLease,
    SharedQuotaSnapshot,
    SharedScheduleSnapshot,
    compute_api_key_scope,
    normalize_utc_day,
)
from app.services.cricket_data.normalizer import (
    format_ordinal,
    normalize_series_name,
    reconcile_series_odi_formats,
)
from app.services.cricket_data.persistence import (
    ScorecardDbState,
    SyncServicePersistResult,
    SyncStateWriteStatus,
    allocate_scorecard_fence,
    external_tables_exist,
    hydrate_sync_service_from_db,
    load_external_matches,
    load_external_scorecard_by_match_id,
    load_external_scorecard_state_by_match_id,
    load_external_scorecards_with_progress,
    load_sync_state,
    match_content_fingerprint,
    persist_external_scorecard_bundle,
    persist_sync_service_state,
    save_sync_state_with_status,
    scorecard_fencing_schema_ready,
    search_persisted_external_matches,
)
from app.services.cricket_data.provider_client import CricketDataOrgClient
from app.services.cricket_data.registry import ConflictRecord, detect_match_conflict, provider_registry
from app.services.cricket_data.sportscore_client import SportScoreClient
from app.services.cricket_data.status_validator import (
    classify_innings_phase,
    compute_freshness,
    is_eligible_live_match,
    validate_match_for_public_display,
)
from app.services.external_updates import (
    build_update_fingerprint,
    record_external_match_updates,
    schedule_external_update_ai_enrichment,
)
from app.websocket.hub import live_event_hub

logger = logging.getLogger(__name__)

_SEARCH_STOP_WORDS = frozenset({"vs", "v", "v.", "at", "and", "the", "of"})
_STARTUP_MIN_DELAY_SECONDS = 30.0
_STARTUP_OVERDUE_LIVE_DELAY_SECONDS = 60.0
_STARTUP_OVERDUE_FIXTURE_DELAY_SECONDS = 120.0
_FIXTURE_RETRY_DELAY_SECONDS = 300.0
# Reserve 25 hits for live scores so fixtures and automatic scorecards cannot starve live play.
_FIXTURE_LIVE_RESERVE_HITS = 25
_AUTO_SCORECARD_LIVE_RESERVE_HITS = 25
_AUTO_SCORECARD_GLOBAL_SPACING_SECONDS = 900.0
_SPORTSCORE_SCORECARD_GLOBAL_SPACING_SECONDS = 20.0
_SPORTSCORE_IDLE_REFRESH_SECONDS = 300.0
_STANDBY_DB_REFRESH_INTERVAL_SECONDS = 30.0
_STANDBY_DB_REFRESH_ERROR_BACKOFF_BASE_SECONDS = 15.0
_STANDBY_DB_REFRESH_ERROR_BACKOFF_MAX_SECONDS = 60.0
_AUTO_SCORECARD_GLOBAL_CACHE_KEY = "scorecard-auto-global-cooldown"
_SPORTSCORE_SCORECARD_GLOBAL_CACHE_KEY = "scorecard-auto-global-cooldown:sportscore"
_SPORTSCORE_SCORECARD_RETRY_CACHE_PREFIX = "scorecard-auto-retry:sportscore:"
_SPORTSCORE_SCORECARD_CACHE_PREFIX = "scorecard:sportscore:"
_SPORTSCORE_SCORECARD_EMPTY_PREFIX = "scorecard-empty:sportscore:"
_AUTO_SCORECARD_LIVE_REFRESH_SECONDS = 600.0
_SPORTSCORE_SCORECARD_LIVE_REFRESH_SECONDS = 90.0
_AUTO_SCORECARD_STALE_PRIORITY_SECONDS = 3600.0
_SPORTSCORE_SCORECARD_STALE_PRIORITY_SECONDS = 180.0
_SPORTSCORE_SCORECARD_DOMESTIC_STALE_PRIORITY_SECONDS = 600.0
_AUTO_SCORECARD_RETRY_SECONDS = 1800.0
_SPORTSCORE_SCORECARD_RETRY_SECONDS = 90.0
_AUTO_SCORECARD_TRANSIENT_RETRY_SECONDS = 120.0
_SPORTSCORE_SCORECARD_TRANSIENT_RETRY_SECONDS = 30.0
_SPORTSCORE_SCORECARD_CACHE_TTL_SECONDS = 60
_AUTO_SCORECARD_NOT_FOUND_LIVE_TTL_SECONDS = 3600
_SPORTSCORE_SCORECARD_NOT_FOUND_LIVE_TTL_SECONDS = 300
_AUTO_SCORECARD_NOT_FOUND_TERMINAL_TTL_SECONDS = 86400
_LIVE_QUERY_STATUS_ALIASES = frozenset(
    {"live", "in_progress", "in progress", "in-progress", "first_innings", "second_innings"}
)
_SCORECARD_CATEGORY_PRIORITY = {
    "international": 0,
    "franchise": 1,
    "domestic": 2,
    "other": 3,
}
_AUTO_SCORECARD_LIVE_EMPTY_TTL_SECONDS = 1800
_SPORTSCORE_SCORECARD_LIVE_EMPTY_TTL_SECONDS = 300
_AUTO_SCORECARD_TERMINAL_EMPTY_TTL_SECONDS = 86400
_DROPPED_LIVE_RECONCILE_MIN_ABSENCE_SECONDS = 180.0
_DROPPED_LIVE_RECONCILE_GLOBAL_SPACING_SECONDS = 15.0
_DROPPED_LIVE_RECONCILE_RETRY_SECONDS = 600.0
_DROPPED_LIVE_RECONCILE_TRANSIENT_RETRY_SECONDS = 60.0
_DROPPED_LIVE_RECONCILE_NOT_FOUND_TTL_SECONDS = 3600
_DROPPED_LIVE_RECONCILE_GLOBAL_CACHE_KEY = "dropped-live-reconcile-global:"
_DROPPED_LIVE_RECONCILE_RETRY_CACHE_PREFIX = "dropped-live-reconcile:"
_AUTO_SCORECARD_RETRY_CACHE_PREFIX = "scorecard-auto-retry:"
_AUTO_SCORECARD_CACHE_MAX_ENTRIES = 256
_DB_RECOVERY_BASE_DELAY_SECONDS = 30.0
_DB_RECOVERY_MAX_DELAY_SECONDS = 300.0
_DB_RECOVERY_MAX_BACKOFF_EXPONENT = 10
# Bounded operational freshness-metadata flush intervals (keeps restart freshness accurate without per-poll writes).
_LIVE_FRESHNESS_PERSIST_INTERVAL_SECONDS = 300.0
_NON_LIVE_FRESHNESS_PERSIST_INTERVAL_SECONDS = 21600.0
# Drain budget inside stop()'s 8s timeout so short in-flight commits retain caller locks.
_PERSIST_CANCEL_DRAIN_SECONDS = 6.0
# Bounded event-loop wait for _db_persist_lock avoids blocking executor threads during DB stalls.
_DB_PERSIST_LOCK_WAIT_SECONDS = 2.0
_DB_PERSIST_LOCK_POLL_SECONDS = 0.05
ScorecardPersistStatus = Literal[
    "persisted",
    "stale_skipped",
    "memory_mode",
    "schema_missing",
    "failed",
]
DbPersistenceState = Literal["uninitialized", "memory_mode", "degraded", "database"]


@dataclass(frozen=True)
class ScorecardPersistOutcome:
    """Explicit internal outcome for atomic scorecard persistence."""

    status: ScorecardPersistStatus
    authoritative_scorecard: ExternalMatchScorecard | None = None
    authoritative_progress: tuple[int, int, int] | None = None
    authoritative_match: ExternalMatch | None = None


def _ensure_utc_datetime(value: Any) -> datetime | None:
    """Normalize a datetime value to timezone-aware UTC; return None if missing or invalid."""
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


_VALID_OVERS_RE = re.compile(r"^(\d+)(?:\.([0-6]))?$")
_GHOST_LIVE_ABSENCE_SECONDS = 1800.0


def overs_to_balls(overs_str: str | None) -> int:
    """Strictly convert cricket overs notation (e.g. '3.5' = 23 balls, '49.6' = 300 balls).

    Never treats 10.1 as decimal 10.1 and rejects malformed values (e.g. '10.9', '10.20', '-1').
    """
    if not overs_str:
        return 0
    cleaned = overs_str.strip()
    if not cleaned:
        return 0
    m = _VALID_OVERS_RE.match(cleaned)
    if m is None:
        return 0
    completed_overs = int(m.group(1))
    raw_balls = int(m.group(2)) if m.group(2) is not None else 0
    extra_overs, rem_balls = divmod(raw_balls, 6)
    return (completed_overs + extra_overs) * 6 + rem_balls


def _match_progress_key(match: ExternalMatch) -> tuple[int, int, int]:
    """Return comparable monotonic progress tuple (innings_count, total_balls, total_runs)."""
    total_balls = sum(overs_to_balls(s.overs) for s in match.scores)
    total_runs = sum((s.runs or 0) for s in match.scores)
    return (len(match.scores), total_balls, total_runs)


def _scorecard_bowling_balls(scorecard: ExternalMatchScorecard) -> int | None:
    """Return total legal balls from player-level bowling lines, or None when absent/zero."""
    sc_inns_with_bowl = [inn for inn in scorecard.innings if inn.bowling]
    if not sc_inns_with_bowl:
        return None
    sc_balls = sum(overs_to_balls(bw.overs) for inn in sc_inns_with_bowl for bw in inn.bowling)
    return sc_balls if sc_balls > 0 else None


def _scorecard_populated_innings_count(scorecard: ExternalMatchScorecard) -> int:
    return sum(1 for inn in scorecard.innings if inn.batting or inn.bowling)


_NON_DISMISSAL_RE = re.compile(
    r"\b(?:not\s*out|did\s*not\s*bat|retired\s*hurt|absent\s*hurt|yet\s*to\s*bat)\b",
    re.IGNORECASE,
)


def _scorecard_dismissed_batters(scorecard: ExternalMatchScorecard) -> int | None:
    """Return dismissed batter count only when every batting entry supplies dismissal text.

    Returning None when any batter lacks dismissal text avoids treating omitted upstream
    strings as 'not out' and producing false 'behind live' flags.
    """
    has_batting = False
    dismissed = 0
    for inn in scorecard.innings:
        for bat in inn.batting:
            has_batting = True
            if not bat.dismissal or not bat.dismissal.strip():
                return None
            if not _NON_DISMISSAL_RE.search(bat.dismissal):
                dismissed += 1
    return dismissed if has_batting else None


def _match_wickets_count(match: ExternalMatch) -> int:
    return sum((s.wickets or 0) for s in match.scores)


def _is_scorecard_ahead_of_match(
    scorecard: ExternalMatchScorecard,
    match: ExternalMatch,
) -> bool:
    """True when a live scorecard's innings progress exceeds the latest live match summary.

    Compares populated innings count, legal bowling overs (never batter balls faced, which
    can include no-balls), and bowler wickets (always <= team wickets).
    """
    if match.match_status != "live" or not match.scores:
        return False
    pop_inns = [inn for inn in scorecard.innings if inn.batting or inn.bowling]
    if not pop_inns:
        return False
    if len(pop_inns) > len(match.scores):
        return True

    score_by_label = {s.inning.strip().lower(): s for s in match.scores if s.inning}
    for inn in pop_inns:
        matched = score_by_label.get(inn.inning.strip().lower())
        if matched is None and len(pop_inns) == 1 and len(match.scores) == 1:
            matched = match.scores[0]
        if matched is None:
            continue
        if matched.overs and matched.overs.strip():
            match_balls = overs_to_balls(matched.overs)
            inn_bowl_balls = sum(overs_to_balls(bw.overs) for bw in inn.bowling if bw.overs)
            if inn_bowl_balls > 0 and inn_bowl_balls > match_balls:
                return True
        if matched.wickets is not None and inn.bowling:
            inn_bowl_wkts = sum((bw.wickets or 0) for bw in inn.bowling)
            if inn_bowl_wkts > matched.wickets:
                return True
    return False


def _scorecard_progress_key(
    scorecard: ExternalMatchScorecard,
    fallback_match: ExternalMatch,
) -> tuple[int, int, int]:
    """Bound progress_key by actual player-level bowling overs when provider scorecard lags totals.

    Prevents a /match_scorecard response whose score[] summary is ahead of its own
    scorecard[] player lines (e.g. 28 ov team score vs 10.1 ov bowling lines) from
    falsely marking the scorecard caught up.
    """
    m_inn, m_balls, m_runs = _match_progress_key(fallback_match)
    sc_balls = _scorecard_bowling_balls(scorecard)
    if sc_balls is not None and sc_balls < m_balls:
        return (m_inn, sc_balls, m_runs)
    return (m_inn, m_balls, m_runs)


def _reconcile_restored_scorecard_progress(
    scorecard: ExternalMatchScorecard,
    stored_progress: tuple[int, int, int] | None,
) -> tuple[int, int, int] | None:
    """Bound a restored progress tuple by actual player-level bowling overs without inflating it.

    Ensures legacy rows written before _scorecard_progress_key() (e.g. progress_json with
    622 balls while bowling lines cover 515 balls) cannot bypass lag detection on restart,
    while never inflating an older scorecard's progress up to a newer live match total.
    """
    if stored_progress is None:
        return None
    s_inn, s_balls, s_runs = stored_progress
    sc_balls = _scorecard_bowling_balls(scorecard)
    if sc_balls is not None and sc_balls < s_balls:
        return (s_inn, sc_balls, s_runs)
    return stored_progress


def _select_active_innings_score(match: ExternalMatch):
    """Select the active innings regardless of /cricScore [home, away] ordering."""
    if not match.scores:
        return None
    if len(match.scores) == 1:
        return match.scores[0]

    # Prefer the longest valid team prefix matched on a word boundary in status_text
    # (prevents 'India' from matching 'India A ...' or 'Australia' matching 'Australia Women').
    status_lower = (match.status_text or "").strip().lower()
    if status_lower:
        best_match = None
        best_len = 0
        for sc in match.scores:
            team_prefix = re.sub(
                r"\s+inning(?:s)?\s*\d*.*$",
                "",
                sc.inning,
                flags=re.IGNORECASE,
            ).strip().lower()
            if not team_prefix:
                continue
            if re.match(rf"^{re.escape(team_prefix)}(?:\s|$|[,:])", status_lower):
                if len(team_prefix) > best_len:
                    best_len = len(team_prefix)
                    best_match = sc
        if best_match is not None:
            return best_match

    # Prefer an explicitly unstarted 0/0 entry during breaks/multi-day transitions so
    # an already-played 1st innings is not misread as active 2nd-innings progress.
    unstarted = [
        sc
        for sc in match.scores
        if (sc.runs is None or sc.runs == 0)
        and (sc.wickets is None or sc.wickets == 0)
        and overs_to_balls(sc.overs) == 0
    ]
    started = [sc for sc in match.scores if sc not in unstarted]

    # For limited-overs formats, prefer the sole incomplete innings when others finished.
    full_overs = {"T20": 120, "T10": 60, "ODI": 300, "LIST_A": 300}.get(match.match_format)
    if full_overs is not None:
        incomplete = [
            sc
            for sc in match.scores
            if (sc.wickets is None or sc.wickets < 10) and overs_to_balls(sc.overs) < full_overs
        ]
        if len(incomplete) == 1:
            return incomplete[0]
    elif len(unstarted) == 1 and started:
        # For TEST/OTHER where total overs are unbounded, prefer the unstarted 0/0 innings.
        return unstarted[0]

    return match.scores[-1]


def is_publicly_visible_provider_match(
    match: ExternalMatch,
    *,
    active_provider: str,
    now: datetime | None = None,
    include_stale_live: bool = False,
) -> bool:
    """Permanent provider-aware public listing visibility gate.

    Never hardcodes provider names or match IDs:
    - Inactive-provider 'live' and 'unknown' records are excluded from normal public listings so
      retired providers never pollute Live/Explore/All/Home/Search/Schedule with frozen matches.
    - Inactive-provider 'upcoming'/'postponed' fixtures remain visible only while non-stale and
      not overdue (>1h past scheduled_at), preserving scheduled fixtures when the newly active
      provider has not yet synced fixtures.
    - Active-provider 'live' records appear in normal public listings only when freshly verified
      (`is_eligible_live_match`); stale/delayed/unknown-freshness live rows stay preserved in
      storage and directly accessible via get_match(match_id) (or explicit include_stale_live=True).
    - Terminal historical records ('completed', 'abandoned') remain visible unless deduplicated.
    """
    if match.provider != active_provider:
        if match.match_status in {"live", "unknown"}:
            return False
        if match.match_status in {"upcoming", "postponed"}:
            if match.is_stale:
                return False
            sched = _ensure_utc_datetime(match.scheduled_at)
            ref_now = _ensure_utc_datetime(now) or datetime.now(timezone.utc)
            if sched is not None and sched < ref_now - timedelta(hours=1):
                return False
            return True
        return True
    if match.match_status == "live" and not include_stale_live:
        return is_eligible_live_match(match)
    return True


def _has_real_score_play(match: ExternalMatch) -> bool:
    """True when at least one innings entry records actual play (runs, wickets, or legal balls > 0)."""
    return any(
        (sc.runs or 0) > 0 or (sc.wickets or 0) > 0 or overs_to_balls(sc.overs) > 0
        for sc in match.scores
    )


def _has_active_second_innings_play(match: ExternalMatch) -> bool:
    """True only when >= 2 innings entries contain actual play (runs, wickets, or legal balls > 0)."""
    started = [
        sc
        for sc in match.scores
        if (sc.runs or 0) > 0 or (sc.wickets or 0) > 0 or overs_to_balls(sc.overs) > 0
    ]
    return len(started) >= 2


def _match_phase(match: ExternalMatch) -> str:
    has_second_progress = _has_active_second_innings_play(match)
    effective_scores_count = (
        1
        if len(match.scores) >= 2 and not has_second_progress
        else len(match.scores)
    )
    return classify_innings_phase(
        match_status=match.match_status,
        status_text=match.status_text,
        scores_count=effective_scores_count,
        has_second_innings_progress=has_second_progress,
    )


def _is_break_phase(phase: str) -> bool:
    return phase in {"first_innings_break", "innings_break"}


_DUP_SERIES_STOP_WORDS = frozenset(
    {
        "vs",
        "v",
        "the",
        "and",
        "of",
        "in",
        "for",
        "to",
        "tour",
        "series",
        "match",
        "matches",
        "cup",
        "trophy",
        "league",
        "cricket",
        "international",
        "mens",
        "men",
        "womens",
        "women",
    }
)


def _norm_team_identity(name: str | None) -> str:
    if not name:
        return ""
    cleaned = re.sub(r"[^\w\s]", " ", name.lower())
    return " ".join(cleaned.split())


def _distinctive_series_tokens(m: ExternalMatch) -> set[str]:
    raw = (m.tournament_name or "").lower()
    if not raw:
        return set()
    team_words = set(_norm_team_identity(m.home_team.name).split()) | set(
        _norm_team_identity(m.away_team.name).split()
    )
    tokens: set[str] = set()
    for tok in re.sub(r"[^\w\s]", " ", raw).split():
        if len(tok) < 3 or tok.isdigit() or tok in _DUP_SERIES_STOP_WORDS or tok in team_words:
            continue
        tokens.add(tok)
    return tokens


def _are_cross_provider_duplicates(a: ExternalMatch, b: ExternalMatch) -> bool:
    """Strictly detect whether two different-provider rows represent the same real-world match.

    Never merges on team names alone; preserves both records in storage and detail endpoints.
    """
    if a.provider == b.provider:
        return False
    if a.is_womens != b.is_womens:
        return False
    if (
        a.home_team.is_placeholder
        or a.away_team.is_placeholder
        or b.home_team.is_placeholder
        or b.away_team.is_placeholder
    ):
        return False
    teams_a = {_norm_team_identity(a.home_team.name), _norm_team_identity(a.away_team.name)}
    teams_b = {_norm_team_identity(b.home_team.name), _norm_team_identity(b.away_team.name)}
    if "" in teams_a or "" in teams_b or teams_a != teams_b:
        return False
    if a.category != "other" and b.category != "other" and a.category != b.category:
        return False
    if a.match_format != "OTHER" and b.match_format != "OTHER" and a.match_format != b.match_format:
        return False

    a_dt = _ensure_utc_datetime(a.scheduled_at)
    b_dt = _ensure_utc_datetime(b.scheduled_at)
    if a_dt is None or b_dt is None:
        return False
    delta_seconds = abs((a_dt - b_dt).total_seconds())
    if delta_seconds > 18 * 3600:
        return False

    # Require corroboration beyond teams + 18h window: series overlap, kickoff <=2h, or matching innings score.
    if delta_seconds <= 2 * 3600:
        return True
    if _distinctive_series_tokens(a) & _distinctive_series_tokens(b):
        return True
    scores_a = {(s.runs, s.wickets) for s in a.scores if s.runs is not None and s.runs >= 20}
    scores_b = {(s.runs, s.wickets) for s in b.scores if s.runs is not None and s.runs >= 20}
    return bool(scores_a & scores_b)


def _dedup_preference_key(match: ExternalMatch, preferred_provider: str) -> tuple[int, int, int, int, float]:
    is_terminal = 1 if match.match_status in {"completed", "abandoned"} else 0
    is_fresh = 0 if match.is_stale else 1
    is_preferred = 1 if match.provider == preferred_provider else 0
    has_scores = 1 if match.scores else 0
    fetched = _ensure_utc_datetime(match.last_provider_fetch_at)
    return (is_terminal, is_fresh, is_preferred, has_scores, fetched.timestamp() if fetched else 0.0)


def deduplicate_cross_provider_matches(
    matches: list[ExternalMatch],
    *,
    preferred_provider: str,
) -> list[ExternalMatch]:
    """Non-destructively collapse proven cross-provider duplicates for public listings."""
    if len(matches) < 2:
        return matches
    kept: list[ExternalMatch] = []
    for candidate in matches:
        dup_idx: int | None = None
        for idx, existing in enumerate(kept):
            if _are_cross_provider_duplicates(existing, candidate):
                dup_idx = idx
                break
        if dup_idx is None:
            kept.append(candidate)
        elif _dedup_preference_key(candidate, preferred_provider) > _dedup_preference_key(
            kept[dup_idx], preferred_provider
        ):
            kept[dup_idx] = candidate
    return kept


def enrich_series_match_metadata(matches: list[ExternalMatch]) -> list[ExternalMatch]:
    """Attach reliable series match numbering across distinct matches in the same series.

    Rules:
    - Never groups fixtures solely by team names; requires a real tournament_name.
    - Never merges separate fixtures; unique match.id (provider match ID) stays untouched.
    - Explicit provider labels/totals always win (e.g. '2nd Match of 4', '3rd T20I').
    - When explicit numbering is absent, chronological order is derived ONLY if the series
      has >= 2 fixtures and EVERY fixture in that series has a valid scheduled_at timestamp.
      Derived counts are clearly labeled as 'listed' rather than pretending to be official totals.
    """
    if not matches:
        return matches

    by_series: dict[str, list[ExternalMatch]] = {}
    for m in matches:
        if not m.tournament_name or not m.tournament_name.strip():
            continue
        series_key = normalize_series_name(m.tournament_name).lower()
        if not series_key or series_key == "unknown series":
            continue
        by_series.setdefault(series_key, []).append(m)

    derived_by_id: dict[str, tuple[int | None, int | None, str | None]] = {}
    for group in by_series.values():
        if len(group) < 2:
            continue
        if not all(m.scheduled_at is not None for m in group):
            continue
        ordered = sorted(
            group,
            key=lambda m: (
                m.scheduled_at.timestamp() if m.scheduled_at else float("inf"),
                m.provider_match_id,
                m.id,
            ),
        )
        listed_total = len(ordered)
        # Share an explicit series total across peers in the same series only when consistent.
        explicit_totals = {m.series_total_matches for m in ordered if m.series_total_matches}
        shared_total = next(iter(explicit_totals)) if len(explicit_totals) == 1 else None
        for idx, m in enumerate(ordered, start=1):
            label: str | None
            if m.match_number_label:
                if shared_total and m.series_match_number and "of " not in m.match_number_label.lower() and shared_total >= m.series_match_number:
                    unit_match = re.search(r"\b(t20i?|odi|test)\b", m.match_number_label, re.IGNORECASE)
                    unit = unit_match.group(1).upper() if unit_match else "Match"
                    if unit == "TEST":
                        unit = "Test"
                    label = f"{format_ordinal(m.series_match_number)} {unit} of {shared_total}"
                else:
                    label = m.match_number_label
            else:
                label = f"Match {idx} ({listed_total} listed)"
            derived_by_id[m.id] = (idx, listed_total, label)

    out: list[ExternalMatch] = []
    for m in matches:
        info = derived_by_id.get(m.id)
        if info is not None:
            pos, listed_count, display_label = info
            out.append(
                replace(
                    m,
                    series_position_in_cache=pos,
                    series_listed_count=listed_count,
                    series_display_label=display_label,
                )
            )
        else:
            out.append(
                replace(
                    m,
                    series_display_label=m.series_display_label or m.match_number_label,
                )
            )
    return out


def _merge_scheduled_precision(existing: ExternalMatch, incoming: ExternalMatch) -> tuple[datetime | None, bool]:
    if incoming.scheduled_at is not None and incoming.scheduled_has_time:
        return incoming.scheduled_at, True
    if existing.scheduled_at is not None and existing.scheduled_has_time:
        return existing.scheduled_at, True
    if incoming.scheduled_at is not None:
        return incoming.scheduled_at, incoming.scheduled_has_time
    return existing.scheduled_at, existing.scheduled_has_time


def is_regressive_live_snapshot(existing: ExternalMatch, incoming: ExternalMatch) -> bool:
    """Return True if an incoming live snapshot would regress valid existing live progress.

    Protects active 2nd-innings progress from being overwritten by a stale innings-break
    snapshot, while always allowing legitimate progression from innings break into
    2nd-innings play even if an upstream payload omits an innings overs label.
    """
    if existing.match_status != "live" or incoming.match_status != "live":
        return False
    if not existing.scores:
        return False
    if not incoming.scores:
        # Allow empty fresh live payloads to refresh fetch timestamps when existing only holds unstarted 0/0 (0) placeholders.
        return _has_real_score_play(existing)
    # Prefer strictly newer provider timestamp when both sides supply one.
    if existing.provider_updated_at and incoming.provider_updated_at:
        return incoming.provider_updated_at < existing.provider_updated_at

    ex_phase = _match_phase(existing)
    in_phase = _match_phase(incoming)
    ex_inn, ex_balls, ex_runs = _match_progress_key(existing)
    in_inn, in_balls, in_runs = _match_progress_key(incoming)
    ex_has_2nd_play = _has_active_second_innings_play(existing)

    # Never let an older innings-break payload overwrite active second-innings progress,
    # while allowing unstarted 0/0 (0) second-innings placeholders to correct back to innings break.
    if ex_phase == "second_innings" and _is_break_phase(in_phase) and ex_has_2nd_play:
        return True

    # Legitimate transition out of first-innings break into second-innings play must be accepted
    # as long as total runs do not go backwards (guards against omitted 'overs' text).
    if _is_break_phase(ex_phase) and in_phase == "second_innings" and in_runs >= ex_runs:
        return False

    # Strictly higher total runs in the same or later innings indicates progression even if
    # an upstream score string temporarily omitted '(50)' on a completed innings.
    if in_inn >= ex_inn and in_runs > ex_runs and (in_balls >= ex_balls or in_phase == "second_innings"):
        return False

    if in_inn < ex_inn and (ex_has_2nd_play or in_balls < ex_balls or in_runs < ex_runs):
        return True
    if in_balls < ex_balls:
        return True
    if in_balls == ex_balls and in_runs < ex_runs:
        return True
    if in_balls == ex_balls and in_runs == ex_runs:
        ex_wkts = sum((s.wickets or 0) for s in existing.scores)
        in_wkts = sum((s.wickets or 0) for s in incoming.scores)
        if in_wkts < ex_wkts:
            return True
    return False


def _should_keep_existing_on_db_merge(existing: ExternalMatch, incoming: ExternalMatch) -> bool:
    """Protect newer in-memory match snapshots from being overwritten by older DB rows."""
    ex_fetch = _ensure_utc_datetime(existing.last_provider_fetch_at)
    in_fetch = _ensure_utc_datetime(incoming.last_provider_fetch_at)
    ex_prov = _ensure_utc_datetime(existing.provider_updated_at)
    in_prov = _ensure_utc_datetime(incoming.provider_updated_at)

    if existing.match_status == "live" and incoming.match_status in {"upcoming", "postponed"}:
        if ex_prov is not None and in_prov is not None:
            return in_prov <= ex_prov
        if ex_fetch is None or in_fetch is None:
            return True
        return in_fetch <= ex_fetch

    if existing.match_status != incoming.match_status:
        return False

    if existing.match_status == "live":
        ex_inn, ex_balls, ex_runs = _match_progress_key(existing)
        in_inn, in_balls, in_runs = _match_progress_key(incoming)
        ex_wkts = sum((s.wickets or 0) for s in existing.scores)
        in_wkts = sum((s.wickets or 0) for s in incoming.scores)
        advanced = (
            in_inn > ex_inn
            or in_balls > ex_balls
            or in_runs > ex_runs
            or (in_balls == ex_balls and in_runs == ex_runs and in_wkts > ex_wkts)
        )
        if advanced:
            return False

    if ex_prov is not None and in_prov is not None:
        if ex_prov > in_prov:
            return True
        if in_prov > ex_prov:
            return False

    if ex_fetch is not None and (in_fetch is None or ex_fetch > in_fetch):
        return True
    return False


class CricketDataSyncService:
    """Manages provider polling, deduplicated real match storage, and safe caching.

    Strictly isolated from the demo simulator match (`id='demo'`).
    """

    def __init__(
        self,
        provider: CricketDataProvider | None = None,
        cache: CricketDataCacheService | None = None,
    ) -> None:
        self._provider: CricketDataProvider = provider or CricketDataOrgClient()
        self._cache: CricketDataCacheService = cache or CricketDataCacheService()
        self._coordinator = CricketDataCoordinator(redis_mgr=self._cache.redis_manager)
        # Lock order (always outer -> inner; never hold any threading lock across await):
        # _db_persist_lock -> _db_recovery_lock -> _cache_lock -> _dirty_lock
        self._db_persist_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._matches_by_id: dict[str, ExternalMatch] = {}
        self._quarantined_by_id: dict[str, tuple[ExternalMatch, str]] = {}
        self._dirty_lock = threading.Lock()
        # Immutable (generation, content_fingerprint, ExternalMatch) tuples prevent torn snapshots.
        self._dirty_match_entries: dict[str, tuple[int, str, ExternalMatch]] = {}
        self._persisted_match_fp: dict[str, str] = {}
        self._persisted_match_fetch_at: dict[str, datetime | None] = {}
        self._persisted_match_gen: dict[str, int] = {}
        self._min_commit_gen: int = 0
        self._next_dirty_gen: int = 0
        self._active_persist_tasks: set[asyncio.Task[Any]] = set()
        self._scorecards_by_id: dict[str, ExternalMatchScorecard] = {}
        self._scorecard_progress_by_id: dict[str, tuple[int, int, int]] = {}
        self._sync_lock = asyncio.Lock()
        self._manual_refresh_lock = asyncio.Lock()
        self._scorecard_locks: dict[str, asyncio.Lock] = {}
        self._memory_scorecard_fence_counter: int = 0
        self._scorecards_in_flight: set[str] = set()
        self._auto_scorecard_next_attempt_monotonic: dict[str, float] = {}
        self._auto_scorecard_global_next_monotonic: float = 0.0
        self._dropped_live_reconcile_next_attempt_monotonic: dict[str, float] = {}
        self._dropped_live_reconcile_global_next_monotonic: float = 0.0
        self._active_quota_key_scope: str | None = None
        self._local_db_quota_trusted: bool = True
        self._reserved_scorecard_hits: int = 0
        self._reserved_sync_hits: int = 0
        self._coordination_unavailable: bool = False
        self._start_lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

        self._last_live_sync_at: datetime | None = None
        self._last_fixture_sync_at: datetime | None = None
        self._last_completed_sync_at: datetime | None = None
        self._last_attempted_fetch_at: datetime | None = None
        self._next_live_refresh_at: datetime | None = None
        self._next_fixture_refresh_at: datetime | None = None
        # Shared leader timestamps mirrored from Redis (never proof that local RAM is fresh).
        self._shared_last_live_sync_at: datetime | None = None
        self._shared_last_fixture_sync_at: datetime | None = None
        self._shared_last_completed_sync_at: datetime | None = None
        self._shared_last_attempted_fetch_at: datetime | None = None
        self._shared_next_live_refresh_at: datetime | None = None
        self._shared_next_fixture_refresh_at: datetime | None = None
        # Standby read-only PostgreSQL hydration state.
        self._standby_last_hydrated_at: datetime | None = None
        self._standby_hydration_status: Literal["not_attempted", "ok", "skipped_memory_mode", "error"] = "not_attempted"
        self._standby_hydration_error: str | None = None
        self._standby_hydration_attempts: int = 0
        self._standby_next_hydration_monotonic: float = 0.0
        self._standby_last_seen_shared_sync_at: datetime | None = None
        self._current_refresh_interval_seconds: int | None = None
        self._scheduler_state: SchedulerState = "idle"
        self._consecutive_errors: int = 0
        self._last_manual_refresh_monotonic: float = 0.0
        self._recent_errors: list[dict[str, str]] = []
        self._status: ProviderHealthState = "not_configured"
        self._error_category: str | None = None
        self._last_db_persist_status: SyncStateWriteStatus | Literal["not_attempted"] = "not_attempted"
        self._db_persist_seq: int = 0
        self._quota_utc_day: str | None = None
        self._persistence_mode: Literal["database", "memory"] = "memory"
        self._db_persistence_enabled: bool = False
        self._db_persistence_configured: bool = False
        self._db_persistence_state: DbPersistenceState = "uninitialized"
        self._db_persistence_error: str | None = None
        self._db_recovery_lock = threading.Lock()
        self._db_restore_attempts: int = 0
        self._next_db_restore_monotonic: float = 0.0

    @property
    def db_persistence_state(self) -> DbPersistenceState:
        """Return honest internal PostgreSQL persistence state."""
        return self._db_persistence_state

    @property
    def provider(self) -> CricketDataProvider:
        return self._provider

    def _is_telemetry_quota_provider(self) -> bool:
        """True for providers reporting per-request hitsToday/hitsLimit telemetry (e.g. CricketData)."""
        return self._provider.provider_name != "sportscore"

    def _auto_scorecard_global_cache_key(self) -> str:
        return (
            _AUTO_SCORECARD_GLOBAL_CACHE_KEY
            if self._is_telemetry_quota_provider()
            else _SPORTSCORE_SCORECARD_GLOBAL_CACHE_KEY
        )

    def _auto_scorecard_retry_cache_key(self, provider_match_id: str) -> str:
        prefix = (
            _AUTO_SCORECARD_RETRY_CACHE_PREFIX
            if self._is_telemetry_quota_provider()
            else _SPORTSCORE_SCORECARD_RETRY_CACHE_PREFIX
        )
        return f"{prefix}{provider_match_id}"

    def _scorecard_cache_keys(self, provider_match_id: str) -> tuple[str, str]:
        if self._is_telemetry_quota_provider():
            return f"scorecard:{provider_match_id}", f"scorecard-empty:{provider_match_id}"
        return (
            f"{_SPORTSCORE_SCORECARD_CACHE_PREFIX}{provider_match_id}",
            f"{_SPORTSCORE_SCORECARD_EMPTY_PREFIX}{provider_match_id}",
        )

    def _scorecard_live_ttl_seconds(self) -> int:
        return 600 if self._is_telemetry_quota_provider() else _SPORTSCORE_SCORECARD_CACHE_TTL_SECONDS

    def _is_configured(self, settings: Settings | None = None) -> bool:
        if not self._is_telemetry_quota_provider():
            return True
        cfg = settings or get_settings()
        return cfg.cricket_data_api_key is not None

    def _is_scheduler_task_active(self) -> bool:
        return self._task is not None and not self._task.done()

    def _effective_scheduler_state(self, cfg: Settings) -> tuple[SchedulerState, str]:
        """Return (db_safe_state, diagnostic_state) without ever reporting 'running' with no task."""
        if not cfg.cricket_sync_enabled:
            return "stopped", "disabled"
        if not self._is_configured(cfg):
            return "idle", "disabled_unconfigured"
        if not self._is_scheduler_task_active():
            if self._consecutive_errors > 0:
                return "backing_off", "provider_error"
            if self._scheduler_state == "stopped":
                return "stopped", "stopped"
            return "idle", "idle"

        if self._sync_lock.locked():
            # Active outbound sync holds _reserved_sync_hits > 0; once released, the lock is held for DB persist.
            if self._reserved_sync_hits > 0:
                return "running", "syncing"
            return "running", "persisting"
        if self._coordination_unavailable or not self._cache.redis_manager.is_connected:
            return "idle", "paused_coordination_unavailable"
        if not self._coordinator.is_leader:
            return "idle", "standby"

        if self._is_telemetry_quota_provider():
            available = self._available_hits()
            if available is None:
                return "paused_quota", "paused_quota_unavailable"
            if self._cache.is_quota_exhausted():
                return "paused_quota", "paused_quota_exhausted"
            if available < cfg.cricket_min_reserve_hits + self._live_reserved_cost():
                return "paused_quota", "paused_quota_reserve"
        if self._cache.is_in_cooldown():
            return "backing_off", "provider_cooldown"
        if self._consecutive_errors > 0:
            return "backing_off", "provider_error"
        next_live_at = _ensure_utc_datetime(self._next_live_refresh_at)
        if next_live_at is not None and datetime.now(timezone.utc) < next_live_at:
            return "running", "waiting"
        return "running", "running"

    def get_status(self, settings: Settings | None = None) -> ProviderStatusSnapshot:
        cfg = settings or get_settings()
        configured = self._is_configured(cfg)
        effective_status: ProviderHealthState = self._status
        if not configured:
            effective_status = "not_configured"
        elif self._cache.is_in_cooldown():
            effective_status = "rate_limited"
        elif effective_status == "not_configured":
            effective_status = "idle"
        db_scheduler_state, _diag_scheduler_state = self._effective_scheduler_state(cfg)

        now_utc = datetime.now(timezone.utc)
        with self._cache_lock:
            cached_matches = list(self._matches_by_id.values())
            quarantined_count = len(self._quarantined_by_id)
        fresh_matches = [
            self._apply_freshness(m, settings=cfg, now=now_utc)
            for m in cached_matches
        ]
        active_provider = self._provider.provider_name
        public_matches = [m for m in fresh_matches if validate_match_for_public_display(m)[0]]
        visible_public = [
            m
            for m in public_matches
            if is_publicly_visible_provider_match(m, active_provider=active_provider, now=now_utc)
        ]
        unverified_count = quarantined_count + (len(fresh_matches) - len(public_matches))
        # Count stale live-feed health strictly for the active provider (never retired historical rows).
        stale_count = sum(1 for fm in fresh_matches if fm.provider == active_provider and fm.is_stale)
        live_count = sum(
            1
            for fm in visible_public
            if fm.provider == active_provider and is_eligible_live_match(fm)
        )

        return ProviderStatusSnapshot(
            provider=self._provider.provider_name,
            is_configured=configured,
            status=effective_status,
            attribution=self._provider.attribution,
            last_live_sync_at=self._last_live_sync_at,
            last_fixture_sync_at=self._last_fixture_sync_at,
            last_completed_sync_at=self._last_completed_sync_at,
            hits_today=self._cache.hits_today,
            hits_limit=self._cache.hits_limit,
            quota_utc_day=self._quota_utc_day,
            error_category=self._error_category,
            cached_match_count=len(visible_public),
            unverified_count=unverified_count,
            retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
            persistence_mode=self._persistence_mode,
            scorecard_hit_cost=cfg.cricket_scorecard_hit_cost,
            scorecard_min_remaining_hits=cfg.cricket_scorecard_min_remaining_hits,
            live_stale_seconds=cfg.cricket_live_delayed_seconds,
            last_attempted_fetch_at=self._last_attempted_fetch_at,
            next_live_refresh_at=self._next_live_refresh_at,
            current_refresh_interval_seconds=self._current_refresh_interval_seconds,
            scheduler_state=db_scheduler_state,
            live_match_count=live_count,
            stale_match_count=stale_count,
        )

    def _apply_freshness(
        self,
        match: ExternalMatch,
        *,
        settings: Settings | None = None,
        now: datetime | None = None,
    ) -> ExternalMatch:
        """Apply freshness policy dynamically without hiding provider-confirmed live matches.

        Scales backend fetch freshness thresholds to the active scheduler interval (e.g.
        60s normal live cadence or error-backoff interval) while keeping `provider_updated_at`
        distinct from backend fetch time.
        """
        cfg = settings or get_settings()
        fetched_at = match.last_provider_fetch_at
        scheduled_interval = self._current_refresh_interval_seconds or 0
        effective_fresh = max(cfg.cricket_live_fresh_seconds, scheduled_interval + 60)
        effective_delayed = max(cfg.cricket_live_delayed_seconds, effective_fresh * 2)
        age_seconds, freshness_status, stale = compute_freshness(
            match_status=match.match_status,
            last_provider_fetch_at=fetched_at,
            fresh_seconds=effective_fresh,
            delayed_seconds=effective_delayed,
            fixture_stale_seconds=cfg.cricket_fixture_stale_seconds,
            now=now,
        )
        return replace(
            match,
            is_stale=stale,
            data_age_seconds=age_seconds,
            freshness_status=freshness_status,
            last_successful_sync_at=self._last_completed_sync_at or match.last_successful_sync_at,
        )

    def _upsert_matches(self, incoming: list[ExternalMatch], *, track_dirty: bool = True) -> None:
        """Idempotently upsert verified records and quarantine unverified/contradictory ones."""
        with self._cache_lock:
            self._upsert_matches_unlocked(incoming, track_dirty=track_dirty)

    def _upsert_matches_unlocked(
        self,
        incoming: list[ExternalMatch],
        *,
        track_dirty: bool = True,
        prefer_newer_timestamps: bool = False,
    ) -> None:
        """Caller must hold self._cache_lock."""
        for item in incoming:
            if item.id == "demo":
                continue

            # Validate structural identity & status integrity without age-quarantining hydrated rows.
            incoming_valid, quarantine_reason = validate_match_for_public_display(item)
            existing = self._matches_by_id.get(item.id)

            if not incoming_valid:
                # Never allow an unverified/contradictory payload to enter public cache
                # or overwrite an already-verified match record.
                if existing is not None:
                    provider_registry.record_conflict(
                        ConflictRecord(
                            match_id=existing.id,
                            existing_endpoint=existing.source_endpoint,
                            incoming_endpoint=item.source_endpoint,
                            existing_status=existing.match_status,
                            incoming_status=item.match_status,
                            resolution=f"quarantined_incoming:{quarantine_reason or 'unverified'}",
                        )
                    )
                    # Enrich harmless missing metadata (venue/country/toss) only if existing verified stays intact.
                    if existing.match_status in {"completed", "abandoned", "live", "upcoming"}:
                        self._matches_by_id[item.id] = replace(
                            existing,
                            venue=existing.venue or item.venue,
                            country=existing.country or item.country,
                            toss_info=existing.toss_info or item.toss_info,
                        )
                else:
                    self._quarantined_by_id[item.id] = (item, quarantine_reason or "unverified")
                continue

            # Valid incoming record graduates cleanly out of quarantine.
            self._quarantined_by_id.pop(item.id, None)

            if existing is None:
                self._matches_by_id[item.id] = item
                continue

            conflict = detect_match_conflict(existing, item)
            if conflict is not None:
                provider_registry.record_conflict(conflict)

            # Reject regressive/older live snapshots (never overwrite 55/3 (8.2) with 0/0 (0.5) or empty).
            if is_regressive_live_snapshot(existing, item):
                provider_registry.record_conflict(
                    ConflictRecord(
                        match_id=existing.id,
                        existing_endpoint=existing.source_endpoint,
                        incoming_endpoint=item.source_endpoint,
                        existing_status=existing.match_status,
                        incoming_status=item.match_status,
                        resolution="rejected_regressive_snapshot",
                    )
                )
                continue

            if prefer_newer_timestamps and _should_keep_existing_on_db_merge(existing, item):
                continue

            # Preserve verified cricScore/completed/abandoned state over contradictory fixtures.
            existing_terminal = existing.match_status in {"completed", "abandoned", "postponed"}
            incoming_terminal = item.match_status in {"completed", "abandoned", "postponed"}
            if existing_terminal and not incoming_terminal:
                sched_at, sched_has_time = _merge_scheduled_precision(existing, item)
                self._matches_by_id[item.id] = replace(
                    existing,
                    venue=existing.venue or item.venue,
                    country=existing.country or item.country,
                    toss_info=existing.toss_info or item.toss_info,
                    winner=existing.winner or item.winner,
                    scheduled_at=sched_at,
                    scheduled_has_time=sched_has_time,
                    match_number_label=existing.match_number_label or item.match_number_label,
                    series_match_number=existing.series_match_number or item.series_match_number,
                    series_total_matches=existing.series_total_matches or item.series_total_matches,
                    series_display_label=existing.series_display_label or item.series_display_label,
                    last_successful_sync_at=item.last_successful_sync_at or existing.last_successful_sync_at,
                )
                continue

            # Merge helpful venue/country/toss/series/time fields when incoming is fresher/authoritative.
            sched_at, sched_has_time = _merge_scheduled_precision(existing, item)
            self._matches_by_id[item.id] = replace(
                item,
                venue=item.venue or existing.venue,
                country=item.country or existing.country,
                toss_info=item.toss_info or existing.toss_info,
                provider_updated_at=(
                    item.provider_updated_at or existing.provider_updated_at
                    if prefer_newer_timestamps
                    else item.provider_updated_at
                ),
                scheduled_at=sched_at,
                scheduled_has_time=sched_has_time,
                match_number_label=item.match_number_label or existing.match_number_label,
                series_match_number=item.series_match_number or existing.series_match_number,
                series_total_matches=item.series_total_matches or existing.series_total_matches,
                series_display_label=item.series_display_label or existing.series_display_label,
            )

        # Corroborate remaining blank-format senior international matches against verified ODI series peers.
        if self._matches_by_id:
            self._matches_by_id = reconcile_series_odi_formats(self._matches_by_id)
        if track_dirty:
            self._sync_dirty_state_after_merge_unlocked()

    def _canonical_persistable_records_unlocked(self) -> dict[str, ExternalMatch]:
        """Caller must hold self._cache_lock; verified records take precedence over quarantined."""
        records: dict[str, ExternalMatch] = {}
        for mid, (q_match, _reason) in self._quarantined_by_id.items():
            if mid != "demo" and mid == f"{q_match.provider}:{q_match.provider_match_id}":
                records[mid] = q_match
        for mid, v_match in self._matches_by_id.items():
            if mid != "demo" and mid == f"{v_match.provider}:{v_match.provider_match_id}":
                records[mid] = v_match
        return records

    def _canonical_persistable_records(self) -> dict[str, ExternalMatch]:
        """Return canonical surviving records with verified records taking precedence over quarantined."""
        with self._cache_lock:
            return self._canonical_persistable_records_unlocked()

    @staticmethod
    def _build_db_content_fingerprints(
        db_records: list[ExternalMatch],
    ) -> dict[str, tuple[str, datetime | None]]:
        db_fps: dict[str, tuple[str, datetime | None]] = {}
        for m in db_records:
            if m.id != "demo" and m.id == f"{m.provider}:{m.provider_match_id}":
                db_fps[m.id] = (
                    match_content_fingerprint(m),
                    _ensure_utc_datetime(m.last_provider_fetch_at),
                )
        return db_fps

    @staticmethod
    def _needs_operational_refresh_persist(
        match: ExternalMatch,
        persisted_fetch_at: datetime | None,
    ) -> bool:
        """Return True when persisted last_provider_fetch_at is due for a bounded freshness flush."""
        if match.match_status in {"completed", "abandoned"}:
            return False
        cur_fetch = _ensure_utc_datetime(match.last_provider_fetch_at)
        if cur_fetch is None:
            return False
        prev_fetch = _ensure_utc_datetime(persisted_fetch_at)
        if prev_fetch is None:
            return True
        interval = (
            _LIVE_FRESHNESS_PERSIST_INTERVAL_SECONDS
            if match.match_status == "live"
            else _NON_LIVE_FRESHNESS_PERSIST_INTERVAL_SECONDS
        )
        return (cur_fetch - prev_fetch).total_seconds() >= interval

    def _sync_dirty_state_after_merge(self) -> None:
        """Compare post-merge canonical records against confirmed DB content fingerprints."""
        with self._cache_lock:
            self._sync_dirty_state_after_merge_unlocked()

    def _sync_dirty_state_after_merge_unlocked(self) -> None:
        """Caller must hold self._cache_lock (acquires _dirty_lock as inner lock)."""
        records = self._canonical_persistable_records_unlocked()
        fingerprints = {mid: match_content_fingerprint(m) for mid, m in records.items()}
        with self._dirty_lock:
            for mid, fp in fingerprints.items():
                persisted_fp = self._persisted_match_fp.get(mid)
                if persisted_fp is None or fp != persisted_fp:
                    existing_entry = self._dirty_match_entries.get(mid)
                    if existing_entry is None or fp != existing_entry[1]:
                        self._next_dirty_gen += 1
                        self._dirty_match_entries[mid] = (self._next_dirty_gen, fp, records[mid])
                elif self._needs_operational_refresh_persist(
                    records[mid],
                    self._persisted_match_fetch_at.get(mid),
                ):
                    existing_entry = self._dirty_match_entries.get(mid)
                    if existing_entry is None or existing_entry[1] != fp:
                        self._next_dirty_gen += 1
                        self._dirty_match_entries[mid] = (self._next_dirty_gen, fp, records[mid])
                else:
                    # Drop obsolete dirty entry (e.g. A -> B -> A revert) once memory matches persisted A.
                    self._dirty_match_entries.pop(mid, None)

    def _seed_persisted_fingerprints(
        self,
        db_records: list[ExternalMatch],
        *,
        reset_existing: bool,
    ) -> None:
        """Reconcile dirty state against content fingerprints and fetch times just read from PostgreSQL."""
        db_fps = self._build_db_content_fingerprints(db_records)
        with self._cache_lock:
            self._seed_persisted_fingerprints_unlocked(
                db_fps=db_fps,
                reset_existing=reset_existing,
            )

    def _seed_persisted_fingerprints_unlocked(
        self,
        *,
        db_fps: dict[str, tuple[str, datetime | None]],
        reset_existing: bool,
    ) -> None:
        """Caller must hold self._cache_lock (acquires _dirty_lock as inner lock)."""
        current_records = self._canonical_persistable_records_unlocked()
        current_fps = {mid: match_content_fingerprint(m) for mid, m in current_records.items()}
        with self._dirty_lock:
            self._next_dirty_gen += 1
            seed_gen = self._next_dirty_gen
            if reset_existing:
                self._dirty_match_entries.clear()
                self._persisted_match_fp.clear()
                self._persisted_match_fetch_at.clear()
                self._persisted_match_gen.clear()
                self._min_commit_gen = seed_gen
            for mid, (db_fp, db_fetch_at) in db_fps.items():
                self._persisted_match_fp[mid] = db_fp
                self._persisted_match_fetch_at[mid] = db_fetch_at
                self._persisted_match_gen[mid] = seed_gen
            for mid, cur_fp in current_fps.items():
                persisted_fp = self._persisted_match_fp.get(mid)
                persisted_gen = self._persisted_match_gen.get(mid, 0)
                needs_persist = (
                    persisted_fp is None
                    or cur_fp != persisted_fp
                    or self._needs_operational_refresh_persist(
                        current_records[mid],
                        self._persisted_match_fetch_at.get(mid),
                    )
                )
                if needs_persist:
                    existing_entry = self._dirty_match_entries.get(mid)
                    if (
                        reset_existing
                        or existing_entry is None
                        or existing_entry[1] != cur_fp
                        or existing_entry[0] <= persisted_gen
                    ):
                        self._next_dirty_gen += 1
                        self._dirty_match_entries[mid] = (
                            self._next_dirty_gen,
                            cur_fp,
                            current_records[mid],
                        )
                else:
                    self._dirty_match_entries.pop(mid, None)

    def _take_dirty_match_snapshot(self) -> list[tuple[str, int, str, ExternalMatch]]:
        """Capture atomic generation-tagged dirty records without clearing dirty state."""
        with self._dirty_lock:
            return [
                (mid, entry[0], entry[1], entry[2])
                for mid, entry in sorted(self._dirty_match_entries.items())
            ]

    def _mark_dirty_snapshot_committed(
        self,
        snapshot: list[tuple[str, int, str, ExternalMatch]],
    ) -> None:
        """Advance persisted fingerprint state only if the snapshot generation supersedes prior state."""
        if not snapshot:
            return
        with self._dirty_lock:
            for mid, snap_gen, snap_fp, match_obj in snapshot:
                if snap_gen <= self._min_commit_gen:
                    continue
                if snap_gen <= self._persisted_match_gen.get(mid, 0):
                    continue
                self._persisted_match_fp[mid] = snap_fp
                # Mirror PostgreSQL COALESCE(GREATEST(existing, EXCLUDED), EXCLUDED, existing).
                snap_fetch = _ensure_utc_datetime(match_obj.last_provider_fetch_at)
                prev_fetch = _ensure_utc_datetime(self._persisted_match_fetch_at.get(mid))
                if snap_fetch is not None and (prev_fetch is None or snap_fetch > prev_fetch):
                    self._persisted_match_fetch_at[mid] = snap_fetch
                elif prev_fetch is None and mid not in self._persisted_match_fetch_at:
                    self._persisted_match_fetch_at[mid] = None
                self._persisted_match_gen[mid] = snap_gen
                cur = self._dirty_match_entries.get(mid)
                if cur is not None and cur[0] == snap_gen:
                    self._dirty_match_entries.pop(mid, None)

    def export_all_records(self) -> list[ExternalMatch]:
        """Return both verified and quarantined records for persistence round-trips."""
        with self._cache_lock:
            return list(self._matches_by_id.values()) + [m for m, _ in self._quarantined_by_id.values()]

    def hydrate_from_records(
        self,
        records: list[ExternalMatch],
        *,
        sync_state: ProviderStatusSnapshot | None = None,
        scorecards: dict[str, ExternalMatchScorecard] | None = None,
        scorecard_progress: dict[str, tuple[int, int, int]] | None = None,
    ) -> tuple[int, int]:
        """Restore persisted records cleanly, keeping unverified/quarantined rows isolated."""
        db_fps = self._build_db_content_fingerprints(records)
        with self._cache_lock:
            self._matches_by_id.clear()
            self._quarantined_by_id.clear()
            self._upsert_matches_unlocked(records, track_dirty=False)
            self._seed_persisted_fingerprints_unlocked(db_fps=db_fps, reset_existing=True)
            verified_count = len(self._matches_by_id)
            quarantined_count = len(self._quarantined_by_id)
        if scorecards is not None:
            self._scorecards_by_id.clear()
            self._scorecards_by_id.update(scorecards)
        if scorecard_progress is not None:
            self._scorecard_progress_by_id.clear()
            for match_id, stored_prog in scorecard_progress.items():
                sc = self._scorecards_by_id.get(match_id)
                reconciled = (
                    _reconcile_restored_scorecard_progress(sc, stored_prog)
                    if sc is not None
                    else stored_prog
                )
                if reconciled is not None:
                    self._scorecard_progress_by_id[match_id] = reconciled
        if sync_state is not None:
            self._last_live_sync_at = _ensure_utc_datetime(sync_state.last_live_sync_at)
            self._last_fixture_sync_at = _ensure_utc_datetime(sync_state.last_fixture_sync_at)
            self._last_completed_sync_at = _ensure_utc_datetime(sync_state.last_completed_sync_at)
            self._last_attempted_fetch_at = _ensure_utc_datetime(sync_state.last_attempted_fetch_at)
            self._next_live_refresh_at = _ensure_utc_datetime(sync_state.next_live_refresh_at)
            # Never restore a persisted 'running' state before a live background task actually starts.
            self._scheduler_state = (
                "idle" if sync_state.scheduler_state == "running" else sync_state.scheduler_state
            )
            self._status = sync_state.status
            self._error_category = sync_state.error_category
            explicit_day = normalize_utc_day(sync_state.quota_utc_day)
            if explicit_day is not None:
                self._quota_utc_day = explicit_day
            elif sync_state.hits_today is not None:
                ref_dt = (
                    self._last_completed_sync_at
                    or self._last_live_sync_at
                    or self._last_fixture_sync_at
                )
                self._quota_utc_day = ref_dt.strftime("%Y-%m-%d") if ref_dt is not None else None
            else:
                self._quota_utc_day = None
            self._cache.record_quota(sync_state.hits_today, sync_state.hits_limit)
        return verified_count, quarantined_count

    def _reset_db_recovery_backoff(self) -> None:
        self._db_restore_attempts = 0
        self._next_db_restore_monotonic = 0.0
        self._db_persistence_error = None

    def _record_db_recovery_failure(self, reason: str) -> float:
        self._db_restore_attempts += 1
        exponent = min(max(self._db_restore_attempts - 1, 0), _DB_RECOVERY_MAX_BACKOFF_EXPONENT)
        delay = min(
            _DB_RECOVERY_BASE_DELAY_SECONDS * (2 ** exponent),
            _DB_RECOVERY_MAX_DELAY_SECONDS,
        )
        self._db_persistence_configured = True
        self._db_persistence_enabled = False
        self._db_persistence_state = "degraded"
        self._persistence_mode = "memory"
        self._db_persistence_error = reason
        self._next_db_restore_monotonic = time.monotonic() + delay
        return delay

    def mark_database_unavailable(
        self,
        settings: Settings | None = None,
        *,
        reason: str = "startup_unavailable",
    ) -> None:
        """Record a transient startup DB outage without misclassifying as intentional memory mode."""
        cfg = settings or get_settings()
        if not cfg.is_database_configured and not self._db_persistence_configured:
            self._db_persistence_state = "memory_mode"
            self._db_persistence_enabled = False
            self._persistence_mode = "memory"
            self._reset_db_recovery_backoff()
            return
        delay = self._record_db_recovery_failure(reason)
        logger.warning(
            "PostgreSQL persistence unavailable at startup (%s); marked degraded (next retry in %.0fs).",
            reason,
            delay,
        )

    def _merge_recovered_database_state(self, db: Any) -> tuple[int, int, int]:
        """Read-only merge from PostgreSQL on recovery; never writes stale memory back to DB."""
        records = load_external_matches(db)
        scorecards, progress = load_external_scorecards_with_progress(db)
        state = load_sync_state(db, self._provider.provider_name)

        # Perform all DB reads and raw DB hashing outside _cache_lock/_dirty_lock.
        db_fps = self._build_db_content_fingerprints(records)
        with self._cache_lock:
            self._upsert_matches_unlocked(
                records,
                track_dirty=False,
                prefer_newer_timestamps=True,
            )
            self._seed_persisted_fingerprints_unlocked(db_fps=db_fps, reset_existing=False)
            verified_count = len(self._matches_by_id)
            quarantined_count = len(self._quarantined_by_id)
        for match_id, db_sc in scorecards.items():
            db_prog = _reconcile_restored_scorecard_progress(db_sc, progress.get(match_id))
            local_sc = self._scorecards_by_id.get(match_id)
            local_prog = self._scorecard_progress_by_id.get(match_id)
            if local_sc is None:
                self._scorecards_by_id[match_id] = db_sc
                if db_prog is not None:
                    self._scorecard_progress_by_id[match_id] = db_prog
                continue
            db_dt = _ensure_utc_datetime(db_sc.fetched_at)
            local_dt = _ensure_utc_datetime(local_sc.fetched_at)
            should_replace = False
            if db_prog is not None and local_prog is not None:
                if db_prog > local_prog:
                    should_replace = db_dt is None or local_dt is None or db_dt >= local_dt
                elif db_prog == local_prog:
                    should_replace = db_dt is not None and (local_dt is None or db_dt > local_dt)
            elif db_prog is not None and local_prog is None:
                should_replace = db_dt is None or local_dt is None or db_dt >= local_dt
            else:
                should_replace = db_dt is not None and (local_dt is None or db_dt > local_dt)
            if should_replace:
                self._scorecards_by_id[match_id] = db_sc
                if db_prog is not None:
                    self._scorecard_progress_by_id[match_id] = db_prog

        if state is not None:
            def _keep_latest(cur: datetime | None, inc: datetime | None) -> datetime | None:
                c = _ensure_utc_datetime(cur)
                i = _ensure_utc_datetime(inc)
                if i is None:
                    return c
                if c is None or i > c:
                    return i
                return c

            self._last_live_sync_at = _keep_latest(self._last_live_sync_at, state.last_live_sync_at)
            self._last_fixture_sync_at = _keep_latest(self._last_fixture_sync_at, state.last_fixture_sync_at)
            self._last_completed_sync_at = _keep_latest(self._last_completed_sync_at, state.last_completed_sync_at)
            self._last_attempted_fetch_at = _keep_latest(self._last_attempted_fetch_at, state.last_attempted_fetch_at)
            self._next_live_refresh_at = _keep_latest(self._next_live_refresh_at, state.next_live_refresh_at)
            if self._quota_utc_day is None and state.hits_today is not None:
                explicit_day = normalize_utc_day(state.quota_utc_day)
                if explicit_day is not None:
                    self._quota_utc_day = explicit_day
                else:
                    ref_dt = (
                        _ensure_utc_datetime(state.last_completed_sync_at)
                        or _ensure_utc_datetime(state.last_live_sync_at)
                        or _ensure_utc_datetime(state.last_fixture_sync_at)
                    )
                    self._quota_utc_day = ref_dt.strftime("%Y-%m-%d") if ref_dt is not None else None
                self._cache.record_quota(state.hits_today, state.hits_limit)
        return verified_count, quarantined_count, len(scorecards)

    def restore_from_database(
        self,
        settings: Settings | None = None,
        *,
        recovering: bool = False,
    ) -> tuple[int, int, int]:
        """Load persisted external matches and scorecards when migration 0007 is present.

        Explicitly distinguishes intentional memory-only mode (unconfigured DB or missing
        migration 0007 tables) from transient PostgreSQL outages ('degraded').
        """
        cfg = settings or get_settings()
        if settings is not None and not settings.is_database_configured:
            self._db_persistence_configured = False
            self._db_persistence_enabled = False
            self._db_persistence_state = "memory_mode"
            self._persistence_mode = "memory"
            self._reset_db_recovery_backoff()
            logger.info("DATABASE_URL is not configured; external match persistence is in memory mode.")
            return 0, 0, 0

        try:
            with database_manager.create_session() as db:
                if not external_tables_exist(db):
                    self._db_persistence_configured = False
                    self._db_persistence_enabled = False
                    self._db_persistence_state = "memory_mode"
                    self._persistence_mode = "memory"
                    self._reset_db_recovery_backoff()
                    logger.info(
                        "External match persistence tables (migration 0007) not present; "
                        "continuing in intentional memory mode."
                    )
                    return 0, 0, 0
                with self._cache_lock:
                    has_local_matches = bool(self._matches_by_id)
                if recovering or has_local_matches or self._scorecards_by_id:
                    verified, quarantined, sc_count = self._merge_recovered_database_state(db)
                else:
                    verified, quarantined, sc_count = hydrate_sync_service_from_db(db, self)
                self._db_persistence_configured = True
                self._db_persistence_enabled = True
                self._db_persistence_state = "database"
                self._persistence_mode = "database"
                self._reset_db_recovery_backoff()
                logger.info(
                    "Restored %d verified external matches (%d quarantined) and %d scorecards from PostgreSQL.",
                    verified,
                    quarantined,
                    sc_count,
                )
                return verified, quarantined, sc_count
        except (DatabaseUnavailableError, SQLAlchemyError, OSError) as exc:
            if cfg.is_database_configured or self._db_persistence_configured:
                delay = self._record_db_recovery_failure(type(exc).__name__)
                logger.warning(
                    "External match DB restore unavailable (%s); persistence marked degraded (next retry in %.0fs).",
                    type(exc).__name__,
                    delay,
                )
            else:
                self._db_persistence_configured = False
                self._db_persistence_enabled = False
                self._db_persistence_state = "memory_mode"
                self._persistence_mode = "memory"
                self._reset_db_recovery_backoff()
                logger.info(
                    "Database unconfigured for external match restore (%s); continuing in memory mode.",
                    type(exc).__name__,
                )
            return 0, 0, 0

    def _maybe_recover_database_persistence_sync(self, cfg: Settings | None = None) -> bool:
        """Attempt one bounded, lock-protected recovery from degraded DB persistence."""
        if self._db_persistence_state != "degraded":
            return self._db_persistence_enabled
        if time.monotonic() < self._next_db_restore_monotonic:
            return False
        if not self._db_recovery_lock.acquire(blocking=False):
            return False
        try:
            if self._db_persistence_state != "degraded":
                return self._db_persistence_enabled
            if time.monotonic() < self._next_db_restore_monotonic:
                return False
            database_manager.recover(cfg)
            self.restore_from_database(cfg, recovering=True)
            return self._db_persistence_enabled
        finally:
            self._db_recovery_lock.release()

    def _local_latest_match_fetch_at(self) -> datetime | None:
        """Return the newest local active-provider live match fetch timestamp (or local sync time)."""
        active_provider = self._provider.provider_name
        with self._cache_lock:
            live_fetches = [
                dt
                for m in self._matches_by_id.values()
                if m.provider == active_provider
                and m.match_status == "live"
                and (dt := _ensure_utc_datetime(m.last_provider_fetch_at)) is not None
            ]
        if live_fetches:
            return max(live_fetches)
        return _ensure_utc_datetime(self._last_live_sync_at)

    def _compute_local_cache_freshness(
        self,
        cached_matches: list[ExternalMatch],
        *,
        active_provider: str,
        now_utc: datetime,
    ) -> tuple[datetime | None, int | None]:
        """Compute true local cache timestamp & age from in-memory active-provider live matches.

        Uses the oldest active-provider live match fetch timestamp when live matches exist so a
        frozen subset of matches is never hidden by a leader's shared timestamp. Falls back to
        this instance's local/DB-hydrated last_live_sync_at when no live matches are cached.
        """
        active_live = [
            m
            for m in cached_matches
            if m.provider == active_provider and m.match_status == "live"
        ]
        ref_dt: datetime | None
        if active_live:
            live_fetches = [_ensure_utc_datetime(m.last_provider_fetch_at) for m in active_live]
            if any(dt is None for dt in live_fetches):
                return None, None
            ref_dt = min(dt for dt in live_fetches if dt is not None)
        else:
            ref_dt = _ensure_utc_datetime(self._last_live_sync_at)
        if ref_dt is None:
            return None, None
        if ref_dt > now_utc + timedelta(seconds=60):
            return ref_dt, None
        return ref_dt, max(0, int((now_utc - ref_dt).total_seconds()))

    def _expected_schedule_scope(self, cfg: Settings | None = None) -> str | None:
        """Return the active provider's Redis schedule scope without mutating instance state."""
        if not self._is_telemetry_quota_provider():
            return "sportscore"
        if self._active_quota_key_scope is not None:
            return self._active_quota_key_scope
        settings = cfg or get_settings()
        return compute_api_key_scope(settings.cricket_data_api_key)

    def _is_schedule_scope_compatible(
        self,
        sched: SharedScheduleSnapshot | None,
        *,
        cfg: Settings | None = None,
    ) -> bool:
        """True only when a shared schedule snapshot belongs to the active provider scope."""
        if sched is None:
            return False
        expected_scope = self._expected_schedule_scope(cfg)
        if expected_scope is None:
            return False
        return sched.quota_key_scope == expected_scope

    def _should_refresh_standby_db(
        self,
        *,
        shared_sched: SharedScheduleSnapshot | None = None,
        cfg: Settings | None = None,
        now_monotonic: float | None = None,
    ) -> bool:
        """Return True when a standby instance should pull read-only state from PostgreSQL."""
        mono_now = time.monotonic() if now_monotonic is None else now_monotonic
        if mono_now >= self._standby_next_hydration_monotonic:
            return True
        if self._standby_hydration_status == "error":
            return False
        shared_sync_at = _ensure_utc_datetime(self._shared_last_live_sync_at)
        if (
            self._is_schedule_scope_compatible(shared_sched, cfg=cfg)
            and shared_sched is not None
            and shared_sched.last_live_sync_at
        ):
            try:
                parsed = _ensure_utc_datetime(
                    datetime.fromisoformat(shared_sched.last_live_sync_at.replace("Z", "+00:00"))
                )
            except ValueError:
                parsed = None
            if parsed is not None and (shared_sync_at is None or parsed > shared_sync_at):
                shared_sync_at = parsed
        if shared_sync_at is None:
            return False
        if (
            self._standby_last_seen_shared_sync_at is not None
            and shared_sync_at <= self._standby_last_seen_shared_sync_at
        ):
            return False
        local_latest = self._local_latest_match_fetch_at()
        return local_latest is None or shared_sync_at > local_latest

    def _record_standby_hydration_error(self, reason: str) -> None:
        self._standby_hydration_attempts += 1
        exponent = min(max(self._standby_hydration_attempts - 1, 0), 2)
        delay = min(
            _STANDBY_DB_REFRESH_ERROR_BACKOFF_BASE_SECONDS * (2 ** exponent),
            _STANDBY_DB_REFRESH_ERROR_BACKOFF_MAX_SECONDS,
        )
        previous_status = self._standby_hydration_status
        previous_error = self._standby_hydration_error
        self._standby_hydration_status = "error"
        self._standby_hydration_error = reason
        self._standby_next_hydration_monotonic = time.monotonic() + delay
        if previous_status != "error" or previous_error != reason:
            self._recent_errors.append(
                {
                    "at": datetime.now(timezone.utc).isoformat(),
                    "category": "standby_db_hydration",
                    "message": f"Standby PostgreSQL cache refresh failed ({reason}); retrying in {int(delay)}s.",
                }
            )
            if len(self._recent_errors) > 20:
                self._recent_errors = self._recent_errors[-20:]

    def _refresh_standby_from_database_sync(
        self,
        cfg: Settings | None = None,
    ) -> Literal["ok", "skipped_memory_mode", "busy", "error"]:
        """Read-only PostgreSQL refresh for standby instances; never calls external providers."""
        settings = cfg or get_settings()
        if not settings.is_database_configured:
            self._standby_hydration_status = "skipped_memory_mode"
            self._standby_hydration_error = None
            self._standby_hydration_attempts = 0
            self._standby_next_hydration_monotonic = (
                time.monotonic() + _STANDBY_DB_REFRESH_INTERVAL_SECONDS
            )
            return "skipped_memory_mode"
        if not self._db_recovery_lock.acquire(blocking=False):
            return "busy"
        observed_shared_sync = _ensure_utc_datetime(self._shared_last_live_sync_at)
        try:
            if self._db_persistence_state == "degraded" or not database_manager.is_connected:
                if not database_manager.recover(settings):
                    reason = "DatabaseUnavailableError"
                    self._record_db_recovery_failure(reason)
                    self._record_standby_hydration_error(reason)
                    logger.warning(
                        "Standby PostgreSQL recovery unavailable (%s); keeping cached matches intact.",
                        reason,
                    )
                    return "error"
            with database_manager.create_session() as db:
                if not external_tables_exist(db):
                    self._db_persistence_configured = False
                    self._db_persistence_enabled = False
                    self._db_persistence_state = "memory_mode"
                    self._persistence_mode = "memory"
                    self._reset_db_recovery_backoff()
                    self._standby_hydration_status = "skipped_memory_mode"
                    self._standby_hydration_error = None
                    self._standby_hydration_attempts = 0
                    self._standby_next_hydration_monotonic = (
                        time.monotonic() + _STANDBY_DB_REFRESH_INTERVAL_SECONDS
                    )
                    return "skipped_memory_mode"
                verified, quarantined, sc_count = self._merge_recovered_database_state(db)
            self._db_persistence_configured = True
            self._db_persistence_enabled = True
            self._db_persistence_state = "database"
            self._persistence_mode = "database"
            self._reset_db_recovery_backoff()
            self._standby_last_hydrated_at = datetime.now(timezone.utc)
            self._standby_hydration_status = "ok"
            self._standby_hydration_error = None
            self._standby_hydration_attempts = 0
            self._standby_next_hydration_monotonic = (
                time.monotonic() + _STANDBY_DB_REFRESH_INTERVAL_SECONDS
            )
            if observed_shared_sync is not None and (
                self._standby_last_seen_shared_sync_at is None
                or observed_shared_sync > self._standby_last_seen_shared_sync_at
            ):
                self._standby_last_seen_shared_sync_at = observed_shared_sync
            logger.debug(
                "Standby refreshed %d verified external matches (%d quarantined) and %d scorecards from PostgreSQL.",
                verified,
                quarantined,
                sc_count,
            )
            return "ok"
        except (DatabaseUnavailableError, SQLAlchemyError, OSError) as exc:
            reason = type(exc).__name__
            is_connection_failure = isinstance(
                exc,
                (DatabaseUnavailableError, OperationalError, InterfaceError, OSError),
            ) or bool(getattr(exc, "connection_invalidated", False))
            if is_connection_failure:
                database_manager.mark_disconnected(reason=reason)
                self._record_db_recovery_failure(reason)
            self._record_standby_hydration_error(reason)
            logger.warning(
                "Standby PostgreSQL cache refresh failed (%s); keeping cached matches intact.",
                reason,
            )
            return "error"
        finally:
            self._db_recovery_lock.release()

    def _record_persist_outcome(
        self,
        status: SyncStateWriteStatus,
        *,
        operation: str,
        fencing_token: int | None = None,
    ) -> None:
        self._db_persist_seq += 1
        self._last_db_persist_status = status
        if status in {"committed", "skipped_memory_mode"}:
            if (
                status == "committed"
                and isinstance(self._error_category, str)
                and self._error_category.startswith("db_persist_")
            ):
                self._error_category = None
            return
        category = f"db_persist_{status}"
        self._error_category = category
        fence_label = (
            str(fencing_token)
            if isinstance(fencing_token, int) and not isinstance(fencing_token, bool)
            else "none"
        )
        message = (
            f"Sync-state DB write not committed during '{operation}' "
            f"(reason={status}, fence={fence_label})."
        )
        if status == "stale_fence":
            message += " See docs/operations/redis-fencing-recovery.md if Redis counter was reset."
        logger.warning("%s", message)
        self._recent_errors.append(
            {
                "at": datetime.now(timezone.utc).isoformat(),
                "category": category,
                "message": message[:180],
            }
        )
        if len(self._recent_errors) > 20:
            self._recent_errors = self._recent_errors[-20:]

    def _on_persist_task_done(self, task: asyncio.Task[Any]) -> None:
        self._active_persist_tasks.discard(task)
        if not task.cancelled():
            try:
                exc = task.exception()
            except BaseException as err:
                logger.warning(
                    "Persist worker '%s' exception inspection failed (%s).",
                    task.get_name(),
                    type(err).__name__,
                )
            else:
                if exc is not None:
                    logger.warning(
                        "Persist worker '%s' ended with unexpected %s.",
                        task.get_name(),
                        type(exc).__name__,
                    )

    async def _wait_for_db_persist_lock(
        self,
        *,
        timeout_seconds: float = _DB_PERSIST_LOCK_WAIT_SECONDS,
    ) -> bool:
        """Wait briefly on the event loop for _db_persist_lock without consuming executor threads."""
        if not self._db_persist_lock.locked():
            return True
        deadline = time.monotonic() + max(0.0, timeout_seconds)
        while self._db_persist_lock.locked():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            await asyncio.sleep(min(remaining, _DB_PERSIST_LOCK_POLL_SECONDS))
        return True

    async def _run_persist_task_shielded(
        self,
        func: Any,
        /,
        *args: Any,
        task_name: str,
        busy_result: Any,
        lock_wait_seconds: float = _DB_PERSIST_LOCK_WAIT_SECONDS,
        drain_timeout_seconds: float = _PERSIST_CANCEL_DRAIN_SECONDS,
        **kwargs: Any,
    ) -> Any:
        """Run a DB persist worker while avoiding executor buildup and retaining locks on cancel."""
        if not await self._wait_for_db_persist_lock(timeout_seconds=lock_wait_seconds):
            logger.warning(
                "Skipped persist worker '%s': _db_persist_lock remained busy for %.1fs.",
                task_name,
                lock_wait_seconds,
            )
            return busy_result
        persist_task = asyncio.create_task(
            asyncio.to_thread(func, *args, **kwargs),
            name=task_name,
        )
        self._active_persist_tasks.add(persist_task)
        persist_task.add_done_callback(self._on_persist_task_done)
        try:
            return await asyncio.shield(persist_task)
        except asyncio.CancelledError:
            deadline = time.monotonic() + max(0.0, drain_timeout_seconds)
            while not persist_task.done():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning(
                        "Persist worker '%s' still executing after %.1fs cancellation drain; "
                        "_db_persist_lock will serialize subsequent writes.",
                        task_name,
                        drain_timeout_seconds,
                    )
                    break
                try:
                    await asyncio.wait_for(
                        asyncio.shield(persist_task),
                        timeout=min(remaining, 2.0),
                    )
                except asyncio.TimeoutError:
                    continue
                except asyncio.CancelledError:
                    continue
                except BaseException:
                    break
            if persist_task.done() and not persist_task.cancelled():
                try:
                    exc = persist_task.exception()
                except BaseException as err:
                    logger.warning(
                        "Persist worker '%s' exception inspection failed (%s).",
                        task_name,
                        type(err).__name__,
                    )
                else:
                    if exc is not None:
                        logger.warning(
                            "Persist worker '%s' ended with unexpected %s during cancel drain.",
                            task_name,
                            type(exc).__name__,
                        )
            raise

    def _select_auto_scorecard_candidate(
        self,
        now_mono: float,
        *,
        now_utc: datetime | None = None,
    ) -> ExternalMatch | None:
        """Pick at most one eligible external match needing a quota-safe scorecard fetch.

        Priority:
          1. Active live match whose cached scorecard is severely outdated (>1h behind).
             Prevents a wave of new domestic fixtures from starving flagship live scorecards.
          2. Active live match with scores and no cached scorecard yet (international first).
          3. Active live match whose cached scorecard lags live progress (oldest first).
          4. Most recent completed/abandoned match with scores and no cached scorecard yet.
        """
        provider_prefix = f"{self._provider.provider_name}:"
        ref_utc = now_utc or datetime.now(timezone.utc)
        with self._cache_lock:
            candidates = list(self._matches_by_id.values())
            quarantined = set(self._quarantined_by_id)

        live_severely_behind: list[ExternalMatch] = []
        live_missing: list[ExternalMatch] = []
        live_behind: list[ExternalMatch] = []
        terminal_missing: list[ExternalMatch] = []

        for m in candidates:
            if (
                m.id == "demo"
                or not m.id.startswith(provider_prefix)
                or m.id in quarantined
                or m.id in self._scorecards_in_flight
                or not m.scores
                or m.match_status not in {"live", "completed", "abandoned"}
            ):
                continue
            if now_mono < self._auto_scorecard_next_attempt_monotonic.get(m.id, 0.0):
                continue
            existing_sc = self._scorecards_by_id.get(m.id)
            if m.match_status == "live":
                # Do not burn automatic live scorecard budget on old ghost matches that stopped
                # appearing in recent successful /cricScore live syncs.
                if self._is_dropped_stale_live(m):
                    continue
                if existing_sc is None:
                    live_missing.append(m)
                else:
                    existing_prog = self._scorecard_progress_by_id.get(m.id)
                    if existing_prog is None or _match_progress_key(m) > existing_prog:
                        sc_ts = _ensure_utc_datetime(existing_sc.fetched_at)
                        if self._is_telemetry_quota_provider():
                            stale_threshold = _AUTO_SCORECARD_STALE_PRIORITY_SECONDS
                        elif m.category == "international":
                            stale_threshold = _SPORTSCORE_SCORECARD_STALE_PRIORITY_SECONDS
                        else:
                            # Keep non-international lagging refreshes from starving uncached live fixtures.
                            stale_threshold = _SPORTSCORE_SCORECARD_DOMESTIC_STALE_PRIORITY_SECONDS
                        if sc_ts is None or (ref_utc - sc_ts).total_seconds() >= stale_threshold:
                            live_severely_behind.append(m)
                        else:
                            live_behind.append(m)
            elif existing_sc is None:
                terminal_missing.append(m)

        def _recency_key(item: ExternalMatch) -> float:
            ts = _ensure_utc_datetime(item.last_provider_fetch_at) or _ensure_utc_datetime(item.scheduled_at)
            return ts.timestamp() if ts is not None else 0.0

        def _tier_rank(item: ExternalMatch) -> int:
            return _SCORECARD_CATEGORY_PRIORITY.get(item.category, 3)

        def _paused_rank(item: ExternalMatch) -> int:
            # Prefer actively progressing play over Stumps/Lunch/Tea/break pauses so
            # limited provider capacity updates live batting/bowling lines first.
            txt = (item.status_text or "").lower()
            paused_cues = (
                "stumps",
                "lunch",
                "tea",
                "innings break",
                "rain",
                "wet outfield",
                "bad light",
                "play suspended",
                "drinks",
            )
            return 1 if any(cue in txt for cue in paused_cues) else 0

        def _scorecard_age_key(item: ExternalMatch) -> float:
            sc = self._scorecards_by_id.get(item.id)
            ts = _ensure_utc_datetime(sc.fetched_at) if sc is not None else None
            return ts.timestamp() if ts is not None else 0.0

        if live_severely_behind:
            # Refresh actively progressing severely outdated scorecards first (oldest first, then tier).
            return min(
                live_severely_behind,
                key=lambda item: (_paused_rank(item), _scorecard_age_key(item), _tier_rank(item), -_recency_key(item)),
            )
        if live_missing:
            # Prefer actively progressing international/franchise fixtures ahead of domestic/paused batches.
            return min(
                live_missing,
                key=lambda item: (_paused_rank(item), _tier_rank(item), -_recency_key(item)),
            )
        if live_behind:
            # Update actively progressing oldest lagging scorecard first for fair multi-match rotation.
            return min(
                live_behind,
                key=lambda item: (_paused_rank(item), _scorecard_age_key(item), _tier_rank(item), -_recency_key(item)),
            )
        if terminal_missing:
            return min(terminal_missing, key=lambda item: (_tier_rank(item), -_recency_key(item)))
        return None

    def _scorecard_supports_single_attempt(self) -> bool:
        target = getattr(self._provider, "fetch_match_scorecard", None)
        if not callable(target):
            return False
        params = inspect.signature(target).parameters
        return "single_attempt" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )

    def _scorecard_reserved_cost(self, cfg: Settings) -> tuple[int, bool]:
        """Return (reserved_cost, use_single_attempt) so scorecards never over-reserve or retry unexpectedly."""
        unit_cost = 1 if not self._is_telemetry_quota_provider() else cfg.cricket_scorecard_hit_cost
        use_single_attempt = self._scorecard_supports_single_attempt()
        reserved_cost = unit_cost if use_single_attempt else unit_cost * self._provider_max_attempts()
        return reserved_cost, use_single_attempt

    async def _maybe_auto_fetch_scorecards(
        self,
        cfg: Settings,
        *,
        active_lease: LeaderLease,
        leader_lost: asyncio.Event,
    ) -> None:
        """Leader-only globally paced, quota-guarded automatic external scorecard refresh."""
        if (
            not cfg.cricket_sync_enabled
            or not self._is_configured(cfg)
            or self._cache.is_in_cooldown()
            or self._cache.is_quota_exhausted()
            or self._scorecards_in_flight
            or leader_lost.is_set()
            or self._coordinator.lease != active_lease
        ):
            return

        telemetry_quota = self._is_telemetry_quota_provider()
        global_cache_key = self._auto_scorecard_global_cache_key()
        global_spacing = (
            _AUTO_SCORECARD_GLOBAL_SPACING_SECONDS
            if telemetry_quota
            else _SPORTSCORE_SCORECARD_GLOBAL_SPACING_SECONDS
        )
        live_refresh_seconds = (
            _AUTO_SCORECARD_LIVE_REFRESH_SECONDS
            if telemetry_quota
            else _SPORTSCORE_SCORECARD_LIVE_REFRESH_SECONDS
        )
        now_mono = time.monotonic()
        if now_mono < self._auto_scorecard_global_next_monotonic:
            return
        if await self._cache.get_json(global_cache_key) is not None:
            self._auto_scorecard_global_next_monotonic = now_mono + global_spacing
            return

        reserved_cost, _use_single_attempt = self._scorecard_reserved_cost(cfg)
        auto_floor: int | None = None
        if telemetry_quota:
            sc_required = max(
                reserved_cost,
                cfg.cricket_scorecard_min_remaining_hits,
                cfg.cricket_min_reserve_hits + reserved_cost,
            )
            # Always reserve capacity for ongoing live /cricScore polling before auto-fetching scorecards.
            live_auto_floor = max(sc_required, _AUTO_SCORECARD_LIVE_RESERVE_HITS + reserved_cost)
            remaining = self._available_hits()
            if remaining is None or remaining < live_auto_floor:
                return
            auto_floor = live_auto_floor

        candidate = self._select_auto_scorecard_candidate(now_mono)
        if candidate is None:
            return

        provider_match_id = candidate.provider_match_id
        retry_cache_key = self._auto_scorecard_retry_cache_key(provider_match_id)
        if await self._cache.get_json(retry_cache_key) is not None:
            # Mirror restart-persistent Redis cooldown into memory to avoid repeated cache probes.
            self._auto_scorecard_next_attempt_monotonic[candidate.id] = (
                now_mono + live_refresh_seconds
            )
            return

        if len(self._auto_scorecard_next_attempt_monotonic) >= _AUTO_SCORECARD_CACHE_MAX_ENTRIES:
            oldest_key = min(
                self._auto_scorecard_next_attempt_monotonic,
                key=lambda k: self._auto_scorecard_next_attempt_monotonic[k],
            )
            self._auto_scorecard_next_attempt_monotonic.pop(oldest_key, None)
        # Enforce global inter-scorecard spacing in memory and Redis so multiple live matches
        # never drain daily quota or starve live score polling back-to-back across ticks or restarts.
        self._auto_scorecard_global_next_monotonic = now_mono + global_spacing
        await self._cache.set_json(
            global_cache_key,
            {"active": True},
            ttl_seconds=int(global_spacing),
        )
        per_match_retry = (
            _AUTO_SCORECARD_RETRY_SECONDS
            if telemetry_quota
            else _SPORTSCORE_SCORECARD_RETRY_SECONDS
        )
        self._auto_scorecard_next_attempt_monotonic[candidate.id] = now_mono + per_match_retry
        await self._cache.set_json(
            retry_cache_key,
            {"retry": True},
            ttl_seconds=int(per_match_retry),
        )

        call_started_utc = datetime.now(timezone.utc)
        try:
            sc = await self.get_scorecard(
                candidate.id,
                settings=cfg,
                allow_provider_fetch=True,
                min_remaining_hits_override=auto_floor,
                required_leader_lease=active_lease,
            )
        except (
            CricketDataSyncDisabledError,
            CricketDataQuotaGuardError,
            CricketDataCoordinationError,
            CricketDataPersistenceError,
        ) as exc:
            logger.debug("Auto scorecard fetch skipped for '%s' (%s).", candidate.id, type(exc).__name__)
            if not isinstance(exc, CricketDataSyncDisabledError):
                # Shorten transient skip backoff so Redis/DB/quota blips do not freeze retries.
                transient_delay = (
                    _AUTO_SCORECARD_TRANSIENT_RETRY_SECONDS
                    if telemetry_quota
                    else _SPORTSCORE_SCORECARD_TRANSIENT_RETRY_SECONDS
                )
                self._auto_scorecard_global_next_monotonic = time.monotonic() + transient_delay
                await self._cache.set_json(
                    global_cache_key,
                    {"active": True},
                    ttl_seconds=int(transient_delay),
                )
                self._auto_scorecard_next_attempt_monotonic[candidate.id] = (
                    time.monotonic() + transient_delay
                )
                await self._cache.set_json(
                    retry_cache_key,
                    {"retry": True},
                    ttl_seconds=int(transient_delay),
                )
            return

        if sc is not None and candidate.match_status == "live":
            populated = any(inn.batting or inn.bowling for inn in sc.innings)
            sc_fetched_at = _ensure_utc_datetime(sc.fetched_at)
            # Only reset per-match live cooldown when this call genuinely fetched a newer populated scorecard;
            # never shorten backoff when get_scorecard returned cached/cooldown/stale-skipped data.
            if populated and sc_fetched_at is not None and sc_fetched_at >= call_started_utc:
                self._auto_scorecard_next_attempt_monotonic[candidate.id] = (
                    time.monotonic() + live_refresh_seconds
                )
                await self._cache.set_json(
                    retry_cache_key,
                    {"retry": True},
                    ttl_seconds=int(live_refresh_seconds),
                )

    def _select_dropped_live_reconcile_candidate(
        self,
        now_mono: float,
        *,
        cfg: Settings,
        now_utc: datetime | None = None,
    ) -> ExternalMatch | None:
        """Select the oldest active-provider 'live' match absent from recent successful live syncs.

        Only runs for non-metered providers (e.g. SportScore) after a fresh live sync so matches
        dropped from `/live/` (commonly because they finished) are checked honestly via the
        provider match detail endpoint without burning CricketData's metered daily quota.
        """
        if self._is_telemetry_quota_provider():
            return None
        latest_live = _ensure_utc_datetime(self._last_live_sync_at)
        if latest_live is None:
            return None
        ref_utc = now_utc or datetime.now(timezone.utc)
        max_sync_age = max(float(cfg.cricket_live_delayed_seconds), 360.0)
        if (ref_utc - latest_live).total_seconds() > max_sync_age:
            # Wait for a fresh /live/ batch before checking individual dropped matches.
            return None

        provider_prefix = f"{self._provider.provider_name}:"
        with self._cache_lock:
            candidates = list(self._matches_by_id.values())
            quarantined = set(self._quarantined_by_id)

        eligible: list[ExternalMatch] = []
        for m in candidates:
            if (
                m.id == "demo"
                or not m.id.startswith(provider_prefix)
                or m.id in quarantined
                or m.id in self._scorecards_in_flight
                or m.match_status != "live"
            ):
                continue
            if now_mono < self._dropped_live_reconcile_next_attempt_monotonic.get(m.id, 0.0):
                continue
            match_fetch = _ensure_utc_datetime(m.last_provider_fetch_at)
            if (
                match_fetch is not None
                and (latest_live - match_fetch).total_seconds()
                < _DROPPED_LIVE_RECONCILE_MIN_ABSENCE_SECONDS
            ):
                continue
            eligible.append(m)

        if not eligible:
            return None
        return min(
            eligible,
            key=lambda item: (
                (_ensure_utc_datetime(item.last_provider_fetch_at) or datetime.min.replace(tzinfo=timezone.utc)).timestamp(),
                item.id,
            ),
        )

    def _has_dropped_live_reconcile_candidates(
        self,
        *,
        cfg: Settings,
        now_utc: datetime | None = None,
    ) -> bool:
        return (
            self._select_dropped_live_reconcile_candidate(
                time.monotonic(),
                cfg=cfg,
                now_utc=now_utc,
            )
            is not None
        )

    async def _maybe_reconcile_dropped_live_matches(
        self,
        cfg: Settings,
        *,
        active_lease: LeaderLease,
        leader_lost: asyncio.Event,
    ) -> bool:
        """Reconcile at most one dropped active-provider live match via provider detail endpoint.

        Never fabricates completion: match status updates strictly from the provider's response,
        respecting leader fencing, cooldowns, Retry-After, and 404 negative caching.
        """
        if (
            self._is_telemetry_quota_provider()
            or not cfg.cricket_sync_enabled
            or not self._is_configured(cfg)
            or self._cache.is_in_cooldown()
            or self._sync_lock.locked()
            or leader_lost.is_set()
            or self._coordinator.lease != active_lease
        ):
            return False

        fetch_detail = getattr(self._provider, "fetch_match_scorecard", None)
        if not callable(fetch_detail):
            return False

        now_mono = time.monotonic()
        if now_mono < self._dropped_live_reconcile_global_next_monotonic:
            return False

        global_cache_key = f"{_DROPPED_LIVE_RECONCILE_GLOBAL_CACHE_KEY}{self._provider.provider_name}"
        if await self._cache.get_json(global_cache_key) is not None:
            self._dropped_live_reconcile_global_next_monotonic = (
                now_mono + _DROPPED_LIVE_RECONCILE_GLOBAL_SPACING_SECONDS
            )
            return False

        candidate = self._select_dropped_live_reconcile_candidate(now_mono, cfg=cfg)
        if candidate is None:
            return False

        retry_cache_key = (
            f"{_DROPPED_LIVE_RECONCILE_RETRY_CACHE_PREFIX}"
            f"{self._provider.provider_name}:{candidate.provider_match_id}"
        )
        if await self._cache.get_json(retry_cache_key) is not None:
            self._dropped_live_reconcile_next_attempt_monotonic[candidate.id] = (
                now_mono + _DROPPED_LIVE_RECONCILE_RETRY_SECONDS
            )
            return False

        if len(self._dropped_live_reconcile_next_attempt_monotonic) >= _AUTO_SCORECARD_CACHE_MAX_ENTRIES:
            oldest_key = min(
                self._dropped_live_reconcile_next_attempt_monotonic,
                key=lambda k: self._dropped_live_reconcile_next_attempt_monotonic[k],
            )
            self._dropped_live_reconcile_next_attempt_monotonic.pop(oldest_key, None)

        self._dropped_live_reconcile_global_next_monotonic = (
            now_mono + _DROPPED_LIVE_RECONCILE_GLOBAL_SPACING_SECONDS
        )
        await self._cache.set_json(
            global_cache_key,
            {"active": True},
            ttl_seconds=int(_DROPPED_LIVE_RECONCILE_GLOBAL_SPACING_SECONDS),
        )
        self._dropped_live_reconcile_next_attempt_monotonic[candidate.id] = (
            now_mono + _DROPPED_LIVE_RECONCILE_RETRY_SECONDS
        )
        await self._cache.set_json(
            retry_cache_key,
            {"retry": True},
            ttl_seconds=int(_DROPPED_LIVE_RECONCILE_RETRY_SECONDS),
        )

        self._scorecards_in_flight.add(candidate.id)
        try:
            bound_method, bound_args, bound_kwargs = self._bind_provider_call(
                fetch_detail,
                candidate.provider_match_id,
                settings=cfg,
            )
            if self._scorecard_supports_single_attempt():
                bound_kwargs["single_attempt"] = True
            res = await bound_method(*bound_args, **bound_kwargs)
        except CricketDataNotFoundError:
            self._dropped_live_reconcile_next_attempt_monotonic[candidate.id] = (
                time.monotonic() + float(_DROPPED_LIVE_RECONCILE_NOT_FOUND_TTL_SECONDS)
            )
            await self._cache.set_json(
                retry_cache_key,
                {"not_found": True},
                ttl_seconds=_DROPPED_LIVE_RECONCILE_NOT_FOUND_TTL_SECONDS,
            )
            logger.info(
                "Dropped live match '%s' returned 404 on detail reconciliation; preserving record and backing off %ds.",
                candidate.id,
                _DROPPED_LIVE_RECONCILE_NOT_FOUND_TTL_SECONDS,
            )
            return False
        except CricketDataError as exc:
            self._handle_provider_error(exc)
            if isinstance(exc, CricketDataRateLimitError):
                await self._coordinator.set_cooldown(
                    exc.retry_after_seconds or 3600.0,
                    reason=exc.category,
                )
            elif isinstance(exc, CricketDataAuthError):
                await self._coordinator.set_cooldown(1800.0, reason=exc.category)
            else:
                self._dropped_live_reconcile_next_attempt_monotonic[candidate.id] = (
                    time.monotonic() + _DROPPED_LIVE_RECONCILE_TRANSIENT_RETRY_SECONDS
                )
                await self._cache.set_json(
                    retry_cache_key,
                    {"retry": True},
                    ttl_seconds=int(_DROPPED_LIVE_RECONCILE_TRANSIENT_RETRY_SECONDS),
                )
            return False
        finally:
            self._scorecards_in_flight.discard(candidate.id)

        if leader_lost.is_set() or self._coordinator.lease != active_lease:
            return False
        if res is None or res.match is None or res.match.id != candidate.id:
            return False

        prev_by_id = {res.match.id: self._matches_by_id.get(res.match.id)}
        self._upsert_matches([res.match])
        if res.match.match_status in {"completed", "abandoned", "postponed"}:
            logger.info(
                "Reconciled dropped live match '%s' -> '%s' from provider detail.",
                candidate.id,
                res.match.match_status,
            )
        persist_res = await self._run_persist_task_shielded(
            self._persist_sync_snapshot_sync,
            cfg,
            fencing_token=active_lease.fencing_token,
            task_name="persist-dropped-live-reconcile",
            busy_result=SyncServicePersistResult(status="db_error", matches_written=0),
        )
        self._record_persist_outcome(
            persist_res.status,
            operation="dropped_live_reconcile",
            fencing_token=active_lease.fencing_token,
        )
        if persist_res.committed and not leader_lost.is_set() and self._coordinator.lease == active_lease:
            await self._publish_external_updates_after_commit(
                [res.match],
                prev_by_id,
                cfg,
                expected_lease=active_lease,
                leader_lost=leader_lost,
            )
        return True

    def _record_external_updates_sync(
        self,
        matches: list[ExternalMatch],
        prev_by_id: dict[str, ExternalMatch | None],
        *,
        expected_fence: int | None = None,
    ) -> tuple[bool, list[Any]]:
        if not self._db_persistence_enabled or not matches:
            return False, []
        try:
            with database_manager.create_session() as db:
                return record_external_match_updates(
                    db,
                    matches,
                    prev_by_id=prev_by_id,
                    expected_fence=expected_fence,
                )
        except (DatabaseUnavailableError, SQLAlchemyError, OSError) as exc:
            logger.debug("External match update logging skipped (%s).", type(exc).__name__)
            return False, []

    def _lease_still_valid(
        self,
        expected_lease: LeaderLease | None,
        leader_lost: asyncio.Event | None,
    ) -> bool:
        if expected_lease is None:
            return False
        if leader_lost is not None and leader_lost.is_set():
            return False
        return self._coordinator.is_leader and self._coordinator.lease == expected_lease

    async def _publish_external_updates_after_commit(
        self,
        res_matches: list[ExternalMatch],
        prev_by_id: dict[str, ExternalMatch | None],
        cfg: Settings,
        *,
        expected_lease: LeaderLease | None = None,
        leader_lost: asyncio.Event | None = None,
    ) -> None:
        if not self._db_persistence_enabled or not res_matches:
            return
        if not self._lease_still_valid(expected_lease, leader_lost):
            logger.debug("Skipped external update publish: leader lease missing or lost.")
            return
        candidates: list[ExternalMatch] = []
        for incoming in res_matches:
            current = self._matches_by_id.get(incoming.id) or incoming
            prev = prev_by_id.get(current.id)
            if prev is not None and build_update_fingerprint(prev) == build_update_fingerprint(current):
                continue
            candidates.append(current)
        if not candidates:
            return
        assert expected_lease is not None
        _table_ok, inserted = await asyncio.to_thread(
            self._record_external_updates_sync,
            candidates,
            prev_by_id,
            expected_fence=expected_lease.fencing_token,
        )
        if not inserted:
            return
        if not self._lease_still_valid(expected_lease, leader_lost):
            logger.warning(
                "Skipped external update broadcast/AI enrichment after leader loss (fence=%d).",
                expected_lease.fencing_token,
            )
            return
        match_names = {m.id: m.name for m in candidates}
        for item in inserted:
            if not self._lease_still_valid(expected_lease, leader_lost):
                break
            try:
                await live_event_hub.publish_event(
                    item.match_id,
                    {
                        "type": "match_update",
                        "event_id": f"match_update:{item.match_id}:{item.seq or item.fingerprint[:12]}",
                        "match_id": item.match_id,
                        "update": item.model_dump(mode="json"),
                    },
                )
            except Exception as exc:
                logger.debug("Failed to broadcast match_update (%s).", type(exc).__name__)
        if self._lease_still_valid(expected_lease, leader_lost):
            schedule_external_update_ai_enrichment(inserted, match_names, settings=cfg)

    def _persist_sync_snapshot_sync(
        self,
        cfg: Settings,
        *,
        fencing_token: int | None = None,
    ) -> SyncServicePersistResult:
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token <= 0:
            logger.warning("Skipped external match DB persist without a valid leader fencing token.")
            return SyncServicePersistResult(status="invalid_fence", matches_written=0)
        # Fail fast instead of blocking executor threads if an earlier DB operation still holds the lock.
        if not self._db_persist_lock.acquire(blocking=False):
            logger.warning("Skipped external match DB persist: _db_persist_lock is busy.")
            return SyncServicePersistResult(status="db_error", matches_written=0)
        try:
            if self._db_persistence_state == "degraded":
                self._maybe_recover_database_persistence_sync(cfg)
            if not self._db_persistence_enabled:
                if self._db_persistence_state == "memory_mode":
                    return SyncServicePersistResult(status="skipped_memory_mode", matches_written=0)
                return SyncServicePersistResult(status="db_error", matches_written=0)
            try:
                dirty_snapshot = self._take_dirty_match_snapshot()
                dirty_matches = [item[3] for item in dirty_snapshot]
                with database_manager.create_session() as db:
                    result = persist_sync_service_state(
                        db,
                        self,
                        settings=cfg,
                        fencing_token=fencing_token,
                        matches=dirty_matches,
                    )
                if result.committed:
                    self._mark_dirty_snapshot_committed(dirty_snapshot)
                return result
            except (DatabaseUnavailableError, SQLAlchemyError, OSError) as exc:
                logger.warning(
                    "External match DB persist failed (%s); in-memory cache preserved.",
                    type(exc).__name__,
                )
                return SyncServicePersistResult(status="db_error", matches_written=0)
        finally:
            self._db_persist_lock.release()

    def _persist_sync_state_only_sync(
        self,
        cfg: Settings,
        *,
        fencing_token: int | None = None,
    ) -> SyncStateWriteStatus:
        """Persist only the single cricket_sync_state row with atomic leader fencing."""
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token <= 0:
            logger.warning("Skipped external sync state DB persist without a valid leader fencing token.")
            return "invalid_fence"
        if not self._db_persist_lock.acquire(blocking=False):
            logger.warning("Skipped external sync state DB persist: _db_persist_lock is busy.")
            return "db_error"
        try:
            if self._db_persistence_state == "degraded":
                self._maybe_recover_database_persistence_sync(cfg)
            if not self._db_persistence_enabled:
                if self._db_persistence_state == "memory_mode":
                    return "skipped_memory_mode"
                return "db_error"
            try:
                with database_manager.create_session() as db:
                    return save_sync_state_with_status(
                        db,
                        self.get_status(cfg),
                        fencing_token=fencing_token,
                    )
            except (DatabaseUnavailableError, SQLAlchemyError, OSError) as exc:
                logger.warning(
                    "External sync state DB persist failed (%s); in-memory state preserved.",
                    type(exc).__name__,
                )
                return "db_error"
        finally:
            self._db_persist_lock.release()

    @asynccontextmanager
    async def _leader_renewal_guard(
        self,
        expected_lease: LeaderLease | None,
        *,
        operation: str,
    ) -> AsyncIterator[asyncio.Event]:
        """Renew the captured owner:fence lease every 30s while an operation runs."""
        leader_lost = asyncio.Event()
        if expected_lease is None:
            yield leader_lost
            return
        renew_stop = asyncio.Event()

        async def _renew_loop() -> None:
            max_renewals = 20  # Bounded ~10m cap so a wedged task cannot hold leadership forever.
            renewals = 0
            while (
                not renew_stop.is_set()
                and not self._stop_event.is_set()
                and renewals < max_renewals
            ):
                try:
                    await asyncio.wait_for(
                        renew_stop.wait(),
                        timeout=float(LEADER_RENEW_INTERVAL_SECONDS),
                    )
                    return
                except asyncio.TimeoutError:
                    pass
                if renew_stop.is_set() or self._stop_event.is_set():
                    return
                ok = await self._coordinator.renew_leader(expected_lease=expected_lease)
                renewals += 1
                if not ok:
                    leader_lost.set()
                    logger.warning(
                        "Leader lease lost or renewal failed during '%s' (fence=%d).",
                        operation,
                        expected_lease.fencing_token,
                    )
                    return
            if not renew_stop.is_set() and not self._stop_event.is_set():
                leader_lost.set()
                self._coordinator.clear_local_lease_if_fence(expected_lease.fencing_token)
                logger.warning(
                    "Leader lease renewal reached safety cap during '%s' (fence=%d).",
                    operation,
                    expected_lease.fencing_token,
                )

        renew_task = asyncio.create_task(
            _renew_loop(),
            name=f"renew-leader-lease-{operation}",
        )
        try:
            yield leader_lost
        finally:
            renew_stop.set()
            if not renew_task.done():
                renew_task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(renew_task), timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass

    def _next_memory_scorecard_fence(self) -> int:
        with self._cache_lock:
            self._memory_scorecard_fence_counter += 1
            return self._memory_scorecard_fence_counter

    def _allocate_scorecard_fence_sync(
        self,
        match_id: str,
        *,
        settings: Settings | None = None,
    ) -> tuple[Literal["ok", "memory_mode", "schema_missing", "db_error"], int]:
        """Allocate a WAL-durable PostgreSQL fencing token BEFORE acquiring the Redis lock."""
        if self._db_persistence_state == "memory_mode":
            return "memory_mode", self._next_memory_scorecard_fence()
        if self._db_persistence_state == "degraded":
            recovered = self._maybe_recover_database_persistence_sync(settings)
            if self._db_persistence_state == "memory_mode":
                return "memory_mode", self._next_memory_scorecard_fence()
            if not recovered:
                return "db_error", 0
        if not self._db_persistence_enabled:
            cfg = settings or get_settings()
            if (
                self._db_persistence_state == "uninitialized"
                and not cfg.is_database_configured
                and not self._db_persistence_configured
            ):
                return "memory_mode", self._next_memory_scorecard_fence()
            return "db_error", 0
        try:
            with database_manager.create_session() as db:
                token = allocate_scorecard_fence(db)
                if token is None:
                    return "schema_missing", 0
                return "ok", token
        except (DatabaseUnavailableError, SQLAlchemyError, OSError, ValueError) as exc:
            if isinstance(exc, (DatabaseUnavailableError, OSError, OperationalError, InterfaceError)):
                database_manager.mark_disconnected(reason=type(exc).__name__)
            logger.warning(
                "External scorecard fence allocation failed for '%s' (%s).",
                match_id,
                type(exc).__name__,
            )
            return "db_error", 0

    def _load_scorecard_state_from_db_sync(
        self,
        match_id: str,
        *,
        settings: Settings | None = None,
    ) -> tuple[Literal["ok", "memory_mode", "schema_missing", "db_error"], ScorecardDbState | None]:
        """Read committed scorecard + fence without swallowing DB outages as absent rows."""
        if self._db_persistence_state == "memory_mode":
            return "memory_mode", None
        if self._db_persistence_state == "degraded":
            recovered = self._maybe_recover_database_persistence_sync(settings)
            if self._db_persistence_state == "memory_mode":
                return "memory_mode", None
            if not recovered:
                return "db_error", None
        if not self._db_persistence_enabled:
            cfg = settings or get_settings()
            if (
                self._db_persistence_state == "uninitialized"
                and not cfg.is_database_configured
                and not self._db_persistence_configured
            ):
                return "memory_mode", None
            return "db_error", None
        try:
            with database_manager.create_session() as db:
                if not scorecard_fencing_schema_ready(db):
                    return "schema_missing", None
                return "ok", load_external_scorecard_state_by_match_id(db, match_id)
        except (DatabaseUnavailableError, SQLAlchemyError, OSError, ValueError) as exc:
            if isinstance(exc, (DatabaseUnavailableError, OSError, OperationalError, InterfaceError)):
                database_manager.mark_disconnected(reason=type(exc).__name__)
            logger.warning(
                "External scorecard fenced state read failed for '%s' (%s).",
                match_id,
                type(exc).__name__,
            )
            return "db_error", None

    def _persist_scorecard_sync(
        self,
        match_record: ExternalMatch | None,
        scorecard: ExternalMatchScorecard,
        progress_key: tuple[int, int, int],
        *,
        scorecard_fence: int | None = None,
        settings: Settings | None = None,
    ) -> ScorecardPersistOutcome:
        """Persist a fenced scorecard durably using the shared DB persistence lock."""
        if self._db_persistence_state == "memory_mode":
            return ScorecardPersistOutcome(status="memory_mode")
        if (
            not self._db_persistence_enabled
            and self._db_persistence_state == "uninitialized"
            and not self._db_persistence_configured
        ):
            cfg = settings or get_settings()
            if not cfg.is_database_configured:
                return ScorecardPersistOutcome(status="memory_mode")
        if (
            scorecard_fence is None
            or isinstance(scorecard_fence, bool)
            or not isinstance(scorecard_fence, int)
            or scorecard_fence <= 0
        ):
            logger.warning(
                "Rejected external scorecard DB persist for '%s': missing or invalid scorecard_fence.",
                scorecard.match_id,
            )
            return ScorecardPersistOutcome(status="failed")
        # Fail fast instead of blocking executor threads or overlapping fenced external_matches writes.
        if not self._db_persist_lock.acquire(blocking=False):
            logger.warning(
                "Skipped external scorecard DB persist for '%s': _db_persist_lock is busy.",
                scorecard.match_id,
            )
            return ScorecardPersistOutcome(status="failed")
        try:
            if self._db_persistence_state == "memory_mode":
                return ScorecardPersistOutcome(status="memory_mode")
            if self._db_persistence_state == "degraded":
                recovered = self._maybe_recover_database_persistence_sync(settings)
                if not recovered:
                    return ScorecardPersistOutcome(
                        status="memory_mode" if self._db_persistence_state == "memory_mode" else "failed"
                    )
            if not self._db_persistence_enabled:
                cfg = settings or get_settings()
                if (
                    self._db_persistence_state == "uninitialized"
                    and not cfg.is_database_configured
                    and not self._db_persistence_configured
                ):
                    return ScorecardPersistOutcome(status="memory_mode")
                return ScorecardPersistOutcome(status="failed")

            def _match_freshness_key(item: ExternalMatch) -> tuple[float, float, tuple[int, int, int]]:
                prov_dt = _ensure_utc_datetime(item.provider_updated_at)
                fetch_dt = _ensure_utc_datetime(item.last_provider_fetch_at)
                return (
                    prov_dt.timestamp() if prov_dt is not None else float("-inf"),
                    fetch_dt.timestamp() if fetch_dt is not None else float("-inf"),
                    _match_progress_key(item),
                )

            # Pick the fresher match record without overwriting a newer cached snapshot or
            # requiring res.match to be inserted into _matches_by_id before DB commit succeeds.
            effective_match = match_record
            match_dirty_entry: tuple[str, int, str, ExternalMatch] | None = None
            with self._cache_lock:
                latest_cached = self._matches_by_id.get(scorecard.match_id)
                if match_record is None:
                    effective_match = latest_cached
                elif latest_cached is not None and (
                    latest_cached is match_record
                    or _match_freshness_key(latest_cached) > _match_freshness_key(match_record)
                ):
                    effective_match = latest_cached
                if effective_match is not None and effective_match is latest_cached:
                    with self._dirty_lock:
                        dirty_cur = self._dirty_match_entries.get(scorecard.match_id)
                        if dirty_cur is not None and effective_match is dirty_cur[2]:
                            match_dirty_entry = (
                                scorecard.match_id,
                                dirty_cur[0],
                                dirty_cur[1],
                                dirty_cur[2],
                            )
            try:
                with database_manager.create_session() as db:
                    bundle_res = persist_external_scorecard_bundle(
                        db,
                        scorecard=scorecard,
                        match_record=effective_match,
                        progress_key=progress_key,
                        scorecard_fence=scorecard_fence,
                    )
                    if bundle_res.status == "schema_missing":
                        return ScorecardPersistOutcome(status="schema_missing")
                    if bundle_res.status == "invalid_fence":
                        return ScorecardPersistOutcome(status="failed")
                    if bundle_res.status == "stale_fence" or not bundle_res.scorecard_written:
                        logger.warning(
                            "Scorecard DB upsert for '%s' rejected stale token (fence=%d); "
                            "reloading existing authoritative scorecard.",
                            scorecard.match_id,
                            scorecard_fence,
                        )
                        existing = load_external_scorecard_by_match_id(db, scorecard.match_id)
                        db_matches = search_persisted_external_matches(db, match_id=scorecard.match_id)
                        return ScorecardPersistOutcome(
                            status="stale_skipped",
                            authoritative_scorecard=existing[0] if existing is not None else None,
                            authoritative_progress=existing[1] if existing is not None else None,
                            authoritative_match=db_matches[0] if db_matches else None,
                        )
                    if match_dirty_entry is not None and bundle_res.match_written > 0:
                        self._mark_dirty_snapshot_committed([match_dirty_entry])
                return ScorecardPersistOutcome(status="persisted")
            except (DatabaseUnavailableError, SQLAlchemyError, OSError, ValueError) as exc:
                if isinstance(exc, (DatabaseUnavailableError, OSError)):
                    database_manager.mark_disconnected(reason=type(exc).__name__)
                logger.warning(
                    "External scorecard DB persist failed for '%s' (%s).",
                    scorecard.match_id,
                    type(exc).__name__,
                )
                return ScorecardPersistOutcome(status="failed")
        finally:
            self._db_persist_lock.release()

    def _load_scorecard_from_db_sync(
        self,
        match_id: str,
    ) -> tuple[ExternalMatchScorecard, tuple[int, int, int] | None] | None:
        if self._db_persistence_state == "degraded":
            self._maybe_recover_database_persistence_sync()
        if not self._db_persistence_enabled:
            return None
        try:
            with database_manager.create_session() as db:
                return load_external_scorecard_by_match_id(db, match_id)
        except (DatabaseUnavailableError, SQLAlchemyError, OSError) as exc:
            logger.warning(
                "External scorecard DB lookup failed for '%s' (%s).",
                match_id,
                type(exc).__name__,
            )
            return None

    def _provider_max_attempts(self) -> int:
        raw = getattr(self._provider, "max_attempts", 1)
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
            return 1
        return raw

    def _live_target_method_and_cost(self) -> tuple[Any, int, bool]:
        """Return (target_method, reserved_cost, use_single_attempt) for live sync."""
        fetch_cric_score = getattr(self._provider, "fetch_cric_score", None)
        target_method = (
            fetch_cric_score
            if callable(fetch_cric_score)
            else self._provider.fetch_current_matches
        )
        params = inspect.signature(target_method).parameters
        use_single_attempt = "single_attempt" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        reserved_cost = 1 if use_single_attempt else self._provider_max_attempts()
        return target_method, reserved_cost, use_single_attempt

    def _live_reserved_cost(self) -> int:
        """Worst-case hit cost reserved per live summary sync cycle."""
        return self._live_target_method_and_cost()[1]

    @staticmethod
    def _bind_provider_call(
        method: Any,
        *args: Any,
        settings: Settings,
    ) -> tuple[Any, tuple[Any, ...], dict[str, Any]]:
        """Resolve explicit Settings forwarding before marking an outbound attempt started."""
        params = inspect.signature(method).parameters
        accepts_settings = "settings" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        kwargs: dict[str, Any] = {"settings": settings} if accepts_settings else {}
        return method, args, kwargs

    def _record_unexpected_outbound_uncertainty(
        self,
        res: Any,
        *,
        unit_cost: int,
        reserved_cost: int,
    ) -> None:
        """Hold conservative usage when an unexpected error occurs after an outbound call started."""
        if res is not None:
            attempts_made = getattr(res, "attempts_made", 0)
            if (
                isinstance(attempts_made, int)
                and not isinstance(attempts_made, bool)
                and attempts_made > 0
            ):
                self._cache.record_uncertain_usage(unit_cost * attempts_made)
                return
        self._cache.record_uncertain_usage(reserved_cost)

    def _record_error_uncertain_usage(self, exc: CricketDataError, *, unit_cost: int) -> None:
        uncertain_attempts = getattr(exc, "uncertain_attempts", 0)
        if isinstance(uncertain_attempts, bool) or not isinstance(uncertain_attempts, int):
            uncertain_attempts = 0
        if uncertain_attempts <= 0 and isinstance(exc, CricketDataTimeoutError):
            uncertain_attempts = 1
        if uncertain_attempts > 0:
            self._cache.record_uncertain_usage(unit_cost * uncertain_attempts)

    def _record_response_quota(
        self,
        res: Any,
        *,
        generation: int,
        unit_cost: int,
    ) -> None:
        hits_today = res.quota.hits_today
        hits_limit = res.quota.hits_limit
        self._cache.record_quota(hits_today, hits_limit, generation=generation)
        uncertain_attempts = getattr(res, "uncertain_attempts", 0)
        if (
            hits_today is None
            and isinstance(uncertain_attempts, int)
            and not isinstance(uncertain_attempts, bool)
            and uncertain_attempts > 0
        ):
            self._cache.record_uncertain_usage(unit_cost * uncertain_attempts)

    def _handle_provider_error(self, exc: CricketDataError) -> None:
        if isinstance(exc, CricketDataSyncDisabledError):
            logger.info("CricketData operation skipped because CRICKET_SYNC_ENABLED=false.")
            return
        self._error_category = exc.category
        self._consecutive_errors += 1
        self._recent_errors.append(
            {
                "at": datetime.now(timezone.utc).isoformat(),
                "category": exc.category,
                "message": str(exc)[:180],
            }
        )
        if len(self._recent_errors) > 20:
            self._recent_errors = self._recent_errors[-20:]
        if isinstance(exc, CricketDataRateLimitError):
            self._status = "rate_limited"
            self._scheduler_state = "paused_quota"
            self._cache.set_cooldown(exc.retry_after_seconds or 3600.0)
        elif isinstance(exc, CricketDataAuthError):
            self._status = "unavailable"
            self._scheduler_state = "backing_off"
            self._cache.set_cooldown(1800.0)
        else:
            with self._cache_lock:
                has_matches = bool(self._matches_by_id)
            self._status = "stale" if has_matches else "unavailable"
            self._scheduler_state = "backing_off"

    def _remaining_hits(self) -> int | None:
        hits_today = self._cache.hits_today
        hits_limit = self._cache.hits_limit
        if (
            isinstance(hits_today, bool)
            or isinstance(hits_limit, bool)
            or not isinstance(hits_today, int)
            or not isinstance(hits_limit, int)
            or hits_today < 0
            or hits_limit <= 0
        ):
            return None
        return max(0, hits_limit - hits_today)

    def _available_hits(self) -> int | None:
        """Return remaining hits minus in-flight scorecard/sync and uncertain holds, or None if invalid."""
        remaining = self._remaining_hits()
        if remaining is None:
            return None
        return max(
            0,
            remaining
            - self._reserved_scorecard_hits
            - self._reserved_sync_hits
            - self._cache.uncertain_hits,
        )

    def _is_dropped_stale_live(self, match: ExternalMatch) -> bool:
        """Return True when a 'live' record was absent from recent successful live syncs (>30m)."""
        if match.match_status != "live":
            return False
        latest_live = _ensure_utc_datetime(self._last_live_sync_at)
        match_fetch = _ensure_utc_datetime(match.last_provider_fetch_at)
        if latest_live is None or match_fetch is None:
            return False
        return (latest_live - match_fetch).total_seconds() > _GHOST_LIVE_ABSENCE_SECONDS

    def has_active_live_matches(self) -> bool:
        active_provider = self._provider.provider_name
        with self._cache_lock:
            return any(
                m.provider == active_provider
                and m.match_status == "live"
                and not self._is_dropped_stale_live(m)
                for m in self._matches_by_id.values()
            )

    def compute_next_live_interval_seconds(self, settings: Settings | None = None) -> int | None:
        """Select refresh interval from live activity, reservable quota & error backoff.

        Prioritizes the configured normal live interval whenever active live matches exist
        and a worst-case request can still be safely reserved above `cricket_min_reserve_hits`.
        Does not throttle active live matches to low-quota/critical-quota intervals while
        usable quota remains.
        """
        cfg = settings or get_settings()
        if self._is_telemetry_quota_provider():
            remaining = self._available_hits()
            if remaining is None or remaining < cfg.cricket_min_reserve_hits + self._live_reserved_cost():
                return None

        if self.has_active_live_matches():
            base = cfg.cricket_live_refresh_interval_seconds
        elif not self._is_telemetry_quota_provider():
            # Respect SportScore ~60s cache and 10k/day guideline while detecting new matches promptly.
            base = max(cfg.cricket_live_refresh_interval_seconds, int(_SPORTSCORE_IDLE_REFRESH_SECONDS))
        else:
            # Conserve free daily quota when no live matches are active (1 hit/hr idle).
            base = max(cfg.cricket_live_sync_interval_seconds, 3600)

        if self._consecutive_errors > 0:
            multiplier = 2 ** min(self._consecutive_errors, 4)
            return min(base * multiplier, 3600)
        return base

    def _sync_quota_key_scope(self, cfg: Settings) -> str | None:
        """Bind coordinator quota keys to a non-reversible SHA-256 scope of the active API key."""
        scope = (
            "sportscore"
            if not self._is_telemetry_quota_provider()
            else compute_api_key_scope(cfg.cricket_data_api_key)
        )
        if self._active_quota_key_scope != scope:
            if self._active_quota_key_scope is not None:
                self._local_db_quota_trusted = False
            self._active_quota_key_scope = scope
        self._coordinator.set_quota_key_scope(scope)
        return scope

    def _mirror_shared_quota(self, snap: SharedQuotaSnapshot | None) -> None:
        if snap is None:
            return
        if snap.telemetry_valid:
            self._local_db_quota_trusted = True
        self._quota_utc_day = normalize_utc_day(snap.utc_day) if snap.telemetry_valid else None
        self._cache.apply_shared_snapshot(
            hits_today=snap.hits_today,
            hits_limit=snap.hits_limit,
            uncertain_hits=snap.uncertain_hits,
            quota_uncertain=snap.quota_uncertain,
            cooldown_remaining_seconds=snap.cooldown_remaining_seconds,
        )

    async def _reconcile_quota_scope_on_init(self, cfg: Settings) -> str | None:
        """Prevent legacy or previous-key DB quota from polluting a rotated API key's Redis scope."""
        active_scope = self._sync_quota_key_scope(cfg)
        shared_sched = await self._coordinator.read_schedule()
        if not self._is_telemetry_quota_provider():
            self._merge_shared_schedule(shared_sched)
            return active_scope
        existing_quota = await self._coordinator.read_quota()
        if existing_quota is not None and existing_quota.telemetry_valid:
            self._local_db_quota_trusted = True
            self._mirror_shared_quota(existing_quota)
        elif active_scope is not None and (
            shared_sched is None or shared_sched.quota_key_scope != active_scope
        ):
            # Do not seed the rotated key from another key's DB state, and do not assume 0/100;
            # leave telemetry empty so the single authoritative daily probe fetches real usage.
            self._local_db_quota_trusted = False
            self._quota_utc_day = None
            self._cache.apply_shared_snapshot(
                hits_today=None,
                hits_limit=None,
                uncertain_hits=0,
                quota_uncertain=False,
            )
            logger.info(
                "Detected CricketData API key rotation (scope changed); "
                "preserving historical quota records and awaiting authoritative probe."
            )
        else:
            self._local_db_quota_trusted = True
            await self._seed_shared_quota_from_local_if_same_day()
            self._mirror_shared_quota(await self._coordinator.read_quota())
        self._merge_shared_schedule(shared_sched)
        return active_scope

    async def _seed_shared_quota_from_local_if_same_day(self) -> None:
        """Seed today's Redis quota hash only when local authoritative state matches Redis server UTC day."""
        if not self._local_db_quota_trusted:
            return
        server_day = await self._coordinator.server_utc_day()
        if server_day is None or self._quota_utc_day != server_day:
            return
        await self._coordinator.seed_quota_if_absent(
            self._cache.hits_today,
            self._cache.hits_limit,
            utc_day=server_day,
            uncertain_hits=self._cache.uncertain_hits,
        )

    async def _attempt_daily_quota_probe(
        self,
        cfg: Settings,
        *,
        require_leader: bool = True,
        allow_uncertainty_recovery: bool = False,
    ) -> tuple[bool, int, str]:
        """Run one coordinated, non-retried probe to obtain authoritative UTC quota telemetry.

        Returns (initialized_or_recovered, matches_updated, reason). Never fabricates
        hits_today=0, never bypasses CRICKET_SYNC_ENABLED, cooldowns, hits_limit, or
        min_reserve, and uses Redis-enforced backoff.
        """
        if not self._is_configured(cfg):
            self._status = "not_configured"
            self._scheduler_state = "idle"
            return False, 0, "Provider is not configured."
        if not cfg.cricket_sync_enabled:
            logger.info("Daily quota probe skipped because CRICKET_SYNC_ENABLED=false.")
            return False, 0, "CricketData synchronization is currently paused (CRICKET_SYNC_ENABLED=false)."
        if not await self._coordinator.ensure_connected():
            self._coordination_unavailable = True
            return False, 0, "Distributed coordination (Redis) is unavailable; quota initialization is paused."
        self._coordination_unavailable = False
        self._sync_quota_key_scope(cfg)
        if require_leader and not self._coordinator.is_leader:
            return False, 0, "Standby instance cannot initialize daily quota."

        async with self._sync_lock:
            if not self._is_configured(cfg):
                return False, 0, "Provider is not configured."
            if not cfg.cricket_sync_enabled:
                return False, 0, "CricketData synchronization is currently paused (CRICKET_SYNC_ENABLED=false)."
            op_lease = self._coordinator.lease
            if require_leader:
                if op_lease is None or not await self._coordinator.renew_leader(expected_lease=op_lease):
                    return False, 0, "Lost leader lease before daily quota initialization."

            async with self._leader_renewal_guard(op_lease, operation="daily_quota_probe") as leader_lost:
                fetch_cric_score = getattr(self._provider, "fetch_cric_score", None)
                target_method = (
                    fetch_cric_score
                    if callable(fetch_cric_score)
                    else self._provider.fetch_current_matches
                )
                params = inspect.signature(target_method).parameters
                supports_single_attempt = "single_attempt" in params or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                )
                unit_cost = 1
                reserved_cost = unit_cost if supports_single_attempt else unit_cost * self._provider_max_attempts()

                probe_status, probe_res, probe_snap = await self._coordinator.reserve_daily_quota_probe(
                    reserve_hits=reserved_cost,
                    require_leader=require_leader,
                    allow_uncertainty_recovery=allow_uncertainty_recovery,
                    min_reserve=cfg.cricket_min_reserve_hits,
                    expected_lease=op_lease if require_leader else None,
                )
                if probe_status == "already_initialized":
                    self._mirror_shared_quota(probe_snap)
                    return True, 0, "Daily quota telemetry is already initialized."
                if probe_status != "ok" or probe_res is None:
                    self._apply_reservation_denial(probe_status, probe_snap)
                    if probe_status == "prev_day_in_flight":
                        return False, 0, "Previous UTC-day request is still in flight; waiting before initializing daily quota."
                    if probe_status == "probe_in_progress":
                        return False, 0, "Daily quota initialization is already in progress on another instance."
                    if probe_status == "probe_backoff":
                        rem = probe_snap.probe_retry_after_seconds if probe_snap else 0
                        return False, 0, f"Daily quota initialization is backing off ({rem}s remaining)."
                    if probe_status == "cooldown":
                        return False, 0, "Provider is currently cooling down after an error or rate limit."
                    return False, 0, f"Daily quota initialization skipped ({probe_status})."

                if require_leader and (leader_lost.is_set() or self._coordinator.lease != op_lease):
                    await self._release_reservation_shielded(probe_res, uncertain_hits=0)
                    return False, 0, "Lost leader lease before daily quota initialization."

                self._mirror_shared_quota(probe_snap)
                self._reserved_sync_hits += reserved_cost
                outbound_started = False
                uncertain_handled = False
                quota_recorded = False
                res: Any = None
                try:
                    bound_method, bound_args, bound_kwargs = self._bind_provider_call(
                        target_method,
                        settings=cfg,
                    )
                    if supports_single_attempt:
                        bound_kwargs["single_attempt"] = True
                    self._last_attempted_fetch_at = datetime.now(timezone.utc)
                    outbound_started = True
                    res = await bound_method(*bound_args, **bound_kwargs)
                    raw_unc = getattr(res, "uncertain_attempts", 0)
                    valid_unc = (
                        raw_unc
                        if isinstance(raw_unc, int) and not isinstance(raw_unc, bool) and raw_unc > 0
                        else 0
                    )
                    unc_if_missing = (
                        unit_cost * max(1, valid_unc)
                        if res.quota.hits_today is None
                        else 0
                    )
                    reconciled_snap = await self._coordinator.reconcile_and_release(
                        probe_res,
                        hits_today=res.quota.hits_today,
                        hits_limit=res.quota.hits_limit,
                        uncertain_hits_if_missing_today=unc_if_missing,
                        clear_probe_state=True,
                    )
                    self._mirror_shared_quota(reconciled_snap)
                    quota_recorded = True
                except asyncio.CancelledError:
                    if outbound_started and not uncertain_handled:
                        await self._release_reservation_shielded(probe_res, uncertain_hits=reserved_cost)
                        uncertain_handled = True
                    elif not outbound_started and not uncertain_handled:
                        await self._release_reservation_shielded(probe_res, uncertain_hits=0)
                        uncertain_handled = True
                    raise
                except CricketDataError as exc:
                    unc_attempts = getattr(exc, "uncertain_attempts", 0)
                    if isinstance(unc_attempts, bool) or not isinstance(unc_attempts, int):
                        unc_attempts = 0
                    if unc_attempts <= 0 and isinstance(exc, CricketDataTimeoutError):
                        unc_attempts = 1
                    rel_snap = await self._coordinator.release_reservation(
                        probe_res,
                        uncertain_hits=unit_cost * unc_attempts,
                    )
                    self._mirror_shared_quota(rel_snap)
                    uncertain_handled = True
                    self._handle_provider_error(exc)
                    if isinstance(exc, CricketDataRateLimitError):
                        cd_s = exc.retry_after_seconds or 3600.0
                        await self._coordinator.set_cooldown(cd_s, reason=exc.category)
                        await self._coordinator.extend_probe_backoff(cd_s, utc_day=probe_res.utc_day)
                    elif isinstance(exc, CricketDataAuthError):
                        await self._coordinator.set_cooldown(1800.0, reason=exc.category)
                        await self._coordinator.extend_probe_backoff(1800.0, utc_day=probe_res.utc_day)
                    return False, 0, exc.category
                except Exception:
                    if not uncertain_handled and not quota_recorded:
                        est_unc = 0
                        if outbound_started:
                            attempts_made = getattr(res, "attempts_made", 0) if res is not None else 0
                            if (
                                res is not None
                                and isinstance(attempts_made, int)
                                and not isinstance(attempts_made, bool)
                                and attempts_made > 0
                            ):
                                est_unc = unit_cost * attempts_made
                            else:
                                est_unc = reserved_cost
                        await self._release_reservation_shielded(probe_res, uncertain_hits=est_unc)
                        uncertain_handled = True
                    raise
                finally:
                    self._reserved_sync_hits = max(0, self._reserved_sync_hits - reserved_cost)

                if reconciled_snap is None or not reconciled_snap.telemetry_valid:
                    self._scheduler_state = "paused_quota"
                    self._error_category = "quota_telemetry_unavailable"
                    return (
                        False,
                        0,
                        "Provider response did not include valid daily quota telemetry; normal sync remains paused.",
                    )
                if allow_uncertainty_recovery and reconciled_snap.quota_uncertain:
                    self._scheduler_state = "paused_quota"
                    return (
                        False,
                        0,
                        "Authoritative telemetry did not clear quota uncertainty; normal sync remains paused.",
                    )

                self._upsert_matches(res.matches)
                if require_leader and (leader_lost.is_set() or self._coordinator.lease != op_lease):
                    return False, 0, "Lost leader lease during daily quota initialization."

                now = datetime.now(timezone.utc)
                self._last_live_sync_at = now
                self._last_completed_sync_at = now
                self._consecutive_errors = 0
                self._status = "healthy"
                self._error_category = None
                if op_lease is not None and not leader_lost.is_set() and self._coordinator.lease == op_lease:
                    self._update_next_live_schedule(cfg, reference_time=now)
                    sched_ok = await self._coordinator.update_schedule(
                        last_live_sync_at=self._last_live_sync_at,
                        last_completed_sync_at=self._last_completed_sync_at,
                        last_attempted_fetch_at=self._last_attempted_fetch_at,
                        update_next_live=True,
                        next_live_refresh_at=self._next_live_refresh_at,
                        scheduler_state=self._effective_scheduler_state(cfg)[0],
                        error_category="",
                        expected_lease=op_lease,
                    )
                    if sched_ok and not leader_lost.is_set() and self._coordinator.lease == op_lease:
                        persist_res = await self._run_persist_task_shielded(
                            self._persist_sync_snapshot_sync,
                            cfg,
                            fencing_token=op_lease.fencing_token,
                            task_name="persist-sync-snapshot-quota-probe",
                            busy_result=SyncServicePersistResult(status="db_error", matches_written=0),
                        )
                        self._record_persist_outcome(
                            persist_res.status,
                            operation="daily_quota_probe",
                            fencing_token=op_lease.fencing_token,
                        )
                return True, len(res.matches), "Daily quota telemetry initialized from provider."

    def _merge_shared_schedule(
        self,
        sched: SharedScheduleSnapshot | None,
        *,
        mirror_to_local: bool = True,
    ) -> None:
        if sched is None:
            return
        if (
            self._active_quota_key_scope is not None
            and sched.quota_key_scope != self._active_quota_key_scope
            and (not self._is_telemetry_quota_provider() or sched.quota_key_scope is not None)
        ):
            # Prevent CricketData's shared Redis schedule from polluting SportScore (and vice versa).
            return

        def _parse_iso(raw: str | None) -> datetime | None:
            if not raw or not isinstance(raw, str):
                return None
            try:
                return _ensure_utc_datetime(datetime.fromisoformat(raw.replace("Z", "+00:00")))
            except ValueError:
                return None

        def _keep_latest(cur: datetime | None, inc: datetime | None) -> datetime | None:
            c = _ensure_utc_datetime(cur)
            if inc is None:
                return c
            if c is None or inc > c:
                return inc
            return c

        parsed_live = _parse_iso(sched.last_live_sync_at)
        parsed_fixture = _parse_iso(sched.last_fixture_sync_at)
        parsed_completed = _parse_iso(sched.last_completed_sync_at)
        parsed_attempted = _parse_iso(sched.last_attempted_fetch_at)
        parsed_next_live = _parse_iso(sched.next_live_refresh_at)
        parsed_next_fixture = _parse_iso(sched.next_fixture_refresh_at)

        self._shared_last_live_sync_at = _keep_latest(self._shared_last_live_sync_at, parsed_live)
        self._shared_last_fixture_sync_at = _keep_latest(self._shared_last_fixture_sync_at, parsed_fixture)
        self._shared_last_completed_sync_at = _keep_latest(self._shared_last_completed_sync_at, parsed_completed)
        self._shared_last_attempted_fetch_at = _keep_latest(self._shared_last_attempted_fetch_at, parsed_attempted)
        if parsed_next_live is not None:
            self._shared_next_live_refresh_at = _keep_latest(self._shared_next_live_refresh_at, parsed_next_live)
        if parsed_next_fixture is not None:
            self._shared_next_fixture_refresh_at = _keep_latest(self._shared_next_fixture_refresh_at, parsed_next_fixture)

        if not mirror_to_local:
            return

        self._last_live_sync_at = _keep_latest(self._last_live_sync_at, parsed_live)
        self._last_fixture_sync_at = _keep_latest(self._last_fixture_sync_at, parsed_fixture)
        self._last_completed_sync_at = _keep_latest(self._last_completed_sync_at, parsed_completed)
        self._last_attempted_fetch_at = _keep_latest(self._last_attempted_fetch_at, parsed_attempted)
        if parsed_next_live is not None:
            self._next_live_refresh_at = _keep_latest(self._next_live_refresh_at, parsed_next_live)
        if parsed_next_fixture is not None:
            self._next_fixture_refresh_at = _keep_latest(self._next_fixture_refresh_at, parsed_next_fixture)
        if sched.error_category:
            self._error_category = sched.error_category

    async def _release_reservation_shielded(
        self,
        reservation: DistributedReservation,
        *,
        uncertain_hits: int,
    ) -> SharedQuotaSnapshot | None:
        try:
            snap = await asyncio.wait_for(
                asyncio.shield(
                    self._coordinator.release_reservation(
                        reservation,
                        uncertain_hits=uncertain_hits,
                    )
                ),
                timeout=2.0,
            )
            self._mirror_shared_quota(snap)
            return snap
        except BaseException:
            # If Redis cannot be reached during cancel/shutdown, TTL sweep converts it to uncertain_hits.
            return None

    def _apply_reservation_denial(
        self,
        reason: str,
        snap: SharedQuotaSnapshot | None,
    ) -> None:
        self._mirror_shared_quota(snap)
        if reason == "coordination_unavailable":
            self._coordination_unavailable = True
        elif reason == "not_leader":
            self._coordinator.clear_local_lease()
        elif reason == "cooldown":
            self._status = "rate_limited"
            self._scheduler_state = "paused_quota"
        elif reason in {"quota_telemetry_unavailable", "quota_reserve_reached"}:
            self._scheduler_state = "paused_quota"
        elif reason == "quota_exhausted":
            self._status = "rate_limited"
            self._scheduler_state = "paused_quota"

    def _refresh_skip_reason(self, cfg: Settings) -> str | None:
        if not self._is_configured(cfg):
            return "provider_not_configured"
        if not cfg.cricket_sync_enabled:
            return "sync_disabled"
        if self._coordination_unavailable or not self._cache.redis_manager.is_connected:
            return "coordination_unavailable"
        if self._is_scheduler_task_active() and not self._coordinator.is_leader:
            return "standby_not_leader"
        if self._is_telemetry_quota_provider():
            remaining = self._available_hits()
            if remaining is None:
                return "quota_telemetry_unavailable"
            if self._cache.is_quota_exhausted():
                return "quota_exhausted"
            if remaining < cfg.cricket_min_reserve_hits + self._live_reserved_cost():
                return "quota_reserve_reached"
        if self._cache.is_in_cooldown():
            return "provider_cooldown"
        if self._consecutive_errors > 0:
            return "backoff_after_error"
        if self._next_live_refresh_at is not None and datetime.now(timezone.utc) < self._next_live_refresh_at:
            return "awaiting_next_scheduled_interval"
        return None

    def get_diagnostics(self, settings: Settings | None = None) -> dict[str, Any]:
        """Return sanitized internal observability payload (never includes secrets)."""
        cfg = settings or get_settings()
        snap = self.get_status(cfg)
        now_utc = datetime.now(timezone.utc)
        cache_age: int | None = None
        if self._last_live_sync_at is not None:
            cache_age = max(0, int((now_utc - self._last_live_sync_at).total_seconds()))
        cooldown_rem = 0
        if self._last_manual_refresh_monotonic > 0:
            elapsed = time.monotonic() - self._last_manual_refresh_monotonic
            cooldown_rem = max(0, int(round(cfg.cricket_manual_refresh_cooldown_seconds - elapsed)))
        skip_reason = self._refresh_skip_reason(cfg)
        _db_state, diag_scheduler_state = self._effective_scheduler_state(cfg)
        active_matches: list[dict[str, Any]] = []
        with self._cache_lock:
            cached_matches = list(self._matches_by_id.values())
            quarantined_count = len(self._quarantined_by_id)
        active_provider = self._provider.provider_name
        active_provider_fresh_count = 0
        active_provider_stale_count = 0
        active_provider_unknown_count = 0
        inactive_provider_stale_count = 0
        inactive_provider_excluded_count = 0
        cached_matches.sort(key=lambda m: (0 if m.provider == active_provider else 1, m.id))
        for raw_m in cached_matches:
            fresh_m = self._apply_freshness(raw_m, settings=cfg, now=now_utc)
            if fresh_m.provider == active_provider:
                if fresh_m.is_stale:
                    active_provider_stale_count += 1
                elif fresh_m.freshness_status == "FRESH":
                    active_provider_fresh_count += 1
                elif fresh_m.freshness_status == "UNKNOWN":
                    active_provider_unknown_count += 1
            else:
                if fresh_m.is_stale:
                    inactive_provider_stale_count += 1
                if not is_publicly_visible_provider_match(
                    fresh_m,
                    active_provider=active_provider,
                    now=now_utc,
                ):
                    inactive_provider_excluded_count += 1
            if raw_m.provider != active_provider or raw_m.match_status != "live":
                continue
            latest_sc = _select_active_innings_score(fresh_m)
            sc_cached = fresh_m.id in self._scorecards_by_id
            live_prog = _match_progress_key(fresh_m)
            sc_prog = self._scorecard_progress_by_id.get(fresh_m.id)
            sc_behind = bool(sc_cached and sc_prog is not None and live_prog > sc_prog)
            active_matches.append(
                {
                    "match_id": fresh_m.id,
                    "name": fresh_m.name,
                    "tournament_name": fresh_m.tournament_name,
                    "provider_status": fresh_m.status_text or (fresh_m.raw_status.get("provider_ms") if isinstance(fresh_m.raw_status, dict) else None),
                    "normalized_status": fresh_m.match_status,
                    "innings_phase": _match_phase(fresh_m),
                    "freshness_status": fresh_m.freshness_status,
                    "is_stale": fresh_m.is_stale,
                    "data_age_seconds": fresh_m.data_age_seconds,
                    "last_successful_fetch_at": fresh_m.last_provider_fetch_at,
                    "provider_updated_at": fresh_m.provider_updated_at,
                    "last_attempted_fetch_at": self._last_attempted_fetch_at,
                    "last_known_innings": latest_sc.inning if latest_sc else None,
                    "last_known_overs": latest_sc.overs if latest_sc else None,
                    "scorecard_cached": sc_cached,
                    "scorecard_behind_live": sc_behind,
                    "refresh_skip_reason": skip_reason,
                }
            )
        local_last_live_sync_at, local_cache_age_seconds = self._compute_local_cache_freshness(
            cached_matches,
            active_provider=active_provider,
            now_utc=now_utc,
        )
        return {
            "provider": snap.provider,
            "is_configured": snap.is_configured,
            "connectivity": snap.status,
            "scheduler_state": diag_scheduler_state,
            "last_successful_fetch_at": snap.last_live_sync_at,
            "last_attempted_fetch_at": self._last_attempted_fetch_at,
            "next_scheduled_refresh_at": self._next_live_refresh_at,
            "local_last_live_sync_at": local_last_live_sync_at,
            "local_cache_age_seconds": local_cache_age_seconds,
            "shared_last_live_sync_at": self._shared_last_live_sync_at,
            "shared_last_attempted_fetch_at": self._shared_last_attempted_fetch_at,
            "shared_next_scheduled_refresh_at": self._shared_next_live_refresh_at,
            "standby_last_hydrated_at": self._standby_last_hydrated_at,
            "standby_hydration_status": self._standby_hydration_status,
            "standby_hydration_error": self._standby_hydration_error,
            "current_refresh_interval_seconds": self._current_refresh_interval_seconds,
            "fixture_refresh_interval_seconds": cfg.cricket_fixture_sync_interval_seconds,
            "live_match_count": snap.live_match_count,
            "stale_match_count": snap.stale_match_count,
            "active_provider_fresh_count": active_provider_fresh_count,
            "active_provider_stale_count": active_provider_stale_count,
            "active_provider_unknown_count": active_provider_unknown_count,
            "inactive_provider_stale_count": inactive_provider_stale_count,
            "inactive_provider_excluded_count": inactive_provider_excluded_count,
            "cached_match_count": snap.cached_match_count,
            "quarantined_match_count": quarantined_count,
            "cache_age_seconds": cache_age,
            "hits_today": snap.hits_today,
            "hits_limit": snap.hits_limit,
            "hits_remaining": self._remaining_hits(),
            "available_hits": self._available_hits(),
            "refresh_skip_reason": skip_reason,
            "manual_refresh_cooldown_remaining_seconds": cooldown_rem,
            "recent_errors": list(self._recent_errors[-10:]),
            "persistence_mode": snap.persistence_mode,
            "last_db_persist_status": self._last_db_persist_status,
            "redis_status": self._cache.redis_manager.status,
            "coordination_status": self._coordination_status(),
            "active_matches": active_matches[:50],
        }

    def is_scorecard_fetch_in_flight(self, match_id: str) -> bool:
        """Return True when a provider scorecard fetch is already running for this match."""
        return match_id in self._scorecards_in_flight

    def _coordination_status(self) -> Literal["connected", "reconnecting", "degraded", "unavailable"]:
        redis_status = self._cache.redis_manager.status
        if redis_status == "reconnecting":
            return "reconnecting"
        if redis_status == "degraded":
            return "degraded"
        if self._cache.redis_manager.is_connected:
            return "degraded" if self._coordination_unavailable else "connected"
        return "unavailable"

    def _manual_refresh_response(
        self,
        *,
        refreshed: bool,
        reason: str,
        matches_updated: int = 0,
        retry_after_seconds: int | None = None,
    ) -> dict[str, Any]:
        return {
            "refreshed": refreshed,
            "reason": reason,
            "matches_updated": matches_updated,
            "hits_today": self._cache.hits_today,
            "hits_limit": self._cache.hits_limit,
            "retry_after_seconds": retry_after_seconds,
        }

    async def manual_refresh_live(self, *, settings: Settings | None = None) -> dict[str, Any]:
        """Admin-invoked, leader-coordinated, rate-limited manual live refresh.

        Standby instances never consume provider quota or discard fetched data; shared
        cooldown, quota state, lease ownership, and fenced PostgreSQL persistence are
        enforced across all instances.
        """
        cfg = settings or get_settings()
        if not self._is_configured(cfg):
            return self._manual_refresh_response(
                refreshed=False,
                reason="Provider is not configured.",
            )
        if not cfg.cricket_sync_enabled:
            return self._manual_refresh_response(
                refreshed=False,
                reason="CricketData synchronization is currently paused (CRICKET_SYNC_ENABLED=false).",
            )
        # Fail fast without awaiting so concurrent same-instance manual refreshes never
        # share a temporary leader lease or release another request's lease.
        if self._manual_refresh_lock.locked():
            return self._manual_refresh_response(
                refreshed=False,
                reason="A manual refresh is already in progress on this instance.",
            )
        async with self._manual_refresh_lock:
            if not await self._coordinator.ensure_connected():
                self._coordination_unavailable = True
                return self._manual_refresh_response(
                    refreshed=False,
                    reason="Distributed coordination (Redis) is unavailable; manual refresh is paused.",
                )
            self._coordination_unavailable = False
            self._sync_quota_key_scope(cfg)
            if self._is_telemetry_quota_provider():
                await self._seed_shared_quota_from_local_if_same_day()
                shared_snap = await self._coordinator.read_quota()
                if shared_snap is None:
                    self._coordination_unavailable = True
                    return self._manual_refresh_response(
                        refreshed=False,
                        reason="Distributed quota state is unavailable; manual refresh is paused.",
                    )
                self._mirror_shared_quota(shared_snap)
                remaining = self._available_hits()
            else:
                shared_snap = None
                remaining = 1
            if self._is_telemetry_quota_provider() and remaining is None:
                if self._cache.is_in_cooldown():
                    return self._manual_refresh_response(
                        refreshed=False,
                        reason="Provider is currently cooling down after an error or rate limit.",
                        retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
                    )
                if shared_snap.probe_in_flight:
                    return self._manual_refresh_response(
                        refreshed=False,
                        reason="Daily quota initialization is already in progress on another instance.",
                        retry_after_seconds=shared_snap.probe_retry_after_seconds or None,
                    )
                if shared_snap.probe_retry_after_seconds > 0:
                    return self._manual_refresh_response(
                        refreshed=False,
                        reason=f"Daily quota initialization is backing off ({shared_snap.probe_retry_after_seconds}s remaining).",
                        retry_after_seconds=shared_snap.probe_retry_after_seconds,
                    )
                if self._sync_lock.locked():
                    return self._manual_refresh_response(
                        refreshed=False,
                        reason="A CricketData synchronization is already in progress.",
                    )
                return await self._run_leader_manual_probe_unlocked(
                    cfg,
                    allow_uncertainty_recovery=False,
                )

            needed_live = cfg.cricket_min_reserve_hits + self._live_reserved_cost()
            if remaining < needed_live:
                if (
                    shared_snap.quota_uncertain
                    and remaining >= cfg.cricket_min_reserve_hits + 1
                    and not self._cache.is_in_cooldown()
                    and not shared_snap.probe_in_flight
                    and shared_snap.probe_retry_after_seconds <= 0
                    and not self._sync_lock.locked()
                ):
                    return await self._run_leader_manual_probe_unlocked(
                        cfg,
                        allow_uncertainty_recovery=True,
                    )
                hold_note = (
                    f" (includes {self._cache.uncertain_hits} conservatively held hit(s) after timeout)"
                    if self._cache.quota_uncertain
                    else ""
                )
                return self._manual_refresh_response(
                    refreshed=False,
                    reason=f"Paused to preserve daily reserve quota ({remaining} hits remaining; requires {needed_live}){hold_note}.",
                )
            if self._cache.is_in_cooldown():
                return self._manual_refresh_response(
                    refreshed=False,
                    reason="Provider is currently cooling down after an error or rate limit.",
                    retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
                )
            if self._sync_lock.locked():
                return self._manual_refresh_response(
                    refreshed=False,
                    reason="A CricketData synchronization is already in progress.",
                )
            if self._last_manual_refresh_monotonic > 0:
                elapsed = time.monotonic() - self._last_manual_refresh_monotonic
                rem_cd = int(round(cfg.cricket_manual_refresh_cooldown_seconds - elapsed))
                if rem_cd > 0:
                    return self._manual_refresh_response(
                        refreshed=False,
                        reason=f"Manual refresh is rate-limited; try again in {rem_cd}s.",
                        retry_after_seconds=rem_cd,
                    )

            shared_cd = await self._coordinator.read_manual_refresh_cooldown_remaining_seconds()
            if shared_cd is None:
                self._coordination_unavailable = True
                return self._manual_refresh_response(
                    refreshed=False,
                    reason="Distributed manual-refresh cooldown is unavailable; manual refresh is paused.",
                )
            if shared_cd > 0:
                return self._manual_refresh_response(
                    refreshed=False,
                    reason=f"Manual refresh is rate-limited; try again in {shared_cd}s.",
                    retry_after_seconds=shared_cd,
                )

            lease_status, manual_lease = await self._coordinator.acquire_or_renew_leader()
            if lease_status == "unavailable" or (
                lease_status in {"acquired", "renewed"} and manual_lease is None
            ):
                self._coordination_unavailable = True
                return self._manual_refresh_response(
                    refreshed=False,
                    reason="Distributed coordination (Redis) is unavailable; manual refresh is paused.",
                )
            if lease_status == "busy" or manual_lease is None:
                return self._manual_refresh_response(
                    refreshed=False,
                    reason="Another instance currently holds sync leadership; standby manual refresh skipped to protect quota.",
                )

            acquired_for_manual = lease_status == "acquired"
            try:
                # Re-check sync lock after awaiting Redis leader acquisition so a scheduled
                # sync that just started does not cause the shared manual cooldown to be consumed.
                if self._sync_lock.locked():
                    return self._manual_refresh_response(
                        refreshed=False,
                        reason="A CricketData synchronization is already in progress.",
                    )

                claim_status, claim_rem = await self._coordinator.claim_manual_refresh_cooldown(
                    cfg.cricket_manual_refresh_cooldown_seconds
                )
                if claim_status == "unavailable":
                    self._coordination_unavailable = True
                    return self._manual_refresh_response(
                        refreshed=False,
                        reason="Distributed manual-refresh cooldown is unavailable; manual refresh is paused.",
                    )
                if claim_status == "busy":
                    return self._manual_refresh_response(
                        refreshed=False,
                        reason=f"Manual refresh is rate-limited; try again in {claim_rem}s.",
                        retry_after_seconds=claim_rem,
                    )

                self._last_manual_refresh_monotonic = time.monotonic()
                before_sync_at = self._last_live_sync_at
                before_attempt_at = self._last_attempted_fetch_at
                before_persist_seq = self._db_persist_seq
                updated = await self.sync_live(settings=cfg, require_leader=True)
                did_fetch = self._last_live_sync_at != before_sync_at
                did_attempt = self._last_attempted_fetch_at != before_attempt_at
                lease_kept = self._coordinator.lease == manual_lease
                persist_ran = self._db_persist_seq != before_persist_seq
                persist_status = self._last_db_persist_status

                if not lease_kept:
                    return self._manual_refresh_response(
                        refreshed=False,
                        reason="Lost leader lease during manual refresh; no data was persisted.",
                        retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
                    )
                if did_fetch and self._status == "healthy":
                    if not persist_ran:
                        return self._manual_refresh_response(
                            refreshed=False,
                            reason="Provider responded, but schedule coordination or database persistence did not complete.",
                            retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
                        )
                    if persist_status == "skipped_memory_mode":
                        return self._manual_refresh_response(
                            refreshed=True,
                            reason="Live cache refreshed from provider (memory mode; not persisted to database).",
                            matches_updated=updated,
                            retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
                        )
                    if persist_status != "committed":
                        return self._manual_refresh_response(
                            refreshed=False,
                            reason=f"Provider responded, but database persistence did not commit ({persist_status}).",
                            retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
                        )
                    return self._manual_refresh_response(
                        refreshed=True,
                        reason="Live cache refreshed from provider.",
                        matches_updated=updated,
                        retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
                    )
                if not cfg.cricket_sync_enabled:
                    reason = "CricketData synchronization is currently paused (CRICKET_SYNC_ENABLED=false)."
                elif did_attempt and self._error_category:
                    reason = self._error_category
                elif not did_fetch:
                    reason = "Refresh skipped to preserve quota or avoid a duplicate in-flight fetch."
                else:
                    reason = "Refresh failed."
                return self._manual_refresh_response(
                    refreshed=False,
                    reason=reason,
                    retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
                )
            finally:
                if acquired_for_manual and not self._is_scheduler_task_active():
                    await self._coordinator.release_leader(expected_lease=manual_lease)

    async def _run_leader_manual_probe(
        self,
        cfg: Settings,
        *,
        allow_uncertainty_recovery: bool,
    ) -> dict[str, Any]:
        if self._manual_refresh_lock.locked():
            return self._manual_refresh_response(
                refreshed=False,
                reason="A manual refresh is already in progress on this instance.",
            )
        async with self._manual_refresh_lock:
            return await self._run_leader_manual_probe_unlocked(
                cfg,
                allow_uncertainty_recovery=allow_uncertainty_recovery,
            )

    async def _run_leader_manual_probe_unlocked(
        self,
        cfg: Settings,
        *,
        allow_uncertainty_recovery: bool,
    ) -> dict[str, Any]:
        if self._sync_lock.locked():
            return self._manual_refresh_response(
                refreshed=False,
                reason="A CricketData synchronization is already in progress.",
            )
        lease_status, manual_lease = await self._coordinator.acquire_or_renew_leader()
        if lease_status == "unavailable" or (
            lease_status in {"acquired", "renewed"} and manual_lease is None
        ):
            self._coordination_unavailable = True
            return self._manual_refresh_response(
                refreshed=False,
                reason="Distributed coordination (Redis) is unavailable; quota initialization is paused.",
            )
        if lease_status == "busy" or manual_lease is None:
            return self._manual_refresh_response(
                refreshed=False,
                reason="Another instance currently holds sync leadership; standby manual refresh skipped to protect quota.",
            )

        acquired_for_manual = lease_status == "acquired"
        try:
            before_persist_seq = self._db_persist_seq
            initialized, updated, probe_reason = await self._attempt_daily_quota_probe(
                cfg,
                require_leader=True,
                allow_uncertainty_recovery=allow_uncertainty_recovery,
            )
            if self._coordinator.lease != manual_lease:
                return self._manual_refresh_response(
                    refreshed=False,
                    reason="Lost leader lease during daily quota initialization; no data was persisted.",
                    retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
                )
            did_init = (
                initialized
                and self._status == "healthy"
                and probe_reason == "Daily quota telemetry initialized from provider."
            )
            if did_init:
                if self._db_persist_seq == before_persist_seq:
                    return self._manual_refresh_response(
                        refreshed=False,
                        reason="Daily quota telemetry initialized, but schedule coordination or database persistence did not complete.",
                        retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
                    )
                persist_status = self._last_db_persist_status
                if persist_status == "skipped_memory_mode":
                    return self._manual_refresh_response(
                        refreshed=True,
                        reason="Daily quota telemetry initialized from provider (memory mode; not persisted to database).",
                        matches_updated=updated,
                        retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
                    )
                if persist_status != "committed":
                    return self._manual_refresh_response(
                        refreshed=False,
                        reason=f"Daily quota telemetry initialized, but database persistence did not commit ({persist_status}).",
                        retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
                    )
            return self._manual_refresh_response(
                refreshed=did_init,
                reason=probe_reason,
                matches_updated=updated if did_init else 0,
                retry_after_seconds=self._cache.remaining_cooldown_seconds() or None,
            )
        finally:
            if acquired_for_manual and not self._is_scheduler_task_active():
                await self._coordinator.release_leader(expected_lease=manual_lease)

    async def sync_live(
        self,
        *,
        settings: Settings | None = None,
        force: bool = False,
        require_leader: bool = True,
    ) -> int:
        """Synchronize live/ongoing matches with Redis leader fencing and atomic quota reservation."""
        cfg = settings or get_settings()
        if not self._is_configured(cfg):
            self._status = "not_configured"
            self._scheduler_state = "idle"
            return 0
        if not cfg.cricket_sync_enabled:
            logger.info("CricketData live sync skipped because CRICKET_SYNC_ENABLED=false.")
            return 0
        if not await self._coordinator.ensure_connected():
            self._coordination_unavailable = True
            return 0
        self._coordination_unavailable = False
        self._sync_quota_key_scope(cfg)
        if require_leader and not self._coordinator.is_leader:
            return 0

        entered_sync_at = self._last_live_sync_at
        async with self._sync_lock:
            if not self._is_configured(cfg):
                self._status = "not_configured"
                self._scheduler_state = "idle"
                return 0
            if not cfg.cricket_sync_enabled:
                logger.info("CricketData live sync skipped inside lock because CRICKET_SYNC_ENABLED=false.")
                return 0
            if not force and self._last_live_sync_at != entered_sync_at:
                return 0
            op_lease = self._coordinator.lease
            if require_leader:
                if op_lease is None or not await self._coordinator.renew_leader(expected_lease=op_lease):
                    return 0

            async with self._leader_renewal_guard(op_lease, operation="sync_live") as leader_lost:
                self._sync_quota_key_scope(cfg)
                telemetry_quota = self._is_telemetry_quota_provider()
                unit_cost = 1
                target_method, reserved_cost, use_single_attempt = self._live_target_method_and_cost()
                dist_reservation: DistributedReservation | None = None
                if telemetry_quota:
                    await self._seed_shared_quota_from_local_if_same_day()
                    res_status, dist_reservation, dist_snap = await self._coordinator.reserve_quota(
                        kind="live",
                        reserve_hits=reserved_cost,
                        min_reserve=cfg.cricket_min_reserve_hits,
                        require_leader=require_leader,
                        force=force,
                        expected_lease=op_lease if require_leader else None,
                    )
                    if res_status != "ok" or dist_reservation is None:
                        self._apply_reservation_denial(res_status, dist_snap)
                        return 0
                    if require_leader and (leader_lost.is_set() or self._coordinator.lease != op_lease):
                        await self._release_reservation_shielded(dist_reservation, uncertain_hits=0)
                        return 0
                    self._mirror_shared_quota(dist_snap)
                elif self._cache.is_in_cooldown():
                    return 0

                self._reserved_sync_hits += reserved_cost if telemetry_quota else 0
                outbound_started = False
                uncertain_handled = False
                quota_recorded = False
                res: Any = None
                try:
                    bound_method, bound_args, bound_kwargs = self._bind_provider_call(
                        target_method,
                        settings=cfg,
                    )
                    if use_single_attempt:
                        bound_kwargs["single_attempt"] = True
                    self._last_attempted_fetch_at = datetime.now(timezone.utc)
                    outbound_started = True
                    res = await bound_method(*bound_args, **bound_kwargs)
                    if dist_reservation is not None:
                        unc_if_missing = (
                            unit_cost * getattr(res, "uncertain_attempts", 0)
                            if res.quota.hits_today is None
                            and isinstance(getattr(res, "uncertain_attempts", 0), int)
                            and not isinstance(getattr(res, "uncertain_attempts", 0), bool)
                            and getattr(res, "uncertain_attempts", 0) > 0
                            else 0
                        )
                        reconciled_snap = await self._coordinator.reconcile_and_release(
                            dist_reservation,
                            hits_today=res.quota.hits_today,
                            hits_limit=res.quota.hits_limit,
                            uncertain_hits_if_missing_today=unc_if_missing,
                        )
                        self._mirror_shared_quota(reconciled_snap)
                    quota_recorded = True
                except asyncio.CancelledError:
                    if dist_reservation is not None:
                        if outbound_started and not uncertain_handled:
                            await self._release_reservation_shielded(
                                dist_reservation,
                                uncertain_hits=reserved_cost,
                            )
                            uncertain_handled = True
                        elif not outbound_started and not uncertain_handled:
                            await self._release_reservation_shielded(dist_reservation, uncertain_hits=0)
                            uncertain_handled = True
                    raise
                except CricketDataError as exc:
                    if dist_reservation is not None:
                        unc_attempts = getattr(exc, "uncertain_attempts", 0)
                        if isinstance(unc_attempts, bool) or not isinstance(unc_attempts, int):
                            unc_attempts = 0
                        if unc_attempts <= 0 and isinstance(exc, CricketDataTimeoutError):
                            unc_attempts = 1
                        rel_snap = await self._coordinator.release_reservation(
                            dist_reservation,
                            uncertain_hits=unit_cost * unc_attempts,
                        )
                        self._mirror_shared_quota(rel_snap)
                    uncertain_handled = True
                    self._handle_provider_error(exc)
                    if isinstance(exc, CricketDataRateLimitError):
                        await self._coordinator.set_cooldown(
                            exc.retry_after_seconds or 3600.0,
                            reason=exc.category,
                        )
                    elif isinstance(exc, CricketDataAuthError):
                        await self._coordinator.set_cooldown(1800.0, reason=exc.category)
                    if (
                        not isinstance(exc, CricketDataSyncDisabledError)
                        and op_lease is not None
                        and not leader_lost.is_set()
                        and self._coordinator.lease == op_lease
                    ):
                        self._update_next_live_schedule(cfg, reference_time=datetime.now(timezone.utc))
                        sched_ok = await self._coordinator.update_schedule(
                            last_attempted_fetch_at=self._last_attempted_fetch_at,
                            update_next_live=(self._next_live_refresh_at is not None),
                            next_live_refresh_at=self._next_live_refresh_at,
                            scheduler_state=self._effective_scheduler_state(cfg)[0],
                            error_category=self._error_category,
                            expected_lease=op_lease,
                        )
                        if sched_ok and not leader_lost.is_set() and self._coordinator.lease == op_lease:
                            persist_status = await self._run_persist_task_shielded(
                                self._persist_sync_state_only_sync,
                                cfg,
                                fencing_token=op_lease.fencing_token,
                                task_name="persist-sync-state-live-error",
                                busy_result="db_error",
                            )
                            self._record_persist_outcome(
                                persist_status,
                                operation="sync_live_error",
                                fencing_token=op_lease.fencing_token,
                            )
                    return 0
                except Exception:
                    if dist_reservation is not None and not uncertain_handled and not quota_recorded:
                        est_unc = 0
                        if outbound_started:
                            attempts_made = getattr(res, "attempts_made", 0) if res is not None else 0
                            if (
                                res is not None
                                and isinstance(attempts_made, int)
                                and not isinstance(attempts_made, bool)
                                and attempts_made > 0
                            ):
                                est_unc = unit_cost * attempts_made
                            else:
                                est_unc = reserved_cost
                        await self._release_reservation_shielded(
                            dist_reservation,
                            uncertain_hits=est_unc,
                        )
                        uncertain_handled = True
                    raise
                finally:
                    if telemetry_quota:
                        self._reserved_sync_hits = max(0, self._reserved_sync_hits - reserved_cost)

                prev_by_id = {m.id: self._matches_by_id.get(m.id) for m in res.matches}
                self._upsert_matches(res.matches)
                if require_leader and (leader_lost.is_set() or self._coordinator.lease != op_lease):
                    return 0

                now = datetime.now(timezone.utc)
                self._last_live_sync_at = now
                self._last_completed_sync_at = now
                self._consecutive_errors = 0
                self._status = "healthy"
                self._error_category = None
                if op_lease is not None and not leader_lost.is_set() and self._coordinator.lease == op_lease:
                    # Compute next_live_refresh_at BEFORE persisting so DB and diagnostics stay current.
                    self._update_next_live_schedule(cfg, reference_time=now)
                    sched_ok = await self._coordinator.update_schedule(
                        last_live_sync_at=self._last_live_sync_at,
                        last_completed_sync_at=self._last_completed_sync_at,
                        last_attempted_fetch_at=self._last_attempted_fetch_at,
                        update_next_live=True,
                        next_live_refresh_at=self._next_live_refresh_at,
                        scheduler_state=self._effective_scheduler_state(cfg)[0],
                        error_category="",
                        expected_lease=op_lease,
                    )
                    if sched_ok and not leader_lost.is_set() and self._coordinator.lease == op_lease:
                        persist_res = await self._run_persist_task_shielded(
                            self._persist_sync_snapshot_sync,
                            cfg,
                            fencing_token=op_lease.fencing_token,
                            task_name="persist-sync-snapshot-live",
                            busy_result=SyncServicePersistResult(status="db_error", matches_written=0),
                        )
                        self._record_persist_outcome(
                            persist_res.status,
                            operation="sync_live",
                            fencing_token=op_lease.fencing_token,
                        )
                        if persist_res.committed and not leader_lost.is_set() and self._coordinator.lease == op_lease:
                            await self._publish_external_updates_after_commit(
                                res.matches,
                                prev_by_id,
                                cfg,
                                expected_lease=op_lease,
                                leader_lost=leader_lost,
                            )
                return len(res.matches)

    async def sync_fixtures(
        self,
        *,
        settings: Settings | None = None,
        force: bool = False,
        require_leader: bool = True,
    ) -> int:
        """Synchronize upcoming and recent fixtures with Redis leader fencing and atomic quota reservation."""
        cfg = settings or get_settings()
        if not self._is_configured(cfg):
            self._status = "not_configured"
            return 0
        if not cfg.cricket_sync_enabled:
            logger.info("CricketData fixture sync skipped because CRICKET_SYNC_ENABLED=false.")
            return 0
        if not await self._coordinator.ensure_connected():
            self._coordination_unavailable = True
            return 0
        self._coordination_unavailable = False
        self._sync_quota_key_scope(cfg)
        if require_leader and not self._coordinator.is_leader:
            return 0

        entered_fixture_sync_at = self._last_fixture_sync_at
        async with self._sync_lock:
            if not self._is_configured(cfg):
                self._status = "not_configured"
                return 0
            if not cfg.cricket_sync_enabled:
                logger.info("CricketData fixture sync skipped inside lock because CRICKET_SYNC_ENABLED=false.")
                return 0
            if not force and self._last_fixture_sync_at != entered_fixture_sync_at:
                return 0
            op_lease = self._coordinator.lease
            if require_leader:
                if op_lease is None or not await self._coordinator.renew_leader(expected_lease=op_lease):
                    return 0

            async with self._leader_renewal_guard(op_lease, operation="sync_fixtures") as leader_lost:
                self._sync_quota_key_scope(cfg)
                telemetry_quota = self._is_telemetry_quota_provider()
                unit_cost = 1
                reserved_cost = unit_cost * self._provider_max_attempts()
                # Do not let automatic fixture sync consume the live-match reserve while games are live.
                effective_fixture_min_reserve = (
                    max(cfg.cricket_min_reserve_hits, _FIXTURE_LIVE_RESERVE_HITS)
                    if (not force and self.has_active_live_matches())
                    else cfg.cricket_min_reserve_hits
                )
                dist_reservation: DistributedReservation | None = None
                if telemetry_quota:
                    await self._seed_shared_quota_from_local_if_same_day()
                    res_status, dist_reservation, dist_snap = await self._coordinator.reserve_quota(
                        kind="fixture",
                        reserve_hits=reserved_cost,
                        min_reserve=effective_fixture_min_reserve,
                        require_leader=require_leader,
                        force=force,
                        expected_lease=op_lease if require_leader else None,
                    )
                    if res_status != "ok" or dist_reservation is None:
                        self._apply_reservation_denial(res_status, dist_snap)
                        return 0
                    if require_leader and (leader_lost.is_set() or self._coordinator.lease != op_lease):
                        await self._release_reservation_shielded(dist_reservation, uncertain_hits=0)
                        return 0
                    self._mirror_shared_quota(dist_snap)
                elif self._cache.is_in_cooldown():
                    return 0

                self._reserved_sync_hits += reserved_cost if telemetry_quota else 0
                outbound_started = False
                uncertain_handled = False
                quota_recorded = False
                res: Any = None
                try:
                    bound_method, bound_args, bound_kwargs = self._bind_provider_call(
                        self._provider.fetch_fixtures,
                        settings=cfg,
                    )
                    self._last_attempted_fetch_at = datetime.now(timezone.utc)
                    outbound_started = True
                    res = await bound_method(*bound_args, **bound_kwargs)
                    if dist_reservation is not None:
                        unc_if_missing = (
                            unit_cost * getattr(res, "uncertain_attempts", 0)
                            if res.quota.hits_today is None
                            and isinstance(getattr(res, "uncertain_attempts", 0), int)
                            and not isinstance(getattr(res, "uncertain_attempts", 0), bool)
                            and getattr(res, "uncertain_attempts", 0) > 0
                            else 0
                        )
                        reconciled_snap = await self._coordinator.reconcile_and_release(
                            dist_reservation,
                            hits_today=res.quota.hits_today,
                            hits_limit=res.quota.hits_limit,
                            uncertain_hits_if_missing_today=unc_if_missing,
                        )
                        self._mirror_shared_quota(reconciled_snap)
                    quota_recorded = True
                except asyncio.CancelledError:
                    if dist_reservation is not None:
                        if outbound_started and not uncertain_handled:
                            await self._release_reservation_shielded(
                                dist_reservation,
                                uncertain_hits=reserved_cost,
                            )
                            uncertain_handled = True
                        elif not outbound_started and not uncertain_handled:
                            await self._release_reservation_shielded(dist_reservation, uncertain_hits=0)
                            uncertain_handled = True
                    raise
                except CricketDataError as exc:
                    if dist_reservation is not None:
                        unc_attempts = getattr(exc, "uncertain_attempts", 0)
                        if isinstance(unc_attempts, bool) or not isinstance(unc_attempts, int):
                            unc_attempts = 0
                        if unc_attempts <= 0 and isinstance(exc, CricketDataTimeoutError):
                            unc_attempts = 1
                        rel_snap = await self._coordinator.release_reservation(
                            dist_reservation,
                            uncertain_hits=unit_cost * unc_attempts,
                        )
                        self._mirror_shared_quota(rel_snap)
                    uncertain_handled = True
                    self._handle_provider_error(exc)
                    if isinstance(exc, CricketDataRateLimitError):
                        await self._coordinator.set_cooldown(
                            exc.retry_after_seconds or 3600.0,
                            reason=exc.category,
                        )
                    elif isinstance(exc, CricketDataAuthError):
                        await self._coordinator.set_cooldown(1800.0, reason=exc.category)
                    if (
                        not isinstance(exc, CricketDataSyncDisabledError)
                        and op_lease is not None
                        and not leader_lost.is_set()
                        and self._coordinator.lease == op_lease
                    ):
                        sched_ok = await self._coordinator.update_schedule(
                            last_attempted_fetch_at=self._last_attempted_fetch_at,
                            scheduler_state=self._effective_scheduler_state(cfg)[0],
                            error_category=self._error_category,
                            expected_lease=op_lease,
                        )
                        if sched_ok and not leader_lost.is_set() and self._coordinator.lease == op_lease:
                            persist_status = await self._run_persist_task_shielded(
                                self._persist_sync_state_only_sync,
                                cfg,
                                fencing_token=op_lease.fencing_token,
                                task_name="persist-sync-state-fixtures-error",
                                busy_result="db_error",
                            )
                            self._record_persist_outcome(
                                persist_status,
                                operation="sync_fixtures_error",
                                fencing_token=op_lease.fencing_token,
                            )
                    return 0
                except Exception:
                    if dist_reservation is not None and not uncertain_handled and not quota_recorded:
                        est_unc = 0
                        if outbound_started:
                            attempts_made = getattr(res, "attempts_made", 0) if res is not None else 0
                            if (
                                res is not None
                                and isinstance(attempts_made, int)
                                and not isinstance(attempts_made, bool)
                                and attempts_made > 0
                            ):
                                est_unc = unit_cost * attempts_made
                            else:
                                est_unc = reserved_cost
                        await self._release_reservation_shielded(
                            dist_reservation,
                            uncertain_hits=est_unc,
                        )
                        uncertain_handled = True
                    raise
                finally:
                    if telemetry_quota:
                        self._reserved_sync_hits = max(0, self._reserved_sync_hits - reserved_cost)

                prev_by_id = {m.id: self._matches_by_id.get(m.id) for m in res.matches}
                self._upsert_matches(res.matches)
                if require_leader and (leader_lost.is_set() or self._coordinator.lease != op_lease):
                    return 0

                now = datetime.now(timezone.utc)
                self._consecutive_errors = 0
                self._last_fixture_sync_at = now
                self._last_completed_sync_at = now
                self._next_fixture_refresh_at = now + timedelta(seconds=cfg.cricket_fixture_sync_interval_seconds)
                self._status = "healthy"
                self._error_category = None
                if op_lease is not None and not leader_lost.is_set() and self._coordinator.lease == op_lease:
                    sched_ok = await self._coordinator.update_schedule(
                        last_fixture_sync_at=self._last_fixture_sync_at,
                        last_completed_sync_at=self._last_completed_sync_at,
                        last_attempted_fetch_at=self._last_attempted_fetch_at,
                        update_next_fixture=True,
                        next_fixture_refresh_at=self._next_fixture_refresh_at,
                        scheduler_state=self._effective_scheduler_state(cfg)[0],
                        error_category="",
                        expected_lease=op_lease,
                    )
                    if sched_ok and not leader_lost.is_set() and self._coordinator.lease == op_lease:
                        persist_res = await self._run_persist_task_shielded(
                            self._persist_sync_snapshot_sync,
                            cfg,
                            fencing_token=op_lease.fencing_token,
                            task_name="persist-sync-snapshot-fixtures",
                            busy_result=SyncServicePersistResult(status="db_error", matches_written=0),
                        )
                        self._record_persist_outcome(
                            persist_res.status,
                            operation="sync_fixtures",
                            fencing_token=op_lease.fencing_token,
                        )
                        if persist_res.committed and not leader_lost.is_set() and self._coordinator.lease == op_lease:
                            await self._publish_external_updates_after_commit(
                                res.matches,
                                prev_by_id,
                                cfg,
                                expected_lease=op_lease,
                                leader_lost=leader_lost,
                            )
                return len(res.matches)

    def query_matches(
        self,
        *,
        status: str | None = None,
        include_stale_live: bool = False,
        active_provider_only: bool = False,
        category: str | None = None,
        match_format: str | None = None,
        country: str | None = None,
        tournament: str | None = None,
        date_prefix: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 20,
        settings: Settings | None = None,
        now: datetime | None = None,
    ) -> tuple[list[ExternalMatch], int, list[str]]:
        """Filter, sort, and paginate normalized real matches honestly from cache."""
        cfg = settings or get_settings()
        ref_now = now or datetime.now(timezone.utc)
        active_provider = self._provider.provider_name
        all_items: list[ExternalMatch] = []
        with self._cache_lock:
            cached_matches = list(self._matches_by_id.values())
        for m in cached_matches:
            fresh = self._apply_freshness(m, settings=cfg, now=ref_now)
            allowed, _reason = validate_match_for_public_display(fresh)
            if not allowed:
                continue
            if active_provider_only and fresh.provider != active_provider:
                continue
            if not is_publicly_visible_provider_match(
                fresh,
                active_provider=active_provider,
                now=ref_now,
                include_stale_live=include_stale_live,
            ):
                continue
            all_items.append(fresh)
        # Non-destructively deduplicate proven cross-provider duplicates while preserving DB/detail rows.
        all_items = deduplicate_cross_provider_matches(
            all_items,
            preferred_provider=self._provider.provider_name,
        )
        # Compute series numbering across the full public cache before filtering/paginating.
        all_items = enrich_series_match_metadata(all_items)
        items = list(all_items)

        if status:
            norm_status = status.strip().lower()
            if norm_status in _LIVE_QUERY_STATUS_ALIASES:
                norm_status = "live"
            if norm_status == "live":
                if include_stale_live:
                    items = [
                        m for m in items
                        if m.match_status == "live" and m.status_confidence != "unverified"
                    ]
                else:
                    items = [m for m in items if is_eligible_live_match(m)]
            elif norm_status == "recent":
                items = [m for m in items if m.match_status in {"completed", "abandoned"}]
            elif norm_status == "scheduled":
                items = [m for m in items if m.match_status == "upcoming"]
            elif norm_status == "unverified":
                # Strict verified-only public policy: unverified/quarantined records are never returned.
                items = []
            elif norm_status != "all":
                items = [m for m in items if m.match_status == norm_status]

        if category and category.lower() != "all":
            cat = category.strip().lower()
            if cat in {"women", "womens", "women's"}:
                items = [m for m in items if m.is_womens]
            else:
                items = [m for m in items if m.category == cat]

        if match_format and match_format.lower() != "all":
            fmt = match_format.strip().upper()
            items = [m for m in items if m.match_format == fmt]

        if country:
            c_lower = country.strip().lower()
            items = [m for m in items if m.country and c_lower in m.country.lower()]

        if tournament:
            t_lower = tournament.strip().lower()
            items = [
                m for m in items
                if (m.tournament_name and t_lower in m.tournament_name.lower())
                or t_lower in m.name.lower()
            ]

        if date_prefix:
            d_pref = date_prefix.strip()
            items = [
                m for m in items
                if m.scheduled_at is not None and ist_date_iso(m.scheduled_at) == d_pref
            ]

        if date_from:
            df = date_from.strip()
            items = [
                m for m in items
                if m.scheduled_at is not None and ist_date_iso(m.scheduled_at) >= df
            ]

        if date_to:
            dt = date_to.strip()
            items = [
                m for m in items
                if m.scheduled_at is not None and ist_date_iso(m.scheduled_at) <= dt
            ]

        if q:
            normalized_q = " ".join(q.strip().lower().split())
            # Alias expansion for common franchise abbreviations (e.g. CSK -> chennai super kings).
            _query_aliases = {
                "csk": "chennai super kings",
                "mi": "mumbai indians",
                "rcb": "royal challengers bengaluru",
                "royal challengers bangalore": "royal challengers bengaluru",
                "kkr": "kolkata knight riders",
                "srh": "sunrisers hyderabad",
                "rr": "rajasthan royals",
                "dc": "delhi capitals",
                "delhi daredevils": "delhi capitals",
                "pbks": "punjab kings",
                "kxip": "punjab kings",
                "kings xi punjab": "punjab kings",
                "gt": "gujarat titans",
                "lsg": "lucknow super giants",
                "ipl": "indian premier league",
                "bbl": "big bash league",
            }
            _token_aliases = {
                "ind": "india",
                "sl": "sri lanka",
                "aus": "australia",
                "eng": "england",
                "sa": "south africa",
                "nz": "new zealand",
                "pak": "pakistan",
                "ban": "bangladesh",
                "wi": "west indies",
                "afg": "afghanistan",
                "zim": "zimbabwe",
                "ire": "ireland",
                "uae": "united arab emirates",
                "usa": "united states",
            }
            expanded_q = _query_aliases.get(normalized_q, normalized_q)
            raw_tokens = [tok for tok in re.split(r"[\s,;/]+", expanded_q) if tok]
            base_tokens = [tok for tok in raw_tokens if tok not in _SEARCH_STOP_WORDS] or raw_tokens
            # Expand per-token international codes so 'IND vs SL' / 'IND SL ODI' match seamlessly.
            tokens: list[str] = []
            for tok in base_tokens:
                mapped = _token_aliases.get(tok, tok)
                tokens.extend(mapped.split())
            if tokens:
                filtered: list[ExternalMatch] = []
                for m in items:
                    haystack = " ".join(
                        filter(
                            None,
                            [
                                m.name,
                                m.home_team.name,
                                m.home_team.short_name,
                                m.away_team.name,
                                m.away_team.short_name,
                                m.tournament_name,
                                m.match_format,
                                "list a" if m.match_format == "LIST_A" else None,
                                m.category,
                                m.venue,
                                m.country,
                                ist_date_iso(m.scheduled_at) if m.scheduled_at else None,
                                m.status_text,
                            ],
                        )
                    ).lower()
                    if all(tok in haystack for tok in tokens):
                        filtered.append(m)
                items = filtered

        # Collect distinct tournaments from all cached matches for filter chips.
        tournaments = sorted(
            {
                m.tournament_name
                for m in all_items
                if m.tournament_name
            }
        )[:12]

        def _sort_rank(m: ExternalMatch) -> int:
            if is_eligible_live_match(m):
                return 0
            if m.match_status == "upcoming":
                return 1
            if m.match_status in {"live", "postponed"}:
                return 2
            if m.match_status == "completed":
                return 3
            if m.match_status == "abandoned":
                return 4
            return 5

        items.sort(
            key=lambda m: (
                _sort_rank(m),
                (
                    -(m.scheduled_at.timestamp())
                    if m.match_status in {"completed", "abandoned"} and m.scheduled_at
                    else (m.scheduled_at.timestamp() if m.scheduled_at else float("inf"))
                ),
                m.id,
            )
        )

        total = len(items)
        start = max(0, (page - 1) * page_size)
        return items[start : start + page_size], total, tournaments

    def get_match(self, match_id: str, *, settings: Settings | None = None) -> ExternalMatch | None:
        with self._cache_lock:
            if match_id in self._quarantined_by_id:
                return None
            match = self._matches_by_id.get(match_id)
            if match is None:
                return None
            cached_peers = list(self._matches_by_id.values()) if match.tournament_name else []
        cfg = settings or get_settings()
        now_utc = datetime.now(timezone.utc)
        fresh = self._apply_freshness(match, settings=cfg, now=now_utc)
        allowed, _reason = validate_match_for_public_display(fresh)
        if not allowed:
            return None
        if fresh.tournament_name:
            series_key = normalize_series_name(fresh.tournament_name).lower()
            peers: list[ExternalMatch] = []
            for m in cached_peers:
                if not m.tournament_name:
                    continue
                if normalize_series_name(m.tournament_name).lower() != series_key:
                    continue
                peer_fresh = self._apply_freshness(m, settings=cfg, now=now_utc)
                peer_allowed, _ = validate_match_for_public_display(peer_fresh)
                if peer_allowed:
                    peers.append(peer_fresh)
            for enriched in enrich_series_match_metadata(peers):
                if enriched.id == fresh.id:
                    return enriched
        return replace(fresh, series_display_label=fresh.series_display_label or fresh.match_number_label)

    def is_scorecard_behind_live(self, match_id: str) -> bool:
        """Return True when cached global cricScore progress exceeds the cached scorecard snapshot."""
        with self._cache_lock:
            raw_match = self._matches_by_id.get(match_id)
        sc = self._scorecards_by_id.get(match_id)
        sc_prog = self._scorecard_progress_by_id.get(match_id)
        if raw_match is None or sc_prog is None or sc is None:
            return False
        live_prog = _match_progress_key(raw_match)
        if live_prog > sc_prog:
            return True
        if raw_match.match_status == "live" and live_prog == sc_prog:
            # Catch same-ball/same-run wickets only when every batting entry supplies dismissal text.
            sc_dismissed = _scorecard_dismissed_batters(sc)
            if sc_dismissed is not None:
                return _match_wickets_count(raw_match) > sc_dismissed
        return False

    def is_scorecard_ahead_of_live(self, match_id: str) -> bool:
        """Return True when a live scorecard snapshot reports innings progress ahead of match summary."""
        with self._cache_lock:
            raw_match = self._matches_by_id.get(match_id)
        sc = self._scorecards_by_id.get(match_id)
        if raw_match is None or sc is None:
            return False
        return _is_scorecard_ahead_of_match(sc, raw_match)

    def get_scorecard_refresh_status(
        self,
        match_id: str,
        *,
        settings: Settings | None = None,
    ) -> tuple[bool, datetime | None]:
        """Return (refresh_scheduled, next_refresh_at) without exposing quota counts."""
        cfg = settings or get_settings()
        if (
            not cfg.cricket_sync_enabled
            or not self._is_configured(cfg)
            or not self._is_scheduler_task_active()
            or not self._coordinator.is_leader
            or self._cache.is_in_cooldown()
            or self._cache.is_quota_exhausted()
            or (self._coordination_unavailable or not self._cache.redis_manager.is_connected)
        ):
            return False, None
        with self._cache_lock:
            if match_id in self._quarantined_by_id:
                return False, None
            match = self._matches_by_id.get(match_id)
        if match is None or match.match_status != "live" or not match.scores:
            return False, None
        if match_id in self._scorecards_by_id and not self.is_scorecard_behind_live(match_id):
            return False, None
        if self._is_telemetry_quota_provider():
            reserved_cost, _ = self._scorecard_reserved_cost(cfg)
            sc_required = max(
                reserved_cost,
                cfg.cricket_scorecard_min_remaining_hits,
                cfg.cricket_min_reserve_hits + reserved_cost,
            )
            live_auto_floor = max(sc_required, _AUTO_SCORECARD_LIVE_RESERVE_HITS + reserved_cost)
            remaining = self._available_hits()
            if remaining is None or remaining < live_auto_floor:
                return False, None
        now_utc = datetime.now(timezone.utc)
        now_mono = time.monotonic()
        per_match_delay = max(
            0.0,
            self._auto_scorecard_next_attempt_monotonic.get(match_id, 0.0) - now_mono,
        )
        global_delay = max(0.0, self._auto_scorecard_global_next_monotonic - now_mono)
        delay_sec = max(per_match_delay, global_delay)
        if delay_sec > 0:
            return True, now_utc + timedelta(seconds=delay_sec)
        sched_next = _ensure_utc_datetime(self._next_live_refresh_at)
        return True, (sched_next if sched_next and sched_next > now_utc else now_utc)

    def _check_scorecard_quota_guard(
        self,
        cfg: Settings,
        *,
        min_remaining_hits_override: int | None = None,
    ) -> None:
        """Prevent expensive uncached scorecard calls (10 hits) from exhausting daily quota."""
        if not self._is_telemetry_quota_provider():
            return
        if min_remaining_hits_override is not None and (
            isinstance(min_remaining_hits_override, bool)
            or not isinstance(min_remaining_hits_override, int)
            or min_remaining_hits_override < 0
        ):
            raise CricketDataQuotaGuardError(
                "Scorecard fetch paused because minimum remaining hit threshold is invalid."
            )
        remaining = self._available_hits()
        if remaining is None:
            raise CricketDataQuotaGuardError(
                "Scorecard fetch paused because daily quota telemetry is unavailable or invalid."
            )
        reserved_cost, _use_single_attempt = self._scorecard_reserved_cost(cfg)
        required = max(
            reserved_cost,
            cfg.cricket_scorecard_min_remaining_hits,
            cfg.cricket_min_reserve_hits + reserved_cost,
        )
        if min_remaining_hits_override is not None:
            required = max(required, min_remaining_hits_override)
        if remaining < required:
            hold_note = (
                f" (includes {self._cache.uncertain_hits} conservatively held hit(s) after timeout)"
                if self._cache.quota_uncertain
                else ""
            )
            raise CricketDataQuotaGuardError(
                f"Scorecard fetch paused to protect free-tier quota ({remaining} hits remaining){hold_note}."
            )

    async def get_scorecard(
        self,
        match_id: str,
        *,
        settings: Settings | None = None,
        allow_provider_fetch: bool = False,
        min_remaining_hits_override: int | None = None,
        required_leader_lease: LeaderLease | None = None,
    ) -> ExternalMatchScorecard | None:
        """Return cached/persisted scorecard; provider fetches require explicit opt-in.

        Public requests MUST leave allow_provider_fetch=False so cache misses never spend
        CricketData quota. Even when allow_provider_fetch=True, CRICKET_SYNC_ENABLED=false,
        cooldowns, quota exhaustion, reserve limits, and single-flight locks fail closed.
        """
        with self._cache_lock:
            if match_id in self._quarantined_by_id:
                return None
        if ":" in match_id:
            provider_prefix, provider_match_id = match_id.split(":", 1)
            if provider_prefix != self._provider.provider_name:
                return None
        else:
            provider_match_id = match_id

        match = self.get_match(match_id, settings=settings)
        if match is None and self._db_persistence_state == "degraded":
            # Cold degraded startup may leave _matches_by_id empty; attempt bounded
            # read-only DB recovery before returning an unknown-match result.
            recovered = await asyncio.to_thread(
                self._maybe_recover_database_persistence_sync,
                settings,
            )
            if recovered:
                with self._cache_lock:
                    if match_id in self._quarantined_by_id:
                        return None
                match = self.get_match(match_id, settings=settings)
        if match is None:
            # Never burn 10-hit scorecard quota on unknown, unverified, or quarantined match IDs.
            return None

        live_prog = _match_progress_key(match)
        existing_sc = self._scorecards_by_id.get(match_id)
        existing_prog = self._scorecard_progress_by_id.get(match_id)
        # Restore scorecard from PostgreSQL at zero API cost if memory cache missed after restart.
        if existing_sc is None and (
            self._db_persistence_enabled or self._db_persistence_state == "degraded"
        ):
            db_hit = await asyncio.to_thread(self._load_scorecard_from_db_sync, match_id)
            if db_hit is not None:
                db_sc, db_prog_raw = db_hit
                db_prog = _reconcile_restored_scorecard_progress(db_sc, db_prog_raw)
                self._scorecards_by_id[match_id] = db_sc
                if db_prog is not None:
                    self._scorecard_progress_by_id[match_id] = db_prog
                existing_sc = db_sc
                existing_prog = db_prog

        # Secure-by-default cache-only path for ordinary public reads.
        if not allow_provider_fetch:
            return existing_sc

        # Never spend scorecard quota on pre-match fixtures without scores.
        if match.match_status in {"upcoming", "postponed"} and not match.scores:
            return ExternalMatchScorecard(
                match_id=match_id,
                provider=self._provider.provider_name,
                provider_match_id=provider_match_id,
                innings=(),
                toss_info=match.toss_info,
                result_summary=match.result_summary,
                winner=match.winner,
            )

        # Zero-cost reuse: keep serving the populated scorecard if terminal OR if cricScore
        # shows no newer runs/wickets/overs since that scorecard was fetched.
        if existing_sc is not None:
            if match.match_status in {"completed", "abandoned"}:
                return existing_sc
            if existing_prog is not None and live_prog <= existing_prog:
                return existing_sc

        live_ttl = self._scorecard_live_ttl_seconds()
        ttl = 86400 if (match and match.match_status in {"completed", "abandoned"}) else live_ttl
        cache_key, empty_key = self._scorecard_cache_keys(provider_match_id)
        cached = await self._cache.get_json(cache_key)
        if cached is not None and existing_sc is not None:
            return existing_sc

        # Longer negative-cache (30m) avoids burning quota every 5m on matches without provider scorecards.
        if await self._cache.get_json(empty_key) is not None and existing_sc is None:
            return ExternalMatchScorecard(
                match_id=match_id,
                provider=self._provider.provider_name,
                provider_match_id=provider_match_id,
                innings=(),
                toss_info=match.toss_info,
                result_summary=match.result_summary,
                winner=match.winner,
            )

        cfg = settings or get_settings()
        if not self._is_configured(cfg):
            return self._scorecards_by_id.get(match_id)

        if not cfg.cricket_sync_enabled:
            if existing_sc is not None:
                return existing_sc
            raise CricketDataSyncDisabledError(
                "CricketData synchronization is currently paused (CRICKET_SYNC_ENABLED=false)."
            )

        # Always preserve and serve an already-populated scorecard if quota/cooldown
        # blocks a refresh — never turn a cached individual scorecard into HTTP 429!
        if self._cache.is_in_cooldown():
            return self._scorecards_by_id.get(match_id)
        if self._cache.is_quota_exhausted():
            existing_sc = self._scorecards_by_id.get(match_id)
            if existing_sc is not None:
                return existing_sc
            raise CricketDataQuotaGuardError(
                "Scorecard fetch paused because daily CricketData quota is exhausted."
            )

        try:
            self._check_scorecard_quota_guard(
                cfg,
                min_remaining_hits_override=min_remaining_hits_override,
            )
        except CricketDataQuotaGuardError:
            existing_sc = self._scorecards_by_id.get(match_id)
            if existing_sc is not None:
                return existing_sc
            raise

        match_lock = self._scorecard_locks.setdefault(match_id, asyncio.Lock())
        async with match_lock:
            with self._cache_lock:
                if match_id in self._quarantined_by_id:
                    return None
            # Re-read match metadata, cache, and DB inside single-flight lock so concurrent requests hit provider once.
            cur_match = self.get_match(match_id, settings=settings)
            if cur_match is None:
                return self._scorecards_by_id.get(match_id)
            cur_live_prog = _match_progress_key(cur_match)
            cur_ttl = 86400 if cur_match.match_status in {"completed", "abandoned"} else live_ttl

            cur_sc = self._scorecards_by_id.get(match_id)
            cur_prog = self._scorecard_progress_by_id.get(match_id)
            if cur_sc is None and (
                self._db_persistence_enabled or self._db_persistence_state == "degraded"
            ):
                db_hit = await asyncio.to_thread(self._load_scorecard_from_db_sync, match_id)
                if db_hit is not None:
                    db_sc, db_prog_raw = db_hit
                    db_prog = _reconcile_restored_scorecard_progress(db_sc, db_prog_raw)
                    self._scorecards_by_id[match_id] = db_sc
                    if db_prog is not None:
                        self._scorecard_progress_by_id[match_id] = db_prog
                    cur_sc = db_sc
                    cur_prog = db_prog

            if cur_sc is not None:
                if cur_match.match_status in {"completed", "abandoned"}:
                    return cur_sc
                if cur_prog is not None and cur_live_prog <= cur_prog:
                    return cur_sc

            cached = await self._cache.get_json(cache_key)
            if cached is not None and cur_sc is not None:
                return cur_sc
            if await self._cache.get_json(empty_key) is not None and cur_sc is None:
                return ExternalMatchScorecard(
                    match_id=match_id,
                    provider=self._provider.provider_name,
                    provider_match_id=provider_match_id,
                    innings=(),
                    toss_info=cur_match.toss_info,
                    result_summary=cur_match.result_summary,
                    winner=cur_match.winner,
                )

            cfg = settings or get_settings()
            if not self._is_configured(cfg):
                return cur_sc
            if not cfg.cricket_sync_enabled:
                if cur_sc is not None:
                    return cur_sc
                raise CricketDataSyncDisabledError(
                    "CricketData synchronization is currently paused (CRICKET_SYNC_ENABLED=false)."
                )
            if self._cache.is_in_cooldown():
                return cur_sc
            if self._cache.is_quota_exhausted():
                if cur_sc is not None:
                    return cur_sc
                raise CricketDataQuotaGuardError(
                    "Scorecard fetch paused because daily CricketData quota is exhausted."
                )

            if (
                required_leader_lease is not None
                and self._coordinator.lease != required_leader_lease
            ):
                if cur_sc is not None:
                    return cur_sc
                raise CricketDataCoordinationError(
                    "Leader lease ownership was lost before automatic scorecard fetch."
                )

            # Require Redis connectivity before allocating a durable DB token (avoids unnecessary gaps).
            if not await self._coordinator.ensure_connected():
                self._coordination_unavailable = True
                if cur_sc is not None:
                    return cur_sc
                raise CricketDataCoordinationError(
                    "Distributed coordination (Redis) is unavailable; uncached scorecard fetch is paused."
                )
            self._coordination_unavailable = False

            # Mandatory ordering: allocate the durable PostgreSQL fencing token BEFORE acquiring
            # the Redis per-match lock so a delayed request can never obtain a newer token after
            # a newer lock holder has already started work.
            fence_status, scorecard_fence = await asyncio.to_thread(
                self._allocate_scorecard_fence_sync,
                match_id,
                settings=cfg,
            )
            if fence_status == "schema_missing":
                if cur_sc is not None:
                    return cur_sc
                raise CricketDataPersistenceError(
                    "Scorecard persistence requires migration 0013 (scorecard_fence column or sequence missing)."
                )
            if fence_status == "db_error":
                if cur_sc is not None:
                    return cur_sc
                raise CricketDataPersistenceError(
                    "Database is unavailable; unable to allocate durable scorecard fencing token."
                )

            scorecard_lock: ScorecardLockLease | None = (
                await self._coordinator.acquire_scorecard_lock(
                    match_id,
                    fencing_token=scorecard_fence,
                )
            )
            if scorecard_lock is None:
                # Abandon the allocated token cleanly; sequence gaps are expected and safe.
                if cur_sc is None and (
                    self._db_persistence_enabled or self._db_persistence_state == "degraded"
                ):
                    db_hit = await asyncio.to_thread(self._load_scorecard_from_db_sync, match_id)
                    if db_hit is not None:
                        db_sc, db_prog_raw = db_hit
                        db_prog = _reconcile_restored_scorecard_progress(db_sc, db_prog_raw)
                        self._scorecards_by_id[match_id] = db_sc
                        if db_prog is not None:
                            self._scorecard_progress_by_id[match_id] = db_prog
                        return db_sc
                if cur_sc is not None:
                    return cur_sc
                raise CricketDataCoordinationError(
                    "Scorecard fetch is already in progress on another instance or Redis lock is unavailable."
                )
            lock_token = scorecard_lock.lock_token

            dist_reservation: DistributedReservation | None = None
            unit_cost = cfg.cricket_scorecard_hit_cost
            reserved_cost, use_single_attempt = self._scorecard_reserved_cost(cfg)
            sc_required = max(
                reserved_cost,
                cfg.cricket_scorecard_min_remaining_hits,
                cfg.cricket_min_reserve_hits + reserved_cost,
            )
            effective_sc_required = (
                max(sc_required, min_remaining_hits_override)
                if min_remaining_hits_override is not None
                else sc_required
            )
            outbound_started = False
            uncertain_handled = False
            quota_recorded = False
            res: Any = None
            persist_task: asyncio.Task[ScorecardPersistOutcome] | None = None
            lock_lost = False
            renew_stop = asyncio.Event()

            async def _renew_scorecard_lock_loop() -> None:
                nonlocal lock_lost
                max_renewals = 12  # Bounded renewal window (~6 min cap); never runs indefinitely.
                renewals = 0
                while not renew_stop.is_set() and renewals < max_renewals:
                    try:
                        await asyncio.wait_for(
                            renew_stop.wait(),
                            timeout=float(SCORECARD_LOCK_RENEW_INTERVAL_SECONDS),
                        )
                        return
                    except asyncio.TimeoutError:
                        pass
                    if renew_stop.is_set():
                        return
                    ok = await self._coordinator.renew_scorecard_lock(match_id, lock_token)
                    renewals += 1
                    if not ok:
                        lock_lost = True
                        logger.warning(
                            "Scorecard distributed lock ownership lost or renewal failed for '%s'.",
                            match_id,
                        )
                        return
                if not renew_stop.is_set():
                    lock_lost = True
                    logger.warning(
                        "Scorecard distributed lock reached renewal cap for '%s'; ownership no longer assured.",
                        match_id,
                    )

            renew_task = asyncio.create_task(
                _renew_scorecard_lock_loop(),
                name=f"renew-scorecard-lock-{match_id}",
            )
            try:
                # Post-lock DB check (M-521a): distinguish DB outage from an absent row, and verify
                # the allocated token is still strictly newer than the committed DB scorecard_fence
                # before reserving quota or calling CricketData.
                if fence_status == "ok":
                    state_status, db_state = await asyncio.to_thread(
                        self._load_scorecard_state_from_db_sync,
                        match_id,
                        settings=cfg,
                    )
                    if state_status == "schema_missing":
                        if cur_sc is not None:
                            return cur_sc
                        raise CricketDataPersistenceError(
                            "Scorecard persistence requires migration 0013 (scorecard_fence column or sequence missing)."
                        )
                    if state_status == "db_error":
                        if cur_sc is not None:
                            return cur_sc
                        raise CricketDataPersistenceError(
                            "Database is unavailable; aborting scorecard fetch before calling provider."
                        )
                    if state_status == "ok" and db_state is not None:
                        if (
                            db_state.scorecard_fence is not None
                            and db_state.scorecard_fence >= scorecard_fence
                        ):
                            logger.warning(
                                "Aborting scorecard fetch for '%s': allocated token (%d) <= committed DB fence (%d).",
                                match_id,
                                scorecard_fence,
                                db_state.scorecard_fence,
                            )
                            if db_state.scorecard is not None:
                                auth_sc = db_state.scorecard
                                auth_prog = _reconcile_restored_scorecard_progress(
                                    auth_sc,
                                    db_state.progress,
                                )
                                cur_dt = _ensure_utc_datetime(cur_sc.fetched_at) if cur_sc else None
                                auth_dt = _ensure_utc_datetime(auth_sc.fetched_at)
                                prog_ok = auth_prog is None or cur_prog is None or auth_prog >= cur_prog
                                time_ok = auth_dt is None or cur_dt is None or auth_dt >= cur_dt
                                if cur_sc is None or (prog_ok and time_ok):
                                    self._scorecards_by_id[match_id] = auth_sc
                                    if auth_prog is not None and (cur_prog is None or auth_prog >= cur_prog):
                                        self._scorecard_progress_by_id[match_id] = auth_prog
                                return self._scorecards_by_id.get(match_id) or auth_sc
                            if cur_sc is not None:
                                return cur_sc
                            raise CricketDataCoordinationError(
                                "Allocated scorecard fencing token is superseded by committed database state."
                            )
                        if db_state.scorecard is not None:
                            db_sc = db_state.scorecard
                            db_prog = _reconcile_restored_scorecard_progress(
                                db_sc,
                                db_state.progress,
                            )
                            if cur_sc is None:
                                self._scorecards_by_id[match_id] = db_sc
                                if db_prog is not None:
                                    self._scorecard_progress_by_id[match_id] = db_prog
                                return db_sc
                            if db_prog is not None and (
                                cur_match.match_status in {"completed", "abandoned"}
                                or cur_live_prog <= db_prog
                            ):
                                auth_dt = _ensure_utc_datetime(db_sc.fetched_at)
                                cur_dt = _ensure_utc_datetime(cur_sc.fetched_at)
                                prog_ok = cur_prog is None or db_prog >= cur_prog
                                time_ok = auth_dt is None or cur_dt is None or auth_dt >= cur_dt
                                if prog_ok and time_ok:
                                    self._scorecards_by_id[match_id] = db_sc
                                    self._scorecard_progress_by_id[match_id] = db_prog
                                return self._scorecards_by_id.get(match_id) or db_sc

                self._sync_quota_key_scope(cfg)
                telemetry_quota = self._is_telemetry_quota_provider()
                dist_reservation = None
                if telemetry_quota:
                    await self._seed_shared_quota_from_local_if_same_day()
                    res_status, dist_reservation, dist_snap = await self._coordinator.reserve_quota(
                        kind="scorecard",
                        reserve_hits=reserved_cost,
                        min_reserve=cfg.cricket_min_reserve_hits,
                        scorecard_required=effective_sc_required,
                        require_leader=(required_leader_lease is not None),
                        expected_lease=required_leader_lease,
                    )
                    if res_status != "ok" or dist_reservation is None:
                        self._apply_reservation_denial(res_status, dist_snap)
                        if cur_sc is not None:
                            return cur_sc
                        if res_status == "not_leader":
                            raise CricketDataCoordinationError(
                                "Leader lease ownership was lost before automatic scorecard quota reservation."
                            )
                        if res_status == "coordination_unavailable":
                            raise CricketDataCoordinationError(
                                "Distributed coordination (Redis) is unavailable; uncached scorecard fetch is paused."
                            )
                        if res_status == "cooldown":
                            return None
                        if res_status == "quota_telemetry_unavailable":
                            raise CricketDataQuotaGuardError(
                                "Scorecard fetch paused because daily quota telemetry is unavailable or invalid."
                            )
                        if res_status == "quota_exhausted":
                            raise CricketDataQuotaGuardError(
                                "Scorecard fetch paused because daily CricketData quota is exhausted."
                            )
                        raise CricketDataQuotaGuardError(
                            "Scorecard fetch paused to protect free-tier quota."
                        )
                    self._mirror_shared_quota(dist_snap)
                elif self._cache.is_in_cooldown():
                    return cur_sc

                self._reserved_scorecard_hits += reserved_cost if telemetry_quota else 0
                self._scorecards_in_flight.add(match_id)
                try:
                    bound_method, bound_args, bound_kwargs = self._bind_provider_call(
                        self._provider.fetch_match_scorecard,
                        provider_match_id,
                        settings=cfg,
                    )
                    if use_single_attempt:
                        bound_kwargs["single_attempt"] = True
                    outbound_started = True
                    res = await bound_method(*bound_args, **bound_kwargs)
                    if dist_reservation is not None:
                        unc_if_missing = (
                            unit_cost * getattr(res, "uncertain_attempts", 0)
                            if res.quota.hits_today is None
                            and isinstance(getattr(res, "uncertain_attempts", 0), int)
                            and not isinstance(getattr(res, "uncertain_attempts", 0), bool)
                            and getattr(res, "uncertain_attempts", 0) > 0
                            else 0
                        )
                        reconciled_snap = await self._coordinator.reconcile_and_release(
                            dist_reservation,
                            hits_today=res.quota.hits_today,
                            hits_limit=res.quota.hits_limit,
                            uncertain_hits_if_missing_today=unc_if_missing,
                        )
                        self._mirror_shared_quota(reconciled_snap)
                    quota_recorded = True
                except asyncio.CancelledError:
                    if dist_reservation is not None:
                        if outbound_started and not uncertain_handled:
                            await self._release_reservation_shielded(
                                dist_reservation,
                                uncertain_hits=reserved_cost,
                            )
                            uncertain_handled = True
                        elif not outbound_started and not uncertain_handled:
                            await self._release_reservation_shielded(dist_reservation, uncertain_hits=0)
                            uncertain_handled = True
                    raise
                except CricketDataNotFoundError as exc:
                    if dist_reservation is not None:
                        unc_attempts = getattr(exc, "uncertain_attempts", 0)
                        if isinstance(unc_attempts, bool) or not isinstance(unc_attempts, int):
                            unc_attempts = 0
                        rel_snap = await self._coordinator.release_reservation(
                            dist_reservation,
                            uncertain_hits=unit_cost * unc_attempts,
                        )
                        self._mirror_shared_quota(rel_snap)
                    uncertain_handled = True
                    # Negative-cache unavailable scorecards without degrading live-score health or backoff.
                    not_found_live_ttl = (
                        _AUTO_SCORECARD_NOT_FOUND_LIVE_TTL_SECONDS
                        if self._is_telemetry_quota_provider()
                        else _SPORTSCORE_SCORECARD_NOT_FOUND_LIVE_TTL_SECONDS
                    )
                    empty_ttl = (
                        _AUTO_SCORECARD_NOT_FOUND_TERMINAL_TTL_SECONDS
                        if cur_match.match_status in {"completed", "abandoned"}
                        else not_found_live_ttl
                    )
                    await self._cache.set_json(empty_key, {"empty": True}, ttl_seconds=empty_ttl)
                    self._auto_scorecard_next_attempt_monotonic[match_id] = (
                        time.monotonic() + float(empty_ttl)
                    )
                    await self._cache.set_json(
                        self._auto_scorecard_retry_cache_key(provider_match_id),
                        {"retry": True},
                        ttl_seconds=empty_ttl,
                    )
                    logger.info(
                        "Scorecard not found on provider for '%s'; negative-cached for %ds.",
                        match_id,
                        empty_ttl,
                    )
                    return self._scorecards_by_id.get(match_id)
                except CricketDataError as exc:
                    if dist_reservation is not None:
                        unc_attempts = getattr(exc, "uncertain_attempts", 0)
                        if isinstance(unc_attempts, bool) or not isinstance(unc_attempts, int):
                            unc_attempts = 0
                        if unc_attempts <= 0 and isinstance(exc, CricketDataTimeoutError):
                            unc_attempts = 1
                        rel_snap = await self._coordinator.release_reservation(
                            dist_reservation,
                            uncertain_hits=unit_cost * unc_attempts,
                        )
                        self._mirror_shared_quota(rel_snap)
                    uncertain_handled = True
                    self._handle_provider_error(exc)
                    if isinstance(exc, CricketDataRateLimitError):
                        await self._coordinator.set_cooldown(
                            exc.retry_after_seconds or 3600.0,
                            reason=exc.category,
                        )
                    elif isinstance(exc, CricketDataAuthError):
                        await self._coordinator.set_cooldown(1800.0, reason=exc.category)
                    return self._scorecards_by_id.get(match_id)
                except Exception:
                    if dist_reservation is not None and not uncertain_handled and not quota_recorded:
                        est_unc = 0
                        if outbound_started:
                            attempts_made = getattr(res, "attempts_made", 0) if res is not None else 0
                            if (
                                res is not None
                                and isinstance(attempts_made, int)
                                and not isinstance(attempts_made, bool)
                                and attempts_made > 0
                            ):
                                est_unc = unit_cost * attempts_made
                            else:
                                est_unc = reserved_cost
                        await self._release_reservation_shielded(
                            dist_reservation,
                            uncertain_hits=est_unc,
                        )
                        uncertain_handled = True
                    raise
                finally:
                    if telemetry_quota:
                        self._reserved_scorecard_hits = max(0, self._reserved_scorecard_hits - reserved_cost)

                # Quota reservation is already settled above; failures or cancellation below
                # must never reconcile or release the reservation a second time.
                if lock_lost:
                    logger.warning(
                        "Aborting scorecard write for '%s' after distributed lock loss; "
                        "quota accounting already settled.",
                        match_id,
                    )
                    existing_local = self._scorecards_by_id.get(match_id)
                    if existing_local is not None:
                        return existing_local
                    raise CricketDataCoordinationError(
                        "Distributed scorecard lock ownership was lost before persistence completed."
                    )

                # Defer _upsert_matches([res.match]) until persistence succeeds and lock ownership holds
                # so failed, rejected, or lock-lost fetches never publish uncommitted match data or dirty entries.
                has_rows = any(inn.batting or inn.bowling for inn in res.scorecard.innings)
                if has_rows and res.scorecard.match_id == match_id:
                    progress_key = _scorecard_progress_key(res.scorecard, res.match or cur_match)
                    cur_sc_pre = self._scorecards_by_id.get(match_id)
                    cur_prog_pre = self._scorecard_progress_by_id.get(match_id)
                    new_sc_dt = _ensure_utc_datetime(res.scorecard.fetched_at)
                    cur_sc_dt = _ensure_utc_datetime(cur_sc_pre.fetched_at) if cur_sc_pre is not None else None
                    new_prov_dt = _ensure_utc_datetime(res.match.provider_updated_at) if res.match is not None else None
                    cur_prov_dt = _ensure_utc_datetime(cur_match.provider_updated_at)
                    new_inns = _scorecard_populated_innings_count(res.scorecard)
                    cur_inns = _scorecard_populated_innings_count(cur_sc_pre) if cur_sc_pre is not None else 0
                    new_bowl_balls = _scorecard_bowling_balls(res.scorecard) or 0
                    cur_bowl_balls = (_scorecard_bowling_balls(cur_sc_pre) or 0) if cur_sc_pre is not None else 0
                    new_dismissed = _scorecard_dismissed_batters(res.scorecard)
                    cur_dismissed = _scorecard_dismissed_batters(cur_sc_pre) if cur_sc_pre is not None else None
                    prov_strictly_newer = (
                        new_prov_dt is not None
                        and cur_prov_dt is not None
                        and new_prov_dt > cur_prov_dt
                    )
                    sc_dt_strictly_newer = (
                        new_sc_dt is not None
                        and cur_sc_dt is not None
                        and new_sc_dt > cur_sc_dt
                    )
                    dismissal_regressed = (
                        new_dismissed is not None
                        and cur_dismissed is not None
                        and new_dismissed < cur_dismissed
                        and not prov_strictly_newer
                        and not sc_dt_strictly_newer
                    )
                    if cur_sc_pre is not None and (
                        new_inns < cur_inns
                        or (cur_prog_pre is not None and progress_key < cur_prog_pre)
                        or (new_sc_dt is not None and cur_sc_dt is not None and new_sc_dt < cur_sc_dt)
                        or (
                            cur_prog_pre is not None
                            and progress_key == cur_prog_pre
                            and (
                                (cur_bowl_balls > 0 and new_bowl_balls < cur_bowl_balls)
                                or dismissal_regressed
                            )
                        )
                        or (
                            cur_prog_pre is not None
                            and progress_key <= cur_prog_pre
                            and new_prov_dt is not None
                            and cur_prov_dt is not None
                            and new_prov_dt < cur_prov_dt
                        )
                    ):
                        logger.info(
                            "Skipping regressive scorecard response for '%s' (new=%s, current=%s).",
                            match_id,
                            progress_key,
                            cur_prog_pre,
                        )
                        return cur_sc_pre
                    if (
                        self._db_persistence_state != "memory_mode"
                        and not await self._wait_for_db_persist_lock()
                    ):
                        logger.warning(
                            "Skipped external scorecard DB persist for '%s': _db_persist_lock remained busy for %.1fs.",
                            match_id,
                            _DB_PERSIST_LOCK_WAIT_SECONDS,
                        )
                        persist_outcome = ScorecardPersistOutcome(status="failed")
                    else:
                        # Re-check lock_lost immediately after waiting so persist_task is never spawned
                        # once distributed lock ownership has already been lost.
                        if lock_lost:
                            logger.warning(
                                "Aborting scorecard persist spawn for '%s' after lock loss during lock wait; "
                                "quota accounting already settled.",
                                match_id,
                            )
                            existing_local = self._scorecards_by_id.get(match_id)
                            if existing_local is not None:
                                return existing_local
                            raise CricketDataCoordinationError(
                                "Distributed scorecard lock ownership was lost before persistence started."
                            )
                        persist_task = asyncio.create_task(
                            asyncio.to_thread(
                                self._persist_scorecard_sync,
                                res.match or cur_match,
                                res.scorecard,
                                progress_key,
                                scorecard_fence=scorecard_fence,
                                settings=cfg,
                            ),
                            name=f"persist-scorecard-{match_id}",
                        )
                        self._active_persist_tasks.add(persist_task)
                        try:
                            persist_outcome = await asyncio.shield(persist_task)
                        except asyncio.CancelledError:
                            # Cancelling asyncio.to_thread does not stop its DB worker thread.
                            # Keep lock renewal and _scorecards_in_flight active while waiting.
                            while not persist_task.done():
                                if lock_lost:
                                    break
                                try:
                                    await asyncio.wait_for(asyncio.shield(persist_task), timeout=5.0)
                                except asyncio.TimeoutError:
                                    continue
                                except asyncio.CancelledError:
                                    if lock_lost:
                                        break
                                    continue
                                except BaseException:
                                    break
                            if persist_task.done() and not persist_task.cancelled():
                                try:
                                    exc = persist_task.exception()
                                except BaseException as err:
                                    logger.warning(
                                        "Scorecard persist worker for '%s' exception inspection failed (%s).",
                                        match_id,
                                        type(err).__name__,
                                    )
                                else:
                                    if exc is not None:
                                        logger.warning(
                                            "Scorecard persist worker for '%s' ended with unexpected %s during cancel drain.",
                                            match_id,
                                            type(exc).__name__,
                                        )
                            raise

                    persist_status = persist_outcome.status
                    if persist_status == "schema_missing":
                        raise CricketDataPersistenceError(
                            "Scorecard persistence requires migration 0013 (scorecard_fence column or sequence missing)."
                        )
                    if persist_status == "failed":
                        # Do not write a Redis completed-cache marker or overwrite an older
                        # valid scorecard when PostgreSQL persistence did not commit.
                        raise CricketDataPersistenceError(
                            "Scorecard was fetched from provider but failed to persist to database."
                        )

                    if persist_status == "stale_skipped":
                        # Never overwrite memory cache, match cache, or Redis completion marker with
                        # a scorecard rejected by PostgreSQL's scorecard_fence guard.
                        auth_sc = persist_outcome.authoritative_scorecard
                        auth_prog = (
                            _reconcile_restored_scorecard_progress(
                                auth_sc,
                                persist_outcome.authoritative_progress,
                            )
                            if auth_sc is not None
                            else persist_outcome.authoritative_progress
                        )
                        if auth_sc is not None:
                            auth_match = persist_outcome.authoritative_match
                            if auth_match is not None and auth_match.id == match_id:
                                with self._cache_lock:
                                    self._upsert_matches_unlocked(
                                        [auth_match],
                                        track_dirty=False,
                                        prefer_newer_timestamps=True,
                                    )
                            cur_sc = self._scorecards_by_id.get(match_id)
                            cur_prog = self._scorecard_progress_by_id.get(match_id)
                            auth_dt = _ensure_utc_datetime(auth_sc.fetched_at)
                            cur_dt = _ensure_utc_datetime(cur_sc.fetched_at) if cur_sc else None
                            prog_ok = auth_prog is None or cur_prog is None or auth_prog >= cur_prog
                            time_ok = auth_dt is None or cur_dt is None or auth_dt >= cur_dt
                            if cur_sc is None or (prog_ok and time_ok):
                                self._scorecards_by_id[match_id] = auth_sc
                                if auth_prog is not None and (cur_prog is None or auth_prog >= cur_prog):
                                    self._scorecard_progress_by_id[match_id] = auth_prog
                            return self._scorecards_by_id.get(match_id) or auth_sc
                        existing_local = self._scorecards_by_id.get(match_id)
                        if existing_local is not None:
                            return existing_local
                        raise CricketDataPersistenceError(
                            "Fetched scorecard was rejected by database fencing and authoritative scorecard could not be loaded."
                        )

                    if lock_lost:
                        logger.warning(
                            "Skipped scorecard/match cache and Redis update for '%s' after lock loss during persistence.",
                            match_id,
                        )
                        existing_local = self._scorecards_by_id.get(match_id)
                        if existing_local is not None:
                            return existing_local
                        raise CricketDataCoordinationError(
                            "Distributed scorecard lock ownership was lost during persistence."
                        )

                    if res.match is not None:
                        self._upsert_matches([res.match])
                    self._status = "healthy"
                    self._error_category = None

                    cur_sc = self._scorecards_by_id.get(match_id)
                    cur_prog = self._scorecard_progress_by_id.get(match_id)
                    new_dt = _ensure_utc_datetime(res.scorecard.fetched_at)
                    cur_dt = _ensure_utc_datetime(cur_sc.fetched_at) if cur_sc else None
                    prog_ok = cur_prog is None or progress_key >= cur_prog
                    time_ok = new_dt is None or cur_dt is None or new_dt >= cur_dt
                    if cur_sc is None or (prog_ok and time_ok):
                        self._scorecards_by_id[match_id] = res.scorecard
                        if cur_prog is None or progress_key >= cur_prog:
                            self._scorecard_progress_by_id[match_id] = progress_key
                    if persist_status == "persisted":
                        # Publish Redis completed-cache marker only after fenced DB commit succeeded.
                        await self._cache.set_json(cache_key, {"cached": True}, ttl_seconds=cur_ttl)
                    return self._scorecards_by_id.get(match_id) or res.scorecard

                if lock_lost:
                    logger.warning(
                        "Aborting empty scorecard cache write for '%s' after distributed lock loss.",
                        match_id,
                    )
                    existing_local = self._scorecards_by_id.get(match_id)
                    if existing_local is not None:
                        return existing_local
                    raise CricketDataCoordinationError(
                        "Distributed scorecard lock ownership was lost before cache update."
                    )

                if res.match is not None:
                    self._upsert_matches([res.match])
                self._status = "healthy"
                self._error_category = None

                # Never overwrite an already-populated scorecard.
                # Negative-cache empty terminal scorecards for 24h; keep live matches at 30m.
                if match_id in self._scorecards_by_id:
                    return self._scorecards_by_id[match_id]
                final_status = (res.match or cur_match).match_status
                empty_live_ttl = (
                    _AUTO_SCORECARD_LIVE_EMPTY_TTL_SECONDS
                    if self._is_telemetry_quota_provider()
                    else _SPORTSCORE_SCORECARD_LIVE_EMPTY_TTL_SECONDS
                )
                empty_ttl = (
                    _AUTO_SCORECARD_TERMINAL_EMPTY_TTL_SECONDS
                    if final_status in {"completed", "abandoned"}
                    else empty_live_ttl
                )
                await self._cache.set_json(empty_key, {"empty": True}, ttl_seconds=empty_ttl)
                return res.scorecard
            finally:
                persist_still_running = persist_task is not None and not persist_task.done()
                if persist_still_running:
                    # Keep local in-flight marker active until the worker thread actually exits,
                    # and consume any terminal exception so asyncio never logs it as unhandled.
                    def _on_persist_done(done_task: asyncio.Task[ScorecardPersistOutcome]) -> None:
                        self._active_persist_tasks.discard(done_task)
                        self._scorecards_in_flight.discard(match_id)
                        if not done_task.cancelled():
                            try:
                                exc = done_task.exception()
                            except BaseException as err:
                                logger.warning(
                                    "Scorecard persist worker for '%s' exception inspection failed (%s).",
                                    match_id,
                                    type(err).__name__,
                                )
                            else:
                                if exc is not None:
                                    logger.warning(
                                        "Scorecard persist worker for '%s' ended with unexpected %s.",
                                        match_id,
                                        type(exc).__name__,
                                    )

                    persist_task.add_done_callback(_on_persist_done)
                else:
                    if persist_task is not None:
                        self._active_persist_tasks.discard(persist_task)
                    self._scorecards_in_flight.discard(match_id)

                renew_stop.set()
                if not renew_task.done():
                    renew_task.cancel()
                try:
                    await asyncio.wait_for(asyncio.shield(renew_task), timeout=2.0)
                except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                    pass

                # Never prematurely delete the Redis lock while the persistence thread is still active;
                # let TTL expire naturally in that case. Otherwise use owner-checked Lua release.
                if not persist_still_running:
                    try:
                        await asyncio.wait_for(
                            asyncio.shield(
                                self._coordinator.release_scorecard_lock(match_id, lock_token)
                            ),
                            timeout=2.0,
                        )
                    except BaseException:
                        pass

    async def start(self, settings: Settings | None = None) -> None:
        """Start the single background sync loop when enabled and configured."""
        cfg = settings or get_settings()
        async with self._start_lock:
            if not cfg.cricket_sync_enabled:
                self._scheduler_state = "stopped"
                self._next_live_refresh_at = None
                self._current_refresh_interval_seconds = None
                if not self._is_configured(cfg):
                    self._status = "not_configured"
                return
            if not self._is_configured(cfg):
                self._status = "not_configured"
                self._scheduler_state = "idle"
                self._next_live_refresh_at = None
                self._current_refresh_interval_seconds = None
                return
            if self._task is not None and not self._task.done():
                return
            self._stop_event = asyncio.Event()
            self._task = asyncio.create_task(self._run_loop(cfg), name="krikbuzz-cricket-data-sync")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        self._scheduler_state = "stopped"
        self._next_live_refresh_at = None
        self._next_fixture_refresh_at = None
        self._current_refresh_interval_seconds = None
        self._stop_event.set()
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=8.0)
            except asyncio.CancelledError:
                pass
            except asyncio.TimeoutError:
                logger.warning("Timed out waiting for CricketData sync loop shutdown.")
        pending_persist = [t for t in list(self._active_persist_tasks) if not t.done()]
        if pending_persist:
            _done, still_pending = await asyncio.wait(pending_persist, timeout=6.0)
            if still_pending:
                logger.warning(
                    "Timed out draining %d in-flight persistence task(s) during shutdown.",
                    len(still_pending),
                )
        await self._coordinator.release_leader()

    def _update_next_live_schedule(
        self,
        cfg: Settings,
        *,
        reference_time: datetime | None = None,
    ) -> int | None:
        """Compute and store the next live refresh timestamp and interval atomically."""
        if not cfg.cricket_sync_enabled:
            self._current_refresh_interval_seconds = None
            self._scheduler_state = "stopped"
            self._next_live_refresh_at = None
            return None
        interval = self.compute_next_live_interval_seconds(cfg)
        self._current_refresh_interval_seconds = interval
        if interval is None:
            self._scheduler_state = "paused_quota"
            self._next_live_refresh_at = None
            return None
        effective_delay = float(interval)
        if self._cache.is_in_cooldown():
            effective_delay = max(effective_delay, float(self._cache.remaining_cooldown_seconds()))
        now_ref = _ensure_utc_datetime(reference_time) or datetime.now(timezone.utc)
        self._scheduler_state = (
            "backing_off"
            if self._consecutive_errors > 0 or self._cache.is_in_cooldown()
            else "running"
        )
        self._next_live_refresh_at = now_ref + timedelta(seconds=effective_delay)
        return int(round(effective_delay))

    def _deadline_from_next_refresh(self, loop_now: float) -> float | None:
        next_live_at = _ensure_utc_datetime(self._next_live_refresh_at)
        if next_live_at is None:
            return None
        remaining = (next_live_at - datetime.now(timezone.utc)).total_seconds()
        return loop_now + max(0.0, remaining)

    def _schedule_next_live(self, cfg: Settings, loop_now: float) -> float | None:
        effective_delay = self._update_next_live_schedule(cfg, reference_time=datetime.now(timezone.utc))
        if effective_delay is None:
            return None
        return loop_now + float(effective_delay)

    def _compute_startup_delays(
        self,
        cfg: Settings,
        now_utc: datetime,
    ) -> tuple[float | None, float]:
        """Compute controlled, non-burst startup delays using persisted state, intervals & quota.

        Never triggers immediate provider HTTP requests purely because the backend restarted.
        Staggers overdue live (60s) and overdue fixture (120s) refreshes independently.
        """
        ref_now = _ensure_utc_datetime(now_utc) or datetime.now(timezone.utc)
        last_live_at = _ensure_utc_datetime(self._last_live_sync_at)
        persisted_next_at = _ensure_utc_datetime(self._next_live_refresh_at)
        last_fixture_at = _ensure_utc_datetime(self._last_fixture_sync_at)

        live_interval = self.compute_next_live_interval_seconds(cfg)
        if live_interval is None:
            self._current_refresh_interval_seconds = None
            self._scheduler_state = "paused_quota"
            self._next_live_refresh_at = None
            live_delay: float | None = None
        else:
            candidates: list[float] = []
            if last_live_at is not None:
                from_last = (
                    last_live_at + timedelta(seconds=live_interval) - ref_now
                ).total_seconds()
                # Bound future-skewed persisted timestamps so live refreshes cannot stall indefinitely.
                candidates.append(min(from_last, float(live_interval)))
            if persisted_next_at is not None:
                from_persisted_next = (persisted_next_at - ref_now).total_seconds()
                candidates.append(min(from_persisted_next, float(live_interval)))

            best_remaining = max(candidates) if candidates else -1.0
            if best_remaining <= 0.0:
                # Overdue or never synced: controlled grace delay instead of immediate boot request.
                live_delay = min(_STARTUP_OVERDUE_LIVE_DELAY_SECONDS, float(live_interval))
            else:
                live_delay = max(_STARTUP_MIN_DELAY_SECONDS, best_remaining)

            if self._cache.is_in_cooldown():
                live_delay = max(live_delay, float(self._cache.remaining_cooldown_seconds()))

            self._current_refresh_interval_seconds = live_interval
            self._scheduler_state = (
                "backing_off"
                if self._consecutive_errors > 0 or self._cache.is_in_cooldown()
                else "running"
            )
            self._next_live_refresh_at = ref_now + timedelta(seconds=live_delay)

        available = self._available_hits()
        if self._is_telemetry_quota_provider() and (
            available is None or available < cfg.cricket_min_reserve_hits + self._provider_max_attempts()
        ):
            fixture_delay = _FIXTURE_RETRY_DELAY_SECONDS
        elif last_fixture_at is None:
            fixture_delay = _STARTUP_OVERDUE_FIXTURE_DELAY_SECONDS
        else:
            fx_interval = float(cfg.cricket_fixture_sync_interval_seconds)
            fx_candidates: list[float] = [
                min(
                    (last_fixture_at + timedelta(seconds=fx_interval) - ref_now).total_seconds(),
                    fx_interval,
                )
            ]
            persisted_fx_next = _ensure_utc_datetime(self._next_fixture_refresh_at)
            if persisted_fx_next is not None:
                fx_candidates.append(min((persisted_fx_next - ref_now).total_seconds(), fx_interval))
            capped_fx_remaining = max(fx_candidates)
            if capped_fx_remaining <= 0.0:
                fixture_delay = _STARTUP_OVERDUE_FIXTURE_DELAY_SECONDS
            else:
                fixture_delay = max(_STARTUP_MIN_DELAY_SECONDS, capped_fx_remaining)

        return live_delay, fixture_delay

    async def _run_loop(self, cfg: Settings) -> None:
        next_live: float | None = None
        next_fixture: float | None = None
        schedule_initialized = False
        init_retry_attempts = 0
        next_schedule_init_retry = 0.0
        try:
            while not self._stop_event.is_set():
                loop = asyncio.get_running_loop()
                now_utc = datetime.now(timezone.utc)

                if (
                    self._db_persistence_state == "degraded"
                    and time.monotonic() >= self._next_db_restore_monotonic
                ):
                    async with self._leader_renewal_guard(
                        self._coordinator.lease,
                        operation="db_recovery",
                    ):
                        await asyncio.to_thread(self._maybe_recover_database_persistence_sync, cfg)

                if not await self._coordinator.ensure_connected():
                    if not self._coordination_unavailable:
                        self._error_category = "coordination_unavailable"
                        self._recent_errors.append(
                            {
                                "at": datetime.now(timezone.utc).isoformat(),
                                "category": "coordination_unavailable",
                                "message": "Distributed coordination (Redis) unavailable; pausing outbound sync until reconnect.",
                            }
                        )
                        if len(self._recent_errors) > 20:
                            self._recent_errors = self._recent_errors[-20:]
                    self._coordination_unavailable = True
                    self._coordinator.clear_local_lease()
                    schedule_initialized = False
                    init_retry_attempts = 0
                    next_schedule_init_retry = 0.0
                    next_live = None
                    next_fixture = None
                    self._next_live_refresh_at = None
                    self._current_refresh_interval_seconds = None
                else:
                    if self._coordination_unavailable and self._error_category == "coordination_unavailable":
                        self._error_category = None
                    self._coordination_unavailable = False
                    lease_status, active_lease = await self._coordinator.acquire_or_renew_leader()
                    if lease_status == "unavailable" or (lease_status in {"acquired", "renewed"} and active_lease is None):
                        self._coordination_unavailable = True
                        schedule_initialized = False
                        init_retry_attempts = 0
                        next_schedule_init_retry = 0.0
                        next_live = None
                        next_fixture = None
                        self._next_live_refresh_at = None
                        self._current_refresh_interval_seconds = None
                    elif lease_status == "busy" or active_lease is None:
                        # Standby instance: serve cached data only, mirror shared schedule separately
                        # without claiming local freshness, and periodically hydrate read-only from
                        # PostgreSQL so matches & scorecards stay current with the active leader.
                        schedule_initialized = False
                        init_retry_attempts = 0
                        next_schedule_init_retry = 0.0
                        next_live = None
                        next_fixture = None
                        self._current_refresh_interval_seconds = None
                        if self._is_telemetry_quota_provider():
                            self._mirror_shared_quota(await self._coordinator.read_quota())
                        shared_sched = await self._coordinator.read_schedule()
                        self._merge_shared_schedule(shared_sched, mirror_to_local=False)
                        if self._should_refresh_standby_db(shared_sched=shared_sched, cfg=cfg):
                            await asyncio.to_thread(self._refresh_standby_from_database_sync, cfg)
                    else:
                        # Valid leader: seed quota only if today's Redis key is absent, then mirror shared state.
                        if not schedule_initialized:
                            if loop.time() >= next_schedule_init_retry:
                                async with self._leader_renewal_guard(active_lease, operation="schedule_init") as init_lost:
                                    active_scope = await self._reconcile_quota_scope_on_init(cfg)
                                    live_delay, fixture_delay = self._compute_startup_delays(cfg, now_utc)
                                    candidate_next_live = (
                                        loop.time() + live_delay if live_delay is not None else None
                                    )
                                    candidate_next_fixture = loop.time() + fixture_delay
                                    self._next_fixture_refresh_at = now_utc + timedelta(seconds=fixture_delay)
                                    if init_lost.is_set() or self._coordinator.lease != active_lease:
                                        schedule_initialized = False
                                        init_retry_attempts = 0
                                        next_schedule_init_retry = 0.0
                                        next_live = None
                                        next_fixture = None
                                    else:
                                        sched_ok = await self._coordinator.update_schedule(
                                            last_live_sync_at=self._last_live_sync_at,
                                            last_fixture_sync_at=self._last_fixture_sync_at,
                                            last_completed_sync_at=self._last_completed_sync_at,
                                            last_attempted_fetch_at=self._last_attempted_fetch_at,
                                            update_next_live=True,
                                            next_live_refresh_at=self._next_live_refresh_at,
                                            update_next_fixture=True,
                                            next_fixture_refresh_at=self._next_fixture_refresh_at,
                                            scheduler_state=self._effective_scheduler_state(cfg)[0],
                                            error_category=self._error_category or "",
                                            update_quota_key_scope=(active_scope is not None),
                                            quota_key_scope=active_scope,
                                            expected_lease=active_lease,
                                        )
                                        if not sched_ok:
                                            schedule_initialized = False
                                            next_live = None
                                            next_fixture = None
                                            if not self._coordinator.is_leader or init_lost.is_set():
                                                init_retry_attempts = 0
                                                next_schedule_init_retry = 0.0
                                            else:
                                                init_retry_attempts += 1
                                                retry_delay = min(
                                                    _DB_RECOVERY_BASE_DELAY_SECONDS * (2 ** min(init_retry_attempts - 1, 4)),
                                                    _DB_RECOVERY_MAX_DELAY_SECONDS,
                                                )
                                                next_schedule_init_retry = loop.time() + retry_delay
                                                logger.warning(
                                                    "Schedule initialization Redis update failed; retrying in %.0fs.",
                                                    retry_delay,
                                                )
                                        elif init_lost.is_set() or self._coordinator.lease != active_lease:
                                            schedule_initialized = False
                                            init_retry_attempts = 0
                                            next_schedule_init_retry = 0.0
                                            next_live = None
                                            next_fixture = None
                                        else:
                                            persist_status = await self._run_persist_task_shielded(
                                                self._persist_sync_state_only_sync,
                                                cfg,
                                                fencing_token=active_lease.fencing_token,
                                                task_name="persist-sync-state-schedule-init",
                                                busy_result="db_error",
                                            )
                                            self._record_persist_outcome(
                                                persist_status,
                                                operation="schedule_init",
                                                fencing_token=active_lease.fencing_token,
                                            )
                                            if init_lost.is_set() or self._coordinator.lease != active_lease:
                                                schedule_initialized = False
                                                init_retry_attempts = 0
                                                next_schedule_init_retry = 0.0
                                                next_live = None
                                                next_fixture = None
                                            elif persist_status in {"committed", "skipped_memory_mode"}:
                                                next_live = candidate_next_live
                                                next_fixture = candidate_next_fixture
                                                schedule_initialized = True
                                                init_retry_attempts = 0
                                                next_schedule_init_retry = 0.0
                                            else:
                                                schedule_initialized = False
                                                next_live = None
                                                next_fixture = None
                                                init_retry_attempts += 1
                                                retry_delay = min(
                                                    _DB_RECOVERY_BASE_DELAY_SECONDS * (2 ** min(init_retry_attempts - 1, 4)),
                                                    _DB_RECOVERY_MAX_DELAY_SECONDS,
                                                )
                                                next_schedule_init_retry = loop.time() + retry_delay
                        else:
                            if self._is_telemetry_quota_provider():
                                self._mirror_shared_quota(await self._coordinator.read_quota())
                            now = loop.time()
                            if self._is_telemetry_quota_provider() and self._remaining_hits() is None and not self._cache.is_in_cooldown():
                                initialized, _updated, _reason = await self._attempt_daily_quota_probe(
                                    cfg,
                                    require_leader=True,
                                )
                                if not self._coordinator.is_leader:
                                    schedule_initialized = False
                                    next_live = None
                                    next_fixture = None
                                elif initialized:
                                    next_live = self._deadline_from_next_refresh(loop.time())
                            elif (
                                self._cache.quota_uncertain
                                and not self._cache.is_in_cooldown()
                                and (self._available_hits() or 0)
                                < cfg.cricket_min_reserve_hits + self._live_reserved_cost()
                                and (self._available_hits() or 0)
                                >= cfg.cricket_min_reserve_hits + 1
                            ):
                                recovered, _updated, _reason = await self._attempt_daily_quota_probe(
                                    cfg,
                                    require_leader=True,
                                    allow_uncertainty_recovery=True,
                                )
                                if not self._coordinator.is_leader:
                                    schedule_initialized = False
                                    next_live = None
                                    next_fixture = None
                                elif recovered:
                                    next_live = self._deadline_from_next_refresh(loop.time())
                            elif next_live is None:
                                next_live = self._schedule_next_live(cfg, now)
                                if self._next_live_refresh_at is not None:
                                    sched_ok = await self._coordinator.update_schedule(
                                        update_next_live=True,
                                        next_live_refresh_at=self._next_live_refresh_at,
                                        scheduler_state=self._effective_scheduler_state(cfg)[0],
                                        expected_lease=active_lease,
                                    )
                                    if not sched_ok and not self._coordinator.is_leader:
                                        schedule_initialized = False
                                        next_live = None
                                        next_fixture = None
                            elif now >= next_live:
                                before_live_at = self._last_live_sync_at
                                await self.sync_live(settings=cfg, require_leader=True)
                                if not self._coordinator.is_leader:
                                    schedule_initialized = False
                                    next_live = None
                                    next_fixture = None
                                else:
                                    existing_next_at = _ensure_utc_datetime(self._next_live_refresh_at)
                                    if self._last_live_sync_at != before_live_at:
                                        next_live = self._deadline_from_next_refresh(loop.time())
                                    elif (
                                        existing_next_at is not None
                                        and existing_next_at > datetime.now(timezone.utc)
                                    ):
                                        next_live = self._deadline_from_next_refresh(loop.time())
                                    else:
                                        next_live = self._schedule_next_live(cfg, loop.time())

                            if self._coordinator.is_leader and next_fixture is not None and now >= next_fixture:
                                available = self._available_hits()
                                fixture_min_remaining = (
                                    max(
                                        cfg.cricket_min_reserve_hits + self._provider_max_attempts(),
                                        _FIXTURE_LIVE_RESERVE_HITS + self._provider_max_attempts(),
                                    )
                                    if self.has_active_live_matches()
                                    else cfg.cricket_min_reserve_hits + self._provider_max_attempts()
                                )
                                if self._is_telemetry_quota_provider() and (
                                    available is None or available < fixture_min_remaining
                                ):
                                    next_fixture = loop.time() + _FIXTURE_RETRY_DELAY_SECONDS
                                else:
                                    before_fx_at = self._last_fixture_sync_at
                                    await self.sync_fixtures(settings=cfg, require_leader=True)
                                    if not self._coordinator.is_leader:
                                        schedule_initialized = False
                                        next_live = None
                                        next_fixture = None
                                    elif self._last_fixture_sync_at != before_fx_at:
                                        next_fixture = loop.time() + cfg.cricket_fixture_sync_interval_seconds
                                    else:
                                        retry_delay = min(
                                            _FIXTURE_RETRY_DELAY_SECONDS,
                                            float(cfg.cricket_fixture_sync_interval_seconds),
                                        )
                                        self._next_fixture_refresh_at = datetime.now(timezone.utc) + timedelta(
                                            seconds=retry_delay
                                        )
                                        next_fixture = loop.time() + retry_delay
                                        sched_ok = await self._coordinator.update_schedule(
                                            update_next_fixture=True,
                                            next_fixture_refresh_at=self._next_fixture_refresh_at,
                                            scheduler_state=self._effective_scheduler_state(cfg)[0],
                                            expected_lease=active_lease,
                                        )
                                        if not sched_ok and not self._coordinator.is_leader:
                                            schedule_initialized = False
                                            next_live = None
                                            next_fixture = None

                            if self._coordinator.is_leader and schedule_initialized and cfg.cricket_sync_enabled:
                                live_due_soon = (
                                    next_live is not None
                                    and (next_live - asyncio.get_running_loop().time()) <= 2.0
                                )
                                if not live_due_soon:
                                    async with self._leader_renewal_guard(
                                        active_lease,
                                        operation="dropped_live_reconcile",
                                    ) as rec_lost:
                                        reconciled = await self._maybe_reconcile_dropped_live_matches(
                                            cfg,
                                            active_lease=active_lease,
                                            leader_lost=rec_lost,
                                        )
                                    if not self._coordinator.is_leader:
                                        schedule_initialized = False
                                        next_live = None
                                        next_fixture = None
                                    elif not reconciled:
                                        live_due_soon = (
                                            next_live is not None
                                            and (next_live - asyncio.get_running_loop().time()) <= 2.0
                                        )
                                        if not live_due_soon:
                                            async with self._leader_renewal_guard(
                                                active_lease,
                                                operation="auto_scorecard",
                                            ) as sc_lost:
                                                await self._maybe_auto_fetch_scorecards(
                                                    cfg,
                                                    active_lease=active_lease,
                                                    leader_lost=sc_lost,
                                                )
                                            if not self._coordinator.is_leader:
                                                schedule_initialized = False
                                                next_live = None
                                                next_fixture = None

                # Wake promptly for upcoming live/fixture (and SportScore scorecard/dropped-live) deadlines while renewing leader <=30s.
                sleep_timeout = float(LEADER_RENEW_INTERVAL_SECONDS)
                if (
                    not self._coordinator.is_leader
                    and self._standby_hydration_status == "error"
                ):
                    backoff_wait = max(1.0, self._standby_next_hydration_monotonic - time.monotonic())
                    sleep_timeout = min(sleep_timeout, backoff_wait)
                if self._coordinator.is_leader and schedule_initialized:
                    loop_now = asyncio.get_running_loop().time()
                    deadlines = [d for d in (next_live, next_fixture) if d is not None]
                    if (
                        not self._is_telemetry_quota_provider()
                        and cfg.cricket_sync_enabled
                        and not self._cache.is_in_cooldown()
                    ):
                        if self.has_active_live_matches():
                            sc_wait = max(0.0, self._auto_scorecard_global_next_monotonic - time.monotonic())
                            deadlines.append(loop_now + sc_wait)
                        if self._has_dropped_live_reconcile_candidates(cfg=cfg):
                            rec_wait = max(0.0, self._dropped_live_reconcile_global_next_monotonic - time.monotonic())
                            deadlines.append(loop_now + rec_wait)
                    if deadlines:
                        sleep_timeout = min(sleep_timeout, max(0.5, min(deadlines) - loop_now))

                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=sleep_timeout,
                    )
                    break
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            self._scheduler_state = "stopped"
            self._next_live_refresh_at = None
            self._next_fixture_refresh_at = None
            self._current_refresh_interval_seconds = None
            raise


def build_cricket_provider(settings: Settings | None = None) -> CricketDataProvider:
    """Instantiate the configured global cricket provider (CricketData default; SportScore optional)."""
    cfg = settings or get_settings()
    if cfg.cricket_data_provider == "sportscore":
        return SportScoreClient()
    return CricketDataOrgClient()


cricket_data_sync_service = CricketDataSyncService(provider=build_cricket_provider())


def serialize_external_match(match: ExternalMatch) -> dict[str, Any]:
    """Serialize ExternalMatch cleanly to JSON-compatible dict."""
    data = asdict(match)
    data["scheduled_at"] = match.scheduled_at.isoformat() if match.scheduled_at else None
    data["source_updated_at"] = match.source_updated_at.isoformat() if match.source_updated_at else None
    data["last_provider_fetch_at"] = (
        match.last_provider_fetch_at.isoformat() if match.last_provider_fetch_at else None
    )
    data["last_successful_sync_at"] = (
        match.last_successful_sync_at.isoformat() if match.last_successful_sync_at else None
    )
    data["provider_updated_at"] = (
        match.provider_updated_at.isoformat() if match.provider_updated_at else None
    )
    return data
