"""Pure validation and normalization helpers for CricketData.org v1 payloads.

Strict data-quality rules:
- Strips any echoed 'apikey' field immediately.
- Sanitizes HTML/control characters from provider strings.
- Validates team logo URLs strictly as https://.
- Stores timestamps consistently in UTC.
- Never invents missing scores, players, venues, tosses, results, or commentary.
"""

from dataclasses import replace
from datetime import datetime, timezone
import re
from typing import Any
from urllib.parse import urlsplit

from app.services.cricket_data.base import (
    ExternalBattingEntry,
    ExternalBowlingEntry,
    ExternalFallOfWicket,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchCategory,
    ExternalMatchFormat,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ExternalTeam,
    ProviderQuotaInfo,
)
from app.services.cricket_data.status_validator import validate_match_status

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_CTRL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_WOMENS_RE = re.compile(r"\b(women|women's|womens|wpl|wbbl|hundred women)\b", re.IGNORECASE)
_FRANCHISE_RE = re.compile(
    r"\b(ipl|indian premier league|bbl|big bash(?: league)?|psl|pakistan super league|cpl|caribbean premier league|sa20|ilt20|international league t20|mlc|major league cricket|lpl|lanka premier league|bpl|bangladesh premier league|the hundred|wpl|women'?s premier league|wbbl|super smash|t10 league)\b",
    re.IGNORECASE,
)
_DOMESTIC_RE = re.compile(
    r"\b(vijay hazare|ranji|syed mushtaq ali|duleep|deodhar|irani|sheffield shield|marsh cup|one[- ]day cup|county championship|metro bank|vitality blast|royal london|plunket shield|ford trophy|quaid[- ]e[- ]azam|csa (?:three|3|four|4)[- ]day|csa provincial|three[- ]day series|four[- ]day series|list a|senior women'?s (?:one day|t20)|elite \d{4}|plate (?:group|final)|domestic|state|trophy)\b",
    re.IGNORECASE,
)
_INTL_EVENT_RE = re.compile(
    r"\b(t20i|world cup|champions trophy|icc|ashes|bilateral|tri[- ]series|tour of|asia cup|nations league|qualifier|wc league|intercontinental)\b",
    re.IGNORECASE,
)
_PLACEHOLDER_TEAMS = frozenset(
    {
        "tbc",
        "tbd",
        "to be confirmed",
        "to be decided",
        "n/a",
        "na",
        "none",
        "unknown",
        "winner",
        "loser",
    }
)
_MATCH_PREFIX_RE = re.compile(
    r"^(?:\d+(?:st|nd|rd|th)\s+(?:match|t20i?|odi|test|unofficial\s+\w+|quarter[- ]?final|semi[- ]?final|preliminary\s+final)|match\s+\d+|final|semi[- ]?final(?:\s+\d+)?|quarter[- ]?final(?:\s+\d+)?|eliminator(?:\s+\d+)?|qualifier\s*\d*|play[- ]?off(?:\s+\d+)?|plate\s+final|warm[- ]?up(?:\s+match)?|3rd\s+place(?:\s+play[- ]?off)?|knockout(?:\s+match)?)(?:\s+winner\s+of)?(?:\s*\([^)]*\))?\s*,\s*",
    re.IGNORECASE,
)
_GROUP_SUFFIX_RE = re.compile(r"\s*\((?:group|pool)\s+[a-z0-9]+\)\s*$", re.IGNORECASE)
_ONLY_MATCH_LABEL_RE = re.compile(
    r"^(?:\d+(?:st|nd|rd|th)\s+(?:match|t20i?|odi|test|unofficial\s+\w+)|match\s+\d+|final|semi[- ]?final(?:\s+\d+)?|quarter[- ]?final(?:\s+\d+)?|eliminator(?:\s+\d+)?|qualifier\s*\d*|warm[- ]?up(?:\s+match)?)$",
    re.IGNORECASE,
)
_EXPLICIT_MATCH_PREFIX_EXTRACT_RE = re.compile(
    r"^(?P<label>(?P<ord_num>\d+)(?:st|nd|rd|th)\s+(?P<ord_kind>match|t20i?|odi|test|unofficial\s+\w+|quarter[- ]?final|semi[- ]?final|preliminary\s+final)(?:\s+of\s+(?P<ord_total>\d+))?|match\s+(?P<m_num>\d+)(?:\s+of\s+(?P<m_total>\d+))?|final|semi[- ]?final(?:\s+\d+)?|quarter[- ]?final(?:\s+\d+)?|eliminator(?:\s+\d+)?|qualifier\s*\d*|play[- ]?off(?:\s+\d+)?|plate\s+final|warm[- ]?up(?:\s+match)?|3rd\s+place(?:\s+play[- ]?off)?|knockout(?:\s+match)?)\b(?:\s+winner\s+of)?(?:\s*\([^)]*\))?(?:\s*,|$)",
    re.IGNORECASE,
)
_EMBEDDED_MATCH_TOKEN_RE = re.compile(
    r"(?:,\s*|\(\s*)(?P<label>(?P<ord_num>\d+)(?:st|nd|rd|th)\s+(?P<ord_kind>match|t20i?|odi|test)(?:\s+of\s+(?P<ord_total>\d+))?|match\s+(?P<m_num>\d+)(?:\s+of\s+(?P<m_total>\d+))?)\s*(?:[,)]|$)",
    re.IGNORECASE,
)
_SERIES_TOTAL_RE = re.compile(
    r"\b(?:(?P<count>\d+)[- ]match\b|\bof\s+(?P<of_total>\d+)\s*(?:matches|games|t20is?|odis?|tests?)?\b)",
    re.IGNORECASE,
)
_GROUP_PREFIX_RE = re.compile(r"^(group\s+[a-z0-9]+|pool\s+[a-z0-9]+)\s*,\s*(.+)$", re.IGNORECASE)
_NATIONAL_TEAM_BASE_NAMES = frozenset(
    {
        "india",
        "australia",
        "england",
        "pakistan",
        "south africa",
        "new zealand",
        "sri lanka",
        "bangladesh",
        "west indies",
        "afghanistan",
        "zimbabwe",
        "ireland",
        "scotland",
        "netherlands",
        "nepal",
        "united states",
        "usa",
        "uae",
        "united arab emirates",
        "oman",
        "namibia",
        "thailand",
        "singapore",
        "philippines",
        "bhutan",
        "malaysia",
        "hong kong",
        "canada",
        "kenya",
        "uganda",
        "papua new guinea",
        "png",
        "jersey",
        "bermuda",
        "japan",
        "bahrain",
        "kuwait",
        "qatar",
        "saudi arabia",
        "maldives",
        "indonesia",
        "myanmar",
        "china",
        "cambodia",
        "germany",
        "italy",
        "denmark",
        "norway",
        "sweden",
        "spain",
        "portugal",
        "france",
        "switzerland",
        "austria",
        "nigeria",
        "tanzania",
        "rwanda",
        "botswana",
        "malawi",
        "mozambique",
        "ghana",
        "sierra leone",
        "gambia",
        "eswatini",
        "lesotho",
        "st helena",
        "fiji",
        "samoa",
        "vanuatu",
        "cook islands",
        "argentina",
        "brazil",
        "chile",
        "mexico",
        "panama",
        "belize",
        "cayman islands",
        "bahamas",
        "suriname",
    }
)
_KNOWN_COUNTRIES = (
    "India",
    "Australia",
    "England",
    "Pakistan",
    "South Africa",
    "New Zealand",
    "Sri Lanka",
    "Bangladesh",
    "West Indies",
    "Afghanistan",
    "Zimbabwe",
    "Ireland",
    "Scotland",
    "Netherlands",
    "Nepal",
    "United States",
    "USA",
    "UAE",
    "Oman",
    "Namibia",
)


