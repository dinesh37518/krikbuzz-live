"""Centralized strict match-status validation and freshness policy for external cricket data.

Design invariants:
- Never infer LIVE from scores alone, matchStarted=True alone, or the local computer clock.
- Never allow stale or contradictory records to be presented as LIVE.
- Preserve raw provider status fields (sanitized, secret-free) for auditability.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

ExternalMatchStatus = Literal["live", "upcoming", "completed", "abandoned", "postponed", "unknown"]
StatusConfidence = Literal["verified", "low", "unverified"]
FreshnessStatus = Literal["FRESH", "DELAYED", "STALE", "UNKNOWN"]

_ABANDONED_KEYWORDS = ("abandoned", "no result", "cancelled", "canceled", "called off")
_POSTPONED_KEYWORDS = ("postponed", "rescheduled", "delayed indefinitely")
_COMPLETED_KEYWORDS = (" won by ", "won the match", "match tied", "match drawn", "tied (")
_PRE_MATCH_KEYWORDS = (
    "match starts at",
    "starts at",
    "match scheduled",
    "yet to begin",
    "not started",
)
_LIVE_PLAY_KEYWORDS = (
    "need ",
    "needs ",
    "trail by",
    "lead by",
    "innings break",
    "stumps",
    "lunch",
    "tea",
    "drinks",
    "session ",
    "day ",
)
_LIVE_MS_VALUES = frozenset(
    {"live", "in_progress", "in progress", "in-progress", "first_innings", "second_innings"}
)
_TOSS_DELAY_KEYWORDS = ("opt to bat", "opt to bowl", "elected to bat", "elected to bowl", "reduced to")


@dataclass(frozen=True)
class StatusValidationResult:
    """Validated status classification plus explicit confidence and audit reason."""

    status: ExternalMatchStatus
    confidence: StatusConfidence
    reason: str
    raw_evidence: dict[str, Any]


def validate_match_status(
    *,
    status_text: str | None,
    match_started: bool | None,
    match_ended: bool | None,
    provider_ms: str | None,
    has_scores: bool,
    has_scheduled_at: bool,
    both_teams_placeholder: bool,
    source_endpoint: str | None = None,
) -> StatusValidationResult:
    """Strictly classify a provider match without using local wall-clock heuristics."""
    txt = (status_text or "").strip().lower()
    ms = (provider_ms or "").strip().lower()
    evidence: dict[str, Any] = {
        "endpoint": source_endpoint,
        "provider_ms": ms or None,
        "match_started": match_started,
        "match_ended": match_ended,
        "status_text": status_text,
        "has_scores": has_scores,
        "has_scheduled_at": has_scheduled_at,
        "both_teams_placeholder": both_teams_placeholder,
    }

    # 1. Explicit terminal or disrupted outcomes win over stale started/fixture flags.
    if any(k in txt for k in _ABANDONED_KEYWORDS):
        return StatusValidationResult("abandoned", "verified", "explicit_abandoned_text", evidence)
    if any(k in txt for k in _POSTPONED_KEYWORDS):
        return StatusValidationResult("postponed", "verified", "explicit_postponed_text", evidence)
    if match_ended is True:
        return StatusValidationResult("completed", "verified", "provider_match_ended_true", evidence)
    if ms == "result":
        return StatusValidationResult("completed", "verified", "cricscore_ms_result", evidence)
    if any(k in txt for k in _COMPLETED_KEYWORDS):
        return StatusValidationResult("completed", "verified", "explicit_result_text", evidence)

    pre_match_text = any(k in txt for k in _PRE_MATCH_KEYWORDS)
    live_play_cue = any(k in txt for k in _LIVE_PLAY_KEYWORDS)
    toss_or_delay_cue = any(k in txt for k in _TOSS_DELAY_KEYWORDS)

    # 2. Placeholder teams (e.g., TBC vs TBC) are never presented as confirmed live fixtures.
    if both_teams_placeholder:
        if (ms == "fixture" or pre_match_text) and not has_scores:
            return StatusValidationResult("upcoming", "low", "placeholder_teams_scheduled", evidence)
        return StatusValidationResult("unknown", "unverified", "placeholder_teams_unverified", evidence)

    # 3. Explicit fixture / pre-match text without scores overrides stale matchStarted=True.
    if (ms == "fixture" or pre_match_text) and not has_scores:
        confidence: StatusConfidence = "verified" if has_scheduled_at else "low"
        reason = "cricscore_ms_fixture" if ms == "fixture" else "pre_match_status_text"
        return StatusValidationResult("upcoming", confidence, reason, evidence)

    # 4. Contradictory flags: scores present while matchStarted=False (e.g. frozen mid-match row).
    if has_scores and match_started is False:
        return StatusValidationResult(
            "unknown",
            "unverified",
            "contradictory_scores_with_not_started",
            evidence,
        )

    # 5. Verified live provider signal (case-insensitive, including common in-progress aliases).
    if ms in _LIVE_MS_VALUES:
        if has_scores or live_play_cue or has_scheduled_at:
            return StatusValidationResult("live", "verified", "cricscore_ms_live", evidence)
        return StatusValidationResult("unknown", "unverified", "cricscore_live_insufficient_evidence", evidence)

    # 6. Toss/rain text with missing timestamp and no verified live flag cannot prove LIVE.
    if toss_or_delay_cue and not has_scheduled_at and match_started is not True:
        return StatusValidationResult(
            "unknown",
            "unverified",
            "missing_timestamp_or_contradictory_flag",
            evidence,
        )

    # 7. Non-cricScore LIVE requires matchStarted=True, matchEnded=False, timestamp, and active evidence.
    if (
        match_started is True
        and match_ended is False
        and has_scheduled_at
        and not pre_match_text
        and (has_scores or live_play_cue)
    ):
        return StatusValidationResult("live", "verified", "started_with_scores_and_timestamp", evidence)

    # 8. Scores alone without matchStarted=True and timestamp never establish LIVE.
    if has_scores and not (match_started is True and has_scheduled_at):
        return StatusValidationResult(
            "unknown",
            "unverified",
            "scores_without_verified_live_flags",
            evidence,
        )

    # 9. Scheduled upcoming fixture (no contradictory started flag).
    if match_started is False and match_ended is False and (has_scheduled_at or pre_match_text):
        return StatusValidationResult("upcoming", "verified", "scheduled_not_started", evidence)

    if not match_started and (has_scheduled_at or pre_match_text):
        return StatusValidationResult("upcoming", "low", "scheduled_flags_incomplete", evidence)

    return StatusValidationResult("unknown", "unverified", "insufficient_status_evidence", evidence)


def validate_match_for_public_display(match: Any) -> tuple[bool, str | None]:
    """Centralized gate deciding whether a normalized match may appear on public surfaces.

    Returns (allowed, quarantine_reason). Quarantines incomplete, contradictory,
    unverified, stale-live, ambiguous-identity, or unknown-status records so they
    cannot leak into public feeds, counts, search, series, teams, or Match Centre.
    """
    provider = (getattr(match, "provider", None) or "").strip()
    provider_match_id = (getattr(match, "provider_match_id", None) or "").strip()
    match_id = (getattr(match, "id", None) or "").strip()
    if not provider or not provider_match_id:
        return False, "missing_provider_id"
    if match_id == "demo" or match_id != f"{provider}:{provider_match_id}":
        return False, "invalid_canonical_id"

    name = (getattr(match, "name", None) or "").strip()
    if not name:
        return False, "missing_match_name"

    home = getattr(match, "home_team", None)
    away = getattr(match, "away_team", None)
    home_name = (getattr(home, "name", None) or "").strip()
    away_name = (getattr(away, "name", None) or "").strip()
    home_ph = bool(getattr(home, "is_placeholder", False))
    away_ph = bool(getattr(away, "is_placeholder", False))
    if not home_name or not away_name:
        return False, "missing_team_identity"
    if not home_ph and not away_ph and home_name.lower() == away_name.lower():
        return False, "ambiguous_duplicate_teams"

    status = getattr(match, "match_status", "unknown")
    confidence = getattr(match, "status_confidence", "unverified")
    if status == "unknown":
        return False, getattr(match, "status_reason", None) or "unknown_match_status"
    if confidence == "unverified":
        return False, getattr(match, "status_reason", None) or "unverified_status_confidence"

    raw_status = getattr(match, "raw_status", None) or {}
    if isinstance(raw_status, dict):
        if raw_status.get("has_scores") is True and raw_status.get("match_started") is False:
            return False, "contradictory_scores_with_not_started"

    if status in {"upcoming", "postponed"} and getattr(match, "scheduled_at", None) is None:
        return False, "missing_scheduled_at"

    # A provider-confirmed live match (e.g. domestic cricScore entry) may omit scheduled_at;
    # keep it eligible when active scores or live status evidence exist.
    if status == "live":
        has_scores = bool(getattr(match, "scores", None))
        if getattr(match, "scheduled_at", None) is None and not has_scores and confidence != "verified":
            return False, "missing_live_evidence"

    if status in {"completed", "abandoned"}:
        if getattr(match, "scheduled_at", None) is None and not getattr(match, "result_summary", None):
            return False, "missing_result_and_date"

    # Keep provider-confirmed overdue/stale previously-live records accessible on detail/search
    # with honest DELAYED/STALE/UNKNOWN badges; active LIVE lists/counts enforce is_eligible_live_match().
    if status not in {"live", "completed", "abandoned"} and getattr(match, "is_stale", False) is True:
        return False, "stale_provider_record"

    return True, None


def is_eligible_live_match(match: Any) -> bool:
    """Return True only for authoritative, fresh, non-stale actively live matches.

    Does not use calendar dates alone: multi-day matches stay eligible across days
    whenever provider status remains 'live' and freshness is confirmed FRESH.
    """
    if getattr(match, "match_status", None) != "live":
        return False
    if getattr(match, "status_confidence", "unverified") == "unverified":
        return False
    if getattr(match, "is_stale", False) is True:
        return False
    return getattr(match, "freshness_status", "UNKNOWN") == "FRESH"


def compute_freshness(
    *,
    match_status: ExternalMatchStatus,
    last_provider_fetch_at: datetime | None,
    fresh_seconds: int = 360,
    delayed_seconds: int = 900,
    fixture_stale_seconds: int = 86400,
    now: datetime | None = None,
) -> tuple[int | None, FreshnessStatus, bool]:
    """Return (data_age_seconds, freshness_status, is_stale) from backend fetch age.

    Missing or future-skewed timestamps explicitly return UNKNOWN (is_stale=False) so
    a missing timestamp never falsely brands every live match as DELAYED or hides it.
    """
    if last_provider_fetch_at is None:
        return None, "UNKNOWN", False
    ref_now = now or datetime.now(timezone.utc)
    fetched = (
        last_provider_fetch_at.replace(tzinfo=timezone.utc)
        if last_provider_fetch_at.tzinfo is None
        else last_provider_fetch_at.astimezone(timezone.utc)
    )
    # Guard against future clock-skew timestamps being misreported as 0s FRESH.
    if fetched > ref_now + timedelta(seconds=60):
        return None, "UNKNOWN", False
    age_seconds = max(0, int((ref_now - fetched).total_seconds()))
    if match_status in {"completed", "abandoned"}:
        return age_seconds, "FRESH", False
    if match_status == "live":
        if age_seconds <= fresh_seconds:
            return age_seconds, "FRESH", False
        if age_seconds <= delayed_seconds:
            return age_seconds, "DELAYED", False
        return age_seconds, "STALE", True
    if age_seconds > fixture_stale_seconds:
        return age_seconds, "STALE", True
    return age_seconds, "FRESH", False


def classify_innings_phase(
    *,
    match_status: ExternalMatchStatus,
    status_text: str | None,
    scores_count: int,
    has_second_innings_progress: bool = False,
) -> str:
    """Classify current innings phase truthfully without inferring progression from clock time."""
    if match_status in {"completed", "abandoned"}:
        return "completed"
    if match_status == "upcoming":
        return "pre_match"
    txt = (status_text or "").strip().lower()
    if has_second_innings_progress or "2nd inn" in txt or "second inn" in txt:
        return "second_innings"
    if "first innings break" in txt or "1st innings break" in txt:
        return "first_innings_break"
    if "innings break" in txt:
        return "innings_break"
    if scores_count >= 2 or "need " in txt or "needs " in txt or "target" in txt or "trail by" in txt:
        return "second_innings"
    if scores_count == 1 or match_status == "live":
        return "first_innings"
    return "unknown"


def compute_is_stale(
    *,
    match_status: ExternalMatchStatus,
    last_provider_fetch_at: datetime | None,
    live_stale_seconds: int,
    fixture_stale_seconds: int,
    now: datetime | None = None,
) -> bool:
    """Backward-compatible wrapper returning stale boolean strictly from fetch age."""
    _age, _state, stale = compute_freshness(
        match_status=match_status,
        last_provider_fetch_at=last_provider_fetch_at,
        fresh_seconds=min(360, live_stale_seconds),
        delayed_seconds=live_stale_seconds,
        fixture_stale_seconds=fixture_stale_seconds,
        now=now,
    )
    return stale