def strip_sensitive_envelope(payload: Any) -> dict[str, Any]:
    """Ensure echoed provider secrets (e.g., 'apikey', 'api_key') are removed before use/logging."""
    if not isinstance(payload, dict):
        return {}
    return {
        k: v
        for k, v in payload.items()
        if not (isinstance(k, str) and k.strip().lower() in {"apikey", "api_key"})
    }


def clean_text(value: Any, *, max_len: int = 300) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = _HTML_TAG_RE.sub("", value)
    stripped = _CTRL_CHAR_RE.sub(" ", stripped)
    normalized = " ".join(stripped.split()).strip()
    if not normalized:
        return None
    return normalized[:max_len]


def safe_https_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    return cleaned[:500]


def safe_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = int(value)
        return parsed if parsed >= 0 else None
    except (ValueError, TypeError):
        return None


def safe_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def format_ordinal(num: int) -> str:
    """Format a positive integer as an English ordinal (1 -> 1st, 2 -> 2nd, 11 -> 11th)."""
    if 10 <= (num % 100) <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(num % 10, "th")
    return f"{num}{suffix}"


def _has_time_component(raw_text: str) -> bool:
    return bool(re.search(r"[T\s]\d{1,2}:\d{2}", raw_text))


def parse_utc_datetime_with_precision(
    raw_gmt: Any,
    raw_date: Any = None,
) -> tuple[datetime | None, bool]:
    """Parse provider timestamp into UTC and honestly report whether a start time exists.

    Date-only values like '2026-12-25' return has_time=False so the UI never converts
    midnight UTC into a fabricated '05:30 AM IST' start time.
    """
    for candidate in (raw_gmt, raw_date):
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        text = candidate.strip()
        has_time = _has_time_component(text)
        iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            dt = datetime.fromisoformat(iso_text)
            utc_dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
            return utc_dt, has_time
        except ValueError:
            continue
    return None, False


def parse_utc_datetime(raw_gmt: Any, raw_date: Any = None) -> datetime | None:
    dt, _has_time = parse_utc_datetime_with_precision(raw_gmt, raw_date)
    return dt


def extract_series_match_metadata(
    raw_series: str | None,
    match_name: str,
) -> tuple[str | None, int | None, int | None]:
    """Extract explicit match label/number/total strictly from provider strings.

    Never invents a match number or total series count from missing metadata.
    """
    label: str | None = None
    match_num: int | None = None
    total_matches: int | None = None

    for source in (raw_series, match_name):
        if not source:
            continue
        candidate = source.strip()
        m = _EXPLICIT_MATCH_PREFIX_EXTRACT_RE.match(candidate)
        if m is None:
            m = _EMBEDDED_MATCH_TOKEN_RE.search(candidate)
        if m is None:
            continue
        raw_label = " ".join(m.group("label").split()).strip(" ,()")
        if raw_label:
            label = raw_label[:60]
        ord_num_raw = m.groupdict().get("ord_num")
        ord_kind_raw = (m.groupdict().get("ord_kind") or "").lower()
        m_num_raw = m.groupdict().get("m_num")
        # Do not equate semi-final/quarter-final numbers with overall series match numbers.
        if ord_num_raw and "final" not in ord_kind_raw:
            match_num = safe_int(ord_num_raw)
        elif m_num_raw:
            match_num = safe_int(m_num_raw)
        raw_total = m.groupdict().get("ord_total") or m.groupdict().get("m_total")
        if raw_total:
            parsed_total = safe_int(raw_total)
            if (
                parsed_total
                and 2 <= parsed_total <= 200
                and (match_num is None or parsed_total >= match_num)
            ):
                total_matches = parsed_total
        break

    if total_matches is None:
        combined = " ".join(part for part in (raw_series, match_name) if part)
        tm = _SERIES_TOTAL_RE.search(combined)
        if tm:
            parsed_total = safe_int(tm.group("count") or tm.group("of_total"))
            if (
                parsed_total
                and 2 <= parsed_total <= 200
                and (match_num is None or parsed_total >= match_num)
            ):
                total_matches = parsed_total

    # Normalize explicit display label when both explicit number and explicit total exist.
    if match_num is not None and total_matches is not None and label:
        if "of " not in label.lower():
            kind_match = re.search(r"\b(t20i?|odi|test)\b", label, re.IGNORECASE)
            unit = kind_match.group(1).upper() if kind_match else "Match"
            if unit == "TEST":
                unit = "Test"
            label = f"{format_ordinal(match_num)} {unit} of {total_matches}"

    return label, match_num, total_matches


def is_placeholder_team_name(name: str | None) -> bool:
    """Return True when a provider team string is missing or a placeholder (e.g. TBC/TBD)."""
    if not name:
        return True
    cleaned = name.strip().lower()
    if not cleaned or cleaned in _PLACEHOLDER_TEAMS:
        return True
    return bool(re.match(r"^(tbc|tbd)\s*\d*$", cleaned))


def _is_national_team_name(name: str | None) -> bool:
    if not name or is_placeholder_team_name(name):
        return False
    base = re.sub(r"\s+(women|women's|womens|men|men's|mens|u19|under[- ]19|a|xi)$", "", name.strip(), flags=re.IGNORECASE)
    return base.strip().lower() in _NATIONAL_TEAM_BASE_NAMES


def clean_tournament_name(raw_series: str | None, match_name: str) -> str | None:
    """Normalize tournament name: strip match-number prefixes while preserving group info."""
    candidate = raw_series
    if not candidate and "," in match_name:
        candidate = match_name.split(",", 1)[1].strip()
    if not candidate:
        return None

    # Repeatedly strip leading match/round prefixes like "3rd Match, " or "Eliminator, ".
    cleaned = candidate.strip()
    for _ in range(3):
        updated = _MATCH_PREFIX_RE.sub("", cleaned).strip(" ,-")
        if updated == cleaned:
            break
        cleaned = updated

    if not cleaned or _ONLY_MATCH_LABEL_RE.match(cleaned):
        return None

    # Move leading group label into parentheses so the tournament name leads cleanly.
    grp_match = _GROUP_PREFIX_RE.match(cleaned)
    if grp_match:
        group_label = grp_match.group(1).strip()
        rest = grp_match.group(2).strip(" ,-")
        if rest:
            cleaned = f"{rest} ({group_label})"

    return cleaned[:180]


def normalize_series_name(raw_name: str | None) -> str:
    """Canonicalize a competition/series name for grouping without merging distinct divisions.

    Strips knockout stage prefixes (e.g. '1st Quarter-Final (A1 v C2), ',
    '1st Semi Final Winner of (Q1 v Q4), ') and trailing '(Group X)' / '(Pool X)'
    markers, while keeping separate divisions (e.g. Elite 2026-27 vs Plate 2026) distinct.
    """
    if not raw_name or not raw_name.strip():
        return "Unknown Series"
    cleaned = clean_tournament_name(raw_name, raw_name) or raw_name.strip()
    cleaned = _GROUP_SUFFIX_RE.sub("", cleaned).strip(" ,-")
    return cleaned or raw_name.strip()


def infer_category(
    name: str,
    tournament: str | None,
    match_type_raw: str | None,
    *,
    home_team_name: str | None = None,
    away_team_name: str | None = None,
) -> ExternalMatchCategory:
    """Classify competition strictly from tournament/series/team signals, never format alone."""
    combined = f"{name} {tournament or ''}"
    if _FRANCHISE_RE.search(combined):
        return "franchise"
    if _DOMESTIC_RE.search(combined):
        return "domestic"
    if _INTL_EVENT_RE.search(combined):
        return "international"
    if _is_national_team_name(home_team_name) and _is_national_team_name(away_team_name):
        return "international"
    # Respect explicit List A label without assuming international status from matchType="odi".
    if (match_type_raw or "").strip().lower() == "list a":
        return "domestic"
    return "other"


_NON_FULL_INTL_TEAM_RE = re.compile(
    r"\b(?:lions|xi|invitational|emerging|u19|u-19|under[- ]19|a\s+women|women\s+a|india\s+a|england\s+a|australia\s+a|south\s+africa\s+a|pakistan\s+a|new\s+zealand\s+a|sri\s+lanka\s+a|bangladesh\s+a|west\s+indies\s+a|zimbabwe\s+a|ireland\s+a)\b",
    re.IGNORECASE,
)
_MULTIDAY_CUE_RE = re.compile(
    r"\b(?:drawn|innings\s+and|by\s+an\s+innings|stumps|three[- ]day|four[- ]day|3[- ]day|4[- ]day|day\s+[1-5]|follow[- ]on)\b",
    re.IGNORECASE,
)
_LIMITED_OVERS_ODI_CUE_RE = re.compile(
    r"\b(?:odi|one[- ]day\s+international|one[- ]day|wodi|50[- ]?over|world\s+cup\s+qualifier|\d{2}\s+overs?\s+game|reduced\s+to\s+\d{2}\s+overs?)\b",
    re.IGNORECASE,
)


_VALID_OVERS_RE = re.compile(r"^(\d+)(?:\.([0-6]))?$")


def _parse_overs_to_balls(overs_str: str | None) -> int | None:
    """Strictly parse cricket overs notation into legal balls (never treats 10.1 as decimal)."""
    if not overs_str:
        return None
    cleaned = overs_str.strip()
    if not cleaned:
        return None
    m = _VALID_OVERS_RE.match(cleaned)
    if m is None:
        return None
    completed_overs = int(m.group(1))
    rem_balls = int(m.group(2)) if m.group(2) is not None else 0
    extra_overs, mod_balls = divmod(rem_balls, 6)
    return (completed_overs + extra_overs) * 6 + mod_balls


def _is_full_senior_international(match_name: str, tournament: str | None, category: ExternalMatchCategory) -> bool:
    if category != "international":
        return False
    combined = f"{match_name} {tournament or ''}"
    return not bool(_NON_FULL_INTL_TEAM_RE.search(combined))


_TEST_FORMAT_ALIASES = frozenset(
    {
        "test",
        "tests",
        "test match",
        "test matches",
        "test cricket",
        "men's test",
        "mens test",
        "women's test",
        "womens test",
        "wtest",
        "ytest",
        "unofficial test",
        "first class",
        "first-class",
        "first class match",
        "3-day",
        "4-day",
        "5-day",
        "three-day",
        "four-day",
        "five-day",
    }
)
_EXPLICIT_MULTIDAY_CUE_RE = re.compile(
    r"\b(?:three[- ]day|four[- ]day|five[- ]day|3[- ]day|4[- ]day|5[- ]day|"
    r"first[- ]class|test\s+match(?:es)?|test\s+series|test\s+championship)\b",
    re.IGNORECASE,
)


def normalize_format(raw_format: Any, *, category: ExternalMatchCategory = "other") -> ExternalMatchFormat:
    val = (clean_text(raw_format) or "").lower()
    val = re.sub(r"[’'`]", "'", val)
    if val in _TEST_FORMAT_ALIASES:
        return "TEST"
    if val == "list a":
        return "LIST_A"
    if val in {
        "odi",
        "odis",
        "one day",
        "one-day",
        "one day international",
        "one-day international",
        "men's odi",
        "mens odi",
        "women's odi",
        "womens odi",
        "wodi",
        "yodi",
        "50 over",
        "50-over",
        "50 overs",
    }:
        return "LIST_A" if category == "domestic" else "ODI"
    if val in {"t20", "t20i", "t20is", "wt20", "wt20i", "yt20", "women's t20i", "men's t20i"}:
        return "T20"
    if val in {"t10"}:
        return "T10"
    return "OTHER"


def _infer_odi_reason(
    *,
    name: str,
    tournament: str | None,
    category: ExternalMatchCategory,
    match_status: str,
    status_text: str | None,
    scores: list[ExternalInningsScore] | tuple[ExternalInningsScore, ...],
    raw_format: str | None,
    current_format: ExternalMatchFormat,
) -> str | None:
    """Strictly detect missing or physically-contradicted ODI formats using multiple signals.

    Never classifies domestic List A, franchise, A-team/Lions/U19, multi-day/drawn games,
    >50-over matches, or genuine <=20-over T20/T10 games as ODI.
    """
    if not _is_full_senior_international(name, tournament, category):
        return None
    if match_status not in {"completed", "abandoned", "live"}:
        return None
    if not scores or len(scores) > 2:
        return None
    combined_text = f"{name} {tournament or ''} {status_text or ''}"
    if _MULTIDAY_CUE_RE.search(combined_text):
        return None

    parsed_balls = [v for s in scores if (v := _parse_overs_to_balls(s.overs)) is not None]
    if not parsed_balls:
        return None
    max_balls = max(parsed_balls)
    # Must be > 20 overs (120 balls) and <= 50 overs (300 balls).
    if max_balls <= 120 or max_balls > 300:
        return None

    raw_fmt = (raw_format or "").strip().lower()
    if current_format in {"ODI", "LIST_A", "TEST"}:
        return None
    # Only override when raw format is blank (OTHER) OR physically contradicted by legal balls.
    if raw_fmt and current_format not in {"T20", "T10"}:
        return None
    if current_format == "T20" and max_balls <= 120:
        return None
    if current_format == "T10" and max_balls <= 60:
        return None

    has_completed_50_not_all_out = (
        match_status == "completed"
        and any(
            (s.overs or "").strip() in {"50", "50.0"} and (s.wickets is None or s.wickets < 10)
            for s in scores
        )
    )
    has_explicit_lo_cue = bool(_LIMITED_OVERS_ODI_CUE_RE.search(f"{tournament or ''} {status_text or ''}"))

    if current_format in {"T20", "T10"} and (has_completed_50_not_all_out or has_explicit_lo_cue):
        return "contradictory_short_format_exceeds_20_overs"
    if not raw_fmt and has_completed_50_not_all_out:
        return "blank_format_completed_50_over_international"
    if not raw_fmt and has_explicit_lo_cue:
        return "blank_format_limited_overs_international_cue"
    return None


def reconcile_series_odi_formats(matches: dict[str, ExternalMatch]) -> dict[str, ExternalMatch]:
    """Corroborate remaining blank-format senior international matches (e.g. all-out <50 ov)
    against verified ODI evidence in the exact same series.

    Never touches domestic/franchise/A-team/Lions/U19 matches, genuine <=20-over T20s,
    explicit TEST/LIST_A/ODI matches, or matches with >50 overs or multi-day cues.
    """
    series_has_odi: set[str] = set()
    series_has_test: set[str] = set()
    for m in matches.values():
        key = normalize_series_name(m.tournament_name or m.name).lower()
        if m.match_format == "TEST":
            series_has_test.add(key)
        elif m.match_format == "ODI" and _is_full_senior_international(m.name, m.tournament_name, m.category):
            series_has_odi.add(key)

    updated: dict[str, ExternalMatch] = {}
    for mid, m in matches.items():
        if m.match_format != "OTHER":
            updated[mid] = m
            continue
        if not _is_full_senior_international(m.name, m.tournament_name, m.category):
            updated[mid] = m
            continue
        key = normalize_series_name(m.tournament_name or m.name).lower()
        if key not in series_has_odi or key in series_has_test:
            updated[mid] = m
            continue
        if m.match_status not in {"completed", "abandoned"} or not m.scores or len(m.scores) > 2:
            updated[mid] = m
            continue
        if _MULTIDAY_CUE_RE.search(f"{m.name} {m.tournament_name or ''} {m.status_text or ''}"):
            updated[mid] = m
            continue
        parsed_balls = [v for s in m.scores if (v := _parse_overs_to_balls(s.overs)) is not None]
        if not parsed_balls or max(parsed_balls) <= 120 or max(parsed_balls) > 300:
            updated[mid] = m
            continue
        raw_ev = dict(m.raw_status or {})
        raw_ev["format_inferred_reason"] = "series_corroborated_limited_overs_odi"
        updated[mid] = replace(m, match_format="ODI", raw_status=raw_ev)
    return updated


def infer_country(venue: str | None, _name: str = "") -> str | None:
    """Extract host country only when explicitly present in the venue string."""
    if not venue:
        return None
    for country in _KNOWN_COUNTRIES:
        if re.search(rf"\b{re.escape(country)}\b", venue, re.IGNORECASE):
            return "United States" if country == "USA" else country
    return None


def parse_quota(payload: dict[str, Any]) -> ProviderQuotaInfo:
    info = payload.get("info")
    if not isinstance(info, dict):
        return ProviderQuotaInfo()
    return ProviderQuotaInfo(
        hits_today=safe_int(info.get("hitsToday")),
        hits_limit=safe_int(info.get("hitsLimit")),
    )


def _parse_cricscore_team(raw_team: Any, raw_logo: Any) -> ExternalTeam:
    cleaned = clean_text(raw_team, max_len=140)
    if not cleaned:
        return ExternalTeam(name="TBD", short_name=None, logo_url=None, is_placeholder=True)
    short: str | None = None
    name = cleaned
    bracket_match = re.match(r"^(.*?)\s*\[([^\]]+)\]\s*$", cleaned)
    if bracket_match:
        name = bracket_match.group(1).strip()
        short = clean_text(bracket_match.group(2), max_len=24)
    return _normalize_team(name, short, safe_https_url(raw_logo))


def _parse_cricscore_innings(team_name: str, raw_score: Any) -> ExternalInningsScore | None:
    cleaned = clean_text(raw_score, max_len=80)
    if not cleaned:
        return None
    m = re.match(r"^(\d+)(?:/(\d+))?(?:\s*[*d])?(?:\s*\(([^)]+)\))?(?:\s*[*d])?$", cleaned, re.IGNORECASE)
    if not m:
        return None
    runs = safe_int(m.group(1))
    wickets = safe_int(m.group(2)) if m.group(2) is not None else None
    overs = m.group(3).strip() if m.group(3) else None
    return ExternalInningsScore(
        inning=f"{team_name} Inning 1",
        runs=runs,
        wickets=wickets,
        overs=overs,
    )


def normalize_cricketdata_cricscore(
    raw: Any,
    *,
    provider: str = "cricketdata",
    fetched_at: datetime | None = None,
) -> ExternalMatch | None:
    """Normalize one entry from CricketData.org /cricScore (228+ rows in 1 hit)."""
    if not isinstance(raw, dict):
        return None
    raw_id = clean_text(raw.get("id"), max_len=120)
    if not raw_id:
        return None

    home_team = _parse_cricscore_team(raw.get("t1"), raw.get("t1img"))
    away_team = _parse_cricscore_team(raw.get("t2"), raw.get("t2img"))
    raw_series = clean_text(raw.get("series"), max_len=180)
    name = f"{home_team.name} vs {away_team.name}" + (f", {raw_series}" if raw_series else "")
    tournament = clean_tournament_name(raw_series, name)
    match_number_label, series_match_number, series_total_matches = extract_series_match_metadata(
        raw_series,
        name,
    )
    match_type_raw = clean_text(raw.get("matchType"), max_len=40)
    category = infer_category(
        name,
        tournament,
        match_type_raw,
        home_team_name=home_team.name,
        away_team_name=away_team.name,
    )
    match_format = normalize_format(match_type_raw, category=category)
    is_womens = bool(_WOMENS_RE.search(f"{name} {tournament or ''}"))
    scheduled_at, scheduled_has_time = parse_utc_datetime_with_precision(raw.get("dateTimeGMT"))
    status_text = clean_text(raw.get("status"), max_len=240)
    raw_ms = clean_text(raw.get("ms"), max_len=32)

    scores: list[ExternalInningsScore] = []
    if not home_team.is_placeholder:
        s1 = _parse_cricscore_innings(home_team.name, raw.get("t1s"))
        if s1 is not None:
            scores.append(s1)
    if not away_team.is_placeholder:
        s2 = _parse_cricscore_innings(away_team.name, raw.get("t2s"))
        if s2 is not None:
            scores.append(s2)

    validation = validate_match_status(
        status_text=status_text,
        match_started=None,
        match_ended=None,
        provider_ms=raw_ms,
        has_scores=len(scores) > 0,
        has_scheduled_at=scheduled_at is not None,
        both_teams_placeholder=(home_team.is_placeholder and away_team.is_placeholder),
        source_endpoint="cricScore",
    )
    raw_evidence = dict(validation.raw_evidence)
    if match_type_raw:
        raw_evidence["provider_match_type"] = match_type_raw
    odi_reason = _infer_odi_reason(
        name=name,
        tournament=tournament,
        category=category,
        match_status=validation.status,
        status_text=status_text,
        scores=scores,
        raw_format=match_type_raw,
        current_format=match_format,
    )
    if odi_reason is not None:
        match_format = "ODI"
        raw_evidence["format_inferred_reason"] = odi_reason
        if odi_reason == "blank_format_completed_50_over_international":
            raw_evidence["format_inferred_from_50_overs"] = True
    elif match_format == "OTHER" and not (match_type_raw or "").strip():
        # Infer TEST strictly from explicit multi-day/Test series cues or senior intl >50-over (>300 balls) innings.
        combined_md = f"{name} {tournament or ''}"
        parsed_balls = [v for s in scores if (v := _parse_overs_to_balls(s.overs)) is not None]
        if _EXPLICIT_MULTIDAY_CUE_RE.search(combined_md):
            match_format = "TEST"
            raw_evidence["format_inferred_reason"] = "explicit_multiday_series_name"
        elif (
            _is_full_senior_international(name, tournament, category)
            and parsed_balls
            and max(parsed_balls) > 300
        ):
            match_format = "TEST"
            raw_evidence["format_inferred_reason"] = "blank_format_international_exceeds_50_overs"
    now_utc = fetched_at or datetime.now(timezone.utc)
    result_summary = status_text if validation.status in {"completed", "abandoned"} else None
    raw_evidence["scheduled_has_time"] = scheduled_has_time
    if match_number_label is not None:
        raw_evidence["match_number_label"] = match_number_label
    if series_match_number is not None:
        raw_evidence["series_match_number"] = series_match_number
    if series_total_matches is not None:
        raw_evidence["series_total_matches"] = series_total_matches

    return ExternalMatch(
        id=f"{provider}:{raw_id}",
        provider=provider,
        provider_match_id=raw_id,
        name=name,
        match_status=validation.status,
        status_text=status_text,
        match_format=match_format,
        category=category,
        is_womens=is_womens,
        tournament_name=tournament,
        country=None,
        venue=None,
        scheduled_at=scheduled_at,
        home_team=home_team,
        away_team=away_team,
        scores=tuple(scores),
        target_runs=None,
        toss_info=None,
        result_summary=result_summary,
        winner=None,
        source_updated_at=now_utc,
        source_endpoint="cricScore",
        last_provider_fetch_at=now_utc,
        last_successful_sync_at=now_utc,
        provider_updated_at=None,
        is_stale=False,
        status_confidence=validation.confidence,
        status_reason=validation.reason,
        match_number_label=match_number_label,
        series_match_number=series_match_number,
        series_total_matches=series_total_matches,
        series_display_label=match_number_label,
        scheduled_has_time=scheduled_has_time,
        raw_status=raw_evidence,
    )


def _normalize_team(name: str | None, short_name: str | None, logo_url: str | None) -> ExternalTeam:
    if is_placeholder_team_name(name):
        return ExternalTeam(name="TBD", short_name=None, logo_url=None, is_placeholder=True)
    return ExternalTeam(name=name or "TBD", short_name=short_name, logo_url=logo_url, is_placeholder=False)


def _build_teams(raw: dict[str, Any]) -> tuple[ExternalTeam, ExternalTeam]:
    team_info_raw = raw.get("teamInfo")
    parsed_info: list[ExternalTeam] = []
    if isinstance(team_info_raw, list):
        for item in team_info_raw[:2]:
            if not isinstance(item, dict):
                continue
            name = clean_text(item.get("name"), max_len=120)
            short = clean_text(item.get("shortname"), max_len=24)
            logo = safe_https_url(item.get("img"))
            parsed_info.append(_normalize_team(name, short, logo))

    if len(parsed_info) == 2:
        return parsed_info[0], parsed_info[1]

    teams_raw = raw.get("teams")
    names: list[str | None] = []
    if isinstance(teams_raw, list):
        for item in teams_raw[:2]:
            names.append(clean_text(item, max_len=120))

    def _merge(idx: int) -> ExternalTeam:
        if idx < len(parsed_info):
            return parsed_info[idx]
        raw_name = names[idx] if idx < len(names) else None
        return _normalize_team(raw_name, None, None)

    return _merge(0), _merge(1)


def normalize_cricketdata_match(
    raw: Any,
    *,
    provider: str = "cricketdata",
    source_endpoint: str = "currentMatches",
    fetched_at: datetime | None = None,
) -> ExternalMatch | None:
    """Validate and normalize one match entry from CricketData.org v1."""
    if not isinstance(raw, dict):
        return None
    raw_id = clean_text(raw.get("id"), max_len=120)
    if not raw_id:
        return None

    name = clean_text(raw.get("name"), max_len=240) or f"Match {raw_id}"
    status_text = clean_text(raw.get("status"), max_len=240)
    match_type_raw = clean_text(raw.get("matchType"), max_len=40)

    raw_series = clean_text(raw.get("series"), max_len=180)
    tournament = clean_tournament_name(raw_series, name)
    match_number_label, series_match_number, series_total_matches = extract_series_match_metadata(
        raw_series,
        name,
    )

    venue = clean_text(raw.get("venue"), max_len=200)
    country = infer_country(venue, name)
    home_team, away_team = _build_teams(raw)
    category = infer_category(
        name,
        tournament,
        match_type_raw,
        home_team_name=home_team.name,
        away_team_name=away_team.name,
    )
    match_format = normalize_format(match_type_raw, category=category)
    is_womens = bool(_WOMENS_RE.search(f"{name} {tournament or ''}"))
    scheduled_at, scheduled_has_time = parse_utc_datetime_with_precision(
        raw.get("dateTimeGMT"),
        raw.get("date"),
    )

    scores: list[ExternalInningsScore] = []
    score_raw = raw.get("score")
    if isinstance(score_raw, list):
        for entry in score_raw[:6]:
            if not isinstance(entry, dict):
                continue
            inning_label = clean_text(entry.get("inning"), max_len=120) or "Innings"
            overs_val = entry.get("o")
            overs_str = str(overs_val) if overs_val is not None and not isinstance(overs_val, bool) else None
            scores.append(
                ExternalInningsScore(
                    inning=inning_label,
                    runs=safe_int(entry.get("r")),
                    wickets=safe_int(entry.get("w")),
                    overs=overs_str,
                )
            )

    raw_started = raw.get("matchStarted") if isinstance(raw.get("matchStarted"), bool) else None
    raw_ended = raw.get("matchEnded") if isinstance(raw.get("matchEnded"), bool) else None
    validation = validate_match_status(
        status_text=status_text,
        match_started=raw_started,
        match_ended=raw_ended,
        provider_ms=None,
        has_scores=len(scores) > 0,
        has_scheduled_at=scheduled_at is not None,
        both_teams_placeholder=(home_team.is_placeholder and away_team.is_placeholder),
        source_endpoint=source_endpoint,
    )
    raw_evidence = dict(validation.raw_evidence)
    if match_type_raw:
        raw_evidence["provider_match_type"] = match_type_raw
    odi_reason = _infer_odi_reason(
        name=name,
        tournament=tournament,
        category=category,
        match_status=validation.status,
        status_text=status_text,
        scores=scores,
        raw_format=match_type_raw,
        current_format=match_format,
    )
    if odi_reason is not None:
        match_format = "ODI"
        raw_evidence["format_inferred_reason"] = odi_reason
        if odi_reason == "blank_format_completed_50_over_international":
            raw_evidence["format_inferred_from_50_overs"] = True
    elif match_format == "OTHER" and not (match_type_raw or "").strip():
        # Infer TEST strictly from explicit multi-day/Test series cues or senior intl >50-over (>300 balls) innings.
        combined_md = f"{name} {tournament or ''}"
        parsed_balls = [v for s in scores if (v := _parse_overs_to_balls(s.overs)) is not None]
        if _EXPLICIT_MULTIDAY_CUE_RE.search(combined_md):
            match_format = "TEST"
            raw_evidence["format_inferred_reason"] = "explicit_multiday_series_name"
        elif (
            _is_full_senior_international(name, tournament, category)
            and parsed_balls
            and max(parsed_balls) > 300
        ):
            match_format = "TEST"
            raw_evidence["format_inferred_reason"] = "blank_format_international_exceeds_50_overs"
    now_utc = fetched_at or datetime.now(timezone.utc)

    toss_winner = clean_text(raw.get("tossWinner"), max_len=120)
    toss_choice = clean_text(raw.get("tossChoice"), max_len=40)
    toss_info = f"{toss_winner} elected to {toss_choice}" if toss_winner and toss_choice else toss_winner
    winner = clean_text(raw.get("matchWinner"), max_len=120)
    result_summary = status_text if validation.status in {"completed", "abandoned"} else None
    raw_evidence["scheduled_has_time"] = scheduled_has_time
    if match_number_label is not None:
        raw_evidence["match_number_label"] = match_number_label
    if series_match_number is not None:
        raw_evidence["series_match_number"] = series_match_number
    if series_total_matches is not None:
        raw_evidence["series_total_matches"] = series_total_matches

    return ExternalMatch(
        id=f"{provider}:{raw_id}",
        provider=provider,
        provider_match_id=raw_id,
        name=name,
        match_status=validation.status,
        status_text=status_text,
        match_format=match_format,
        category=category,
        is_womens=is_womens,
        tournament_name=tournament,
        country=country,
        venue=venue,
        scheduled_at=scheduled_at,
        home_team=home_team,
        away_team=away_team,
        scores=tuple(scores),
        target_runs=safe_int(raw.get("target")),
        toss_info=toss_info,
        result_summary=result_summary,
        winner=winner,
        source_updated_at=now_utc,
        source_endpoint=source_endpoint,
        last_provider_fetch_at=now_utc,
        last_successful_sync_at=now_utc,
        provider_updated_at=None,
        is_stale=False,
        status_confidence=validation.confidence,
        status_reason=validation.reason,
        match_number_label=match_number_label,
        series_match_number=series_match_number,
        series_total_matches=series_total_matches,
        series_display_label=match_number_label,
        scheduled_has_time=scheduled_has_time,
        raw_status=raw_evidence,
    )


def _first_present(mapping: dict[str, Any], *keys: str) -> Any:
    """Return the first non-None key value, preserving valid zeroes like 0 runs or 0.0 ov."""
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _format_fow_item(item: Any) -> str | None:
    if isinstance(item, str):
        return clean_text(item, max_len=160)
    if isinstance(item, dict):
        wkt = safe_int(_first_present(item, "wicket", "w"))
        score = safe_int(_first_present(item, "score", "runs", "r"))
        over = _first_present(item, "over", "o")
        batter_raw = item.get("batsman") or item.get("batter") or item.get("player")
        bname = clean_text(
            batter_raw.get("name") if isinstance(batter_raw, dict) else batter_raw,
            max_len=80,
        )
        head = f"{wkt}-{score}" if wkt is not None and score is not None else (f"{score}" if score is not None else None)
        parts = [p for p in (head, bname, f"{over} ov" if over is not None and not isinstance(over, bool) else None) if p]
        if parts:
            return clean_text(" ".join(parts), max_len=160)
    return None


def _format_partnership_item(item: Any) -> str | None:
    if isinstance(item, str):
        return clean_text(item, max_len=180)
    if isinstance(item, dict):
        desc = clean_text(item.get("description") or item.get("summary") or item.get("text"), max_len=180)
        if desc:
            return desc
        b1 = item.get("batsman1") or item.get("batter1")
        b2 = item.get("batsman2") or item.get("batter2")
        n1 = clean_text(b1.get("name") if isinstance(b1, dict) else b1, max_len=60)
        n2 = clean_text(b2.get("name") if isinstance(b2, dict) else b2, max_len=60)
        runs = safe_int(item.get("runs") if "runs" in item else item.get("r"))
        balls = safe_int(item.get("balls") if "balls" in item else item.get("b"))
        wkt = safe_int(item.get("wicket"))
        if runs is not None or (n1 and n2):
            prefix = f"Wkt {wkt}: " if wkt is not None else ""
            score = f"{runs} ({balls})" if runs is not None and balls is not None else (f"{runs}" if runs is not None else "")
            names = f" — {n1} & {n2}" if n1 and n2 else ""
            return clean_text(f"{prefix}{score}{names}".strip(" —"), max_len=180)
    return None


def normalize_cricketdata_scorecard(
    raw: Any,
    *,
    provider: str = "cricketdata",
    fallback_match_id: str,
) -> tuple[ExternalMatchScorecard, ExternalMatch | None]:
    """Normalize a match_scorecard response safely without inventing missing lines."""
    if not isinstance(raw, dict):
        return (
            ExternalMatchScorecard(
                match_id=f"{provider}:{fallback_match_id}",
                provider=provider,
                provider_match_id=fallback_match_id,
                fetched_at=datetime.now(timezone.utc),
            ),
            None,
        )

    match = normalize_cricketdata_match(
        raw,
        provider=provider,
        source_endpoint="match_scorecard",
    )
    resolved_id = match.provider_match_id if match else fallback_match_id

    innings_out: list[ExternalScorecardInnings] = []
    partnerships_list: list[str] = []
    scorecard_raw = raw.get("scorecard")
    if isinstance(scorecard_raw, list):
        for sc in scorecard_raw[:10]:
            if not isinstance(sc, dict):
                continue
            label = clean_text(sc.get("inning"), max_len=140) or "Innings"

            batting_out: list[ExternalBattingEntry] = []
            if isinstance(sc.get("batting"), list):
                for bat in sc["batting"]:
                    if not isinstance(bat, dict):
                        continue
                    batsman_obj = bat.get("batsman") or bat.get("batter") or bat.get("player")
                    pname = clean_text(
                        batsman_obj.get("name") if isinstance(batsman_obj, dict) else batsman_obj,
                        max_len=120,
                    )
                    if not pname:
                        continue
                    batting_out.append(
                        ExternalBattingEntry(
                            player_name=pname,
                            dismissal=clean_text(
                                bat.get("dismissal-text") or bat.get("dismissal") or bat.get("dismissalText"),
                                max_len=140,
                            ),
                            runs=safe_int(bat.get("r") if "r" in bat else bat.get("runs")),
                            balls=safe_int(bat.get("b") if "b" in bat else bat.get("balls")),
                            fours=safe_int(bat.get("4s") if "4s" in bat else bat.get("fours")),
                            sixes=safe_int(bat.get("6s") if "6s" in bat else bat.get("sixes")),
                            strike_rate=safe_float(
                                bat.get("sr") if "sr" in bat else (bat.get("strike_rate") if "strike_rate" in bat else bat.get("strikeRate"))
                            ),
                            provider_player_id=clean_text(batsman_obj.get("id"), max_len=120) if isinstance(batsman_obj, dict) else None,
                        )
                    )

            bowling_out: list[ExternalBowlingEntry] = []
            if isinstance(sc.get("bowling"), list):
                for bowl in sc["bowling"]:
                    if not isinstance(bowl, dict):
                        continue
                    bowler_obj = bowl.get("bowler") or bowl.get("player")
                    bname = clean_text(
                        bowler_obj.get("name") if isinstance(bowler_obj, dict) else bowler_obj,
                        max_len=120,
                    )
                    if not bname:
                        continue
                    ov_raw = bowl.get("o") if "o" in bowl else bowl.get("overs")
                    # Never confuse 'w' (wickets) with 'wd' (wides).
                    wides_raw = bowl.get("wd") if "wd" in bowl else bowl.get("wides")
                    nb_raw = bowl.get("nb") if "nb" in bowl else (bowl.get("noballs") if "noballs" in bowl else bowl.get("no_balls"))
                    bowling_out.append(
                        ExternalBowlingEntry(
                            player_name=bname,
                            overs=str(ov_raw) if ov_raw is not None and not isinstance(ov_raw, bool) else None,
                            maidens=safe_int(bowl.get("m") if "m" in bowl else bowl.get("maidens")),
                            runs=safe_int(bowl.get("r") if "r" in bowl else bowl.get("runs")),
                            wickets=safe_int(bowl.get("w") if "w" in bowl else bowl.get("wickets")),
                            economy=safe_float(bowl.get("eco") if "eco" in bowl else bowl.get("economy")),
                            wides=safe_int(wides_raw),
                            no_balls=safe_int(nb_raw),
                            provider_player_id=clean_text(bowler_obj.get("id"), max_len=120) if isinstance(bowler_obj, dict) else None,
                        )
                    )

            fow_out: list[ExternalFallOfWicket] = []
            if isinstance(sc.get("fow"), list):
                for item in sc["fow"][:15]:
                    txt = _format_fow_item(item)
                    if txt:
                        fow_out.append(ExternalFallOfWicket(label=txt))

            if isinstance(sc.get("partnerships"), list):
                for item in sc["partnerships"][:15]:
                    pt = _format_partnership_item(item)
                    if pt:
                        partnerships_list.append(pt)

            extras_obj = sc.get("extras") if isinstance(sc.get("extras"), dict) else sc.get("extras_data")
            extras_total: int | None = None
            extras_detail: str | None = None
            if isinstance(extras_obj, dict):
                extras_total = safe_int(extras_obj.get("r") if "r" in extras_obj else extras_obj.get("total"))
                parts = []
                for keys, lbl in (
                    (("wd", "w", "wides"), "wd"),
                    (("nb", "noballs", "no_balls"), "nb"),
                    (("b", "byes"), "b"),
                    (("lb", "legbyes", "leg_byes"), "lb"),
                    (("p", "penalties"), "p"),
                ):
                    val = None
                    for k in keys:
                        if k in extras_obj:
                            val = safe_int(extras_obj.get(k))
                            break
                    if val is not None and val > 0:
                        parts.append(f"{lbl} {val}")
                extras_detail = ", ".join(parts) if parts else None

            totals_obj = sc.get("totals")
            total_summary: str | None = None
            if isinstance(totals_obj, dict):
                tr = safe_int(totals_obj.get("R") if "R" in totals_obj else (totals_obj.get("r") if "r" in totals_obj else totals_obj.get("runs")))
                tw = safe_int(totals_obj.get("W") if "W" in totals_obj else (totals_obj.get("w") if "w" in totals_obj else totals_obj.get("wickets")))
                to = totals_obj.get("O") if "O" in totals_obj else (totals_obj.get("o") if "o" in totals_obj else totals_obj.get("overs"))
                if tr is not None:
                    total_summary = (
                        f"{tr}"
                        + (f"/{tw}" if tw is not None else "")
                        + (f" ({to} ov)" if to is not None and not isinstance(to, bool) else "")
                    )

            innings_out.append(
                ExternalScorecardInnings(
                    inning=label,
                    batting=tuple(batting_out),
                    bowling=tuple(bowling_out),
                    extras_total=extras_total,
                    extras_detail=extras_detail,
                    total_summary=total_summary,
                    fall_of_wickets=tuple(fow_out),
                )
            )

    # Free-tier CricketData.org match_scorecard does not guarantee ball-by-ball or partnerships.
    bbb_raw = raw.get("bbb")
    bbb_list: list[str] = []
    if isinstance(bbb_raw, list):
        for item in bbb_raw[:120]:
            if isinstance(item, str):
                cleaned = clean_text(item, max_len=240)
                if cleaned:
                    bbb_list.append(cleaned)
            elif isinstance(item, dict):
                text_val = clean_text(item.get("commentary") or item.get("text"), max_len=240)
                if text_val:
                    ov_raw = _first_present(item, "over", "o")
                    ball_raw = _first_present(item, "ball", "b")
                    prefix = ""
                    if ov_raw is not None and not isinstance(ov_raw, bool):
                        prefix = f"{ov_raw}.{ball_raw}" if ball_raw is not None and not isinstance(ball_raw, bool) and "." not in str(ov_raw) else str(ov_raw)
                    ts_val = clean_text(item.get("timestamp") or item.get("dateTimeGMT"), max_len=40)
                    parts = [p for p in (f"{prefix} ov" if prefix else None, text_val, f"[{ts_val}]" if ts_val else None) if p]
                    cleaned = clean_text(" — ".join(parts), max_len=240)
                    if cleaned:
                        bbb_list.append(cleaned)

    partnerships_raw = raw.get("partnerships")
    if isinstance(partnerships_raw, list):
        for item in partnerships_raw[:20]:
            pt = _format_partnership_item(item)
            if pt and pt not in partnerships_list:
                partnerships_list.append(pt)

    potm_raw = raw.get("playerOfTheMatch") or raw.get("player_of_the_match") or raw.get("manOfTheMatch")
    player_of_the_match = (
        clean_text(potm_raw.get("name") if isinstance(potm_raw, dict) else potm_raw, max_len=120)
        if potm_raw
        else None
    )

    return (
        ExternalMatchScorecard(
            match_id=f"{provider}:{resolved_id}",
            provider=provider,
            provider_match_id=resolved_id,
            innings=tuple(innings_out),
            partnerships=tuple(partnerships_list),
            ball_by_ball_available=len(bbb_list) > 0,
            ball_by_ball=tuple(bbb_list),
            toss_info=match.toss_info if match else None,
            result_summary=match.result_summary if match else None,
            winner=match.winner if match else None,
            player_of_the_match=player_of_the_match,
            fetched_at=datetime.now(timezone.utc),
        ),
        match,
    )
