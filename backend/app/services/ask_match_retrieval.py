"""Match-aware grounded retrieval and deterministic scorecard analytics for Ask Match AI.

Principles:
- Strictly zero external provider HTTP calls and zero LLM arithmetic.
- Searches ALL verified matches in CricketData cache AND bounded indexed rows in PostgreSQL
  public.matches / innings / balls (never queries unapplied migration 0007 tables).
- Extracts team aliases, dates (IST), series/format/innings hints, player names, and stat intent.
- Detects ambiguous multi-match queries and asks the user to choose instead of guessing.
- Computes accurate facts deterministically (ties, bowler-only wickets, authoritative totals
  including extras, official results only, honest missing-data messages).
- Gemini phrases verified facts only; Gemini outages never block deterministic answers.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Literal

from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from app.core.config import Settings
from app.core.timezone import ist_date_iso, ist_today_iso, to_ist
from app.db.session import DatabaseUnavailableError
from app.models.ball import Ball
from app.models.innings import Innings
from app.models.match import Match
from app.models.team import Team
from app.services.cricket_data.base import (
    ExternalBattingEntry,
    ExternalBowlingEntry,
    ExternalMatch,
    ExternalMatchScorecard,
)
from app.services.cricket_data.persistence import (
    external_tables_exist,
    load_external_scorecard_by_match_id,
    search_persisted_external_matches,
)
from app.services.cricket_data.platform_service import CANONICAL_FRANCHISE_MAP
from app.services.cricket_data.sync_service import (
    CricketDataSyncService,
    deduplicate_cross_provider_matches,
    is_publicly_visible_provider_match,
)
from app.services.scorecard import calculate_innings_scorecards, calculate_scorecard

QueryIntent = Literal[
    "schedule_query",
    "match_result",
    "highest_run_scorer",
    "highest_wicket_taker",
    "team_total",
    "player_stats",
    "highest_partnership",
    "innings_summary",
    "current_score",
    "extras",
    "target_rrr",
    "general_match",
]

# Unambiguous team/country names and franchise names mapped to normalized canonical text.
_TEAM_SYNONYMS: dict[str, str] = {
    "india": "india",
    "sri lanka": "sri lanka",
    "australia": "australia",
    "england": "england",
    "pakistan": "pakistan",
    "south africa": "south africa",
    "new zealand": "new zealand",
    "bangladesh": "bangladesh",
    "west indies": "west indies",
    "afghanistan": "afghanistan",
    "zimbabwe": "zimbabwe",
    "ireland": "ireland",
    "scotland": "scotland",
    "netherlands": "netherlands",
    "nepal": "nepal",
    "united states": "united states",
    "united arab emirates": "united arab emirates",
    "oman": "oman",
    "namibia": "namibia",
    "thailand": "thailand",
    "uzbekistan": "uzbekistan",
    "singapore": "singapore",
    "philippines": "philippines",
    "bhutan": "bhutan",
    "malaysia": "malaysia",
    "hong kong": "hong kong",
    "canada": "canada",
    "kenya": "kenya",
    "uganda": "uganda",
    "papua new guinea": "papua new guinea",
    "jersey": "jersey",
    "bermuda": "bermuda",
    "japan": "japan",
    "bahrain": "bahrain",
    "kuwait": "kuwait",
    "qatar": "qatar",
    "indonesia": "indonesia",
    "germany": "germany",
    "italy": "italy",
    "denmark": "denmark",
    "nigeria": "nigeria",
    "tanzania": "tanzania",
    "rwanda": "rwanda",
    "samoa": "samoa",
    "vanuatu": "vanuatu",
}

for _alias_key, (_cid, _cname, _cshort, _ccountry) in CANONICAL_FRANCHISE_MAP.items():
    _TEAM_SYNONYMS[_alias_key] = _cname.lower()

# Short codes matched case-sensitively (uppercase) or in clear cricket context to avoid English collisions.
_SHORT_CODE_TEAMS: dict[str, str] = {
    "IND": "india",
    "SL": "sri lanka",
    "AUS": "australia",
    "ENG": "england",
    "PAK": "pakistan",
    "SA": "south africa",
    "NZ": "new zealand",
    "BAN": "bangladesh",
    "WI": "west indies",
    "AFG": "afghanistan",
    "ZIM": "zimbabwe",
    "IRE": "ireland",
    "SCO": "scotland",
    "NED": "netherlands",
    "NEP": "nepal",
    "USA": "united states",
    "UAE": "united arab emirates",
    "NAM": "namibia",
    "THA": "thailand",
    "UZB": "uzbekistan",
    "PNG": "papua new guinea",
    "CSK": "chennai super kings",
    "MI": "mumbai indians",
    "RCB": "royal challengers bengaluru",
    "KKR": "kolkata knight riders",
    "SRH": "sunrisers hyderabad",
    "RR": "rajasthan royals",
    "DC": "delhi capitals",
    "PBKS": "punjab kings",
    "KXIP": "punjab kings",
    "GT": "gujarat titans",
    "LSG": "lucknow super giants",
}

_MONTHS: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_SERIES_KEYWORDS = (
    "vijay hazare",
    "ranji",
    "syed mushtaq ali",
    "duleep",
    "indian premier league",
    "ipl",
    "big bash",
    "bbl",
    "psl",
    "sa20",
    "ilt20",
    "cpl",
    "the hundred",
    "world cup",
    "champions trophy",
    "asia cup",
    "ashes",
    "tri-series",
    "tri series",
    "wpl",
    "wbbl",
    "super smash",
    "ford trophy",
    "sheffield shield",
    "plunket shield",
)

_NON_BOWLER_DISMISSALS = (
    "run out",
    "run_out",
    "retired hurt",
    "retired_hurt",
    "retired out",
    "retired_out",
    "obstructing the field",
    "obstructing_field",
    "timed out",
    "timed_out",
    "handled the ball",
    "handled_ball",
    "absent hurt",
    "absent_hurt",
    "not out",
    "not_out",
    "did not bat",
)

_UNSUPPORTED_EXTERNAL_TOPICS = re.compile(
    r"\b(icc ranking|official ranking|career (?:runs|wickets|average|stats)|weather|pitch report|"
    r"head[- ]to[- ]head history|net worth|age of|date of birth|biography|injury update|live odds|betting)\b",
    re.IGNORECASE,
)

_ORDINAL_WORDS: dict[str, int] = {
    "first": 1, "1st": 1,
    "second": 2, "2nd": 2,
    "third": 3, "3rd": 3,
    "fourth": 4, "4th": 4,
}

_SCHEDULE_QUERY_RE = re.compile(
    r"\b(schedule|fixtures?|lineup of matches|"
    r"(?:today|tomorrow|yesterday)(?:'s|’s|s)?\s+(?:cricket\s+)?(?:matches?|games?|fixtures?|schedule)|"
    r"(?:matches?|games?|fixtures?)\s+(?:today|tomorrow|yesterday|happening|scheduled|live|right now)|"
    r"(?:matches?|games?|fixtures?)\s+(?:on|for|in)\b|"
    r"who(?:'s| is| are)\s+playing|"
    r"what(?:'s| are)\s+(?:the\s+)?(?:cricket\s+)?(?:matches?|games?|fixtures?)|"
    r"what\s+(?:cricket\s+)?(?:matches?|games?|fixtures?)\s+are\b|"
    r"any\s+(?:cricket\s+)?(?:matches?|games?|fixtures?)|"
    r"which\s+(?:cricket\s+)?(?:matches?|games?|fixtures?)|"
    r"show\s+(?:me\s+)?(?:(?:today|tomorrow|yesterday)(?:'s|’s|s)?\s+|live\s+)?(?:cricket\s+)?(?:matches?|games?|fixtures?|schedule)|"
    r"list\s+(?:the\s+)?(?:cricket\s+)?(?:matches?|games?|fixtures?|schedule)|"
    r"live\s+(?:cricket\s+)?(?:matches?|games?|fixtures?))\b",
    re.IGNORECASE,
)

_SCHEDULE_LIVE_ONLY_RE = re.compile(
    r"\b(live(?:\s+right\s+now|\s+now)?|happening\s+(?:right\s+)?now|currently\s+playing|in\s+progress)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedCricketQuery:
    raw_question: str
    teams: tuple[str, ...] = ()
    exact_dates: tuple[str, ...] = ()
    month_days: tuple[tuple[int, int], ...] = ()
    series_hints: tuple[str, ...] = ()
    match_format: str | None = None
    is_womens: bool | None = None
    match_number: int | None = None
    innings_number: int | None = None
    player_query: str | None = None
    intent: QueryIntent = "general_match"
    is_unsupported_topic: bool = False


@dataclass(frozen=True)
class NormalizedBatterStat:
    name: str
    team: str | None
    innings_number: int
    innings_label: str
    runs: int
    balls: int | None
    fours: int | None
    sixes: int | None
    strike_rate: float | None
    dismissal: str | None


@dataclass(frozen=True)
class NormalizedBowlerStat:
    name: str
    team: str | None
    innings_number: int
    innings_label: str
    wickets: int
    runs: int | None
    overs: str | None
    maidens: int | None
    economy: float | None


@dataclass(frozen=True)
class NormalizedInningsRecord:
    innings_number: int
    label: str
    batting_team: str | None
    total_runs: int | None
    wickets: int | None
    overs: str | None
    extras_total: int | None
    extras_detail: str | None
    target_runs: int | None
    runs_remaining: int | None
    required_run_rate: float | None
    current_striker: str | None = None
    current_non_striker: str | None = None
    current_bowler: str | None = None
    is_completed: bool = False
    batting: tuple[NormalizedBatterStat, ...] = ()
    bowling: tuple[NormalizedBowlerStat, ...] = ()
    fall_of_wickets: tuple[str, ...] = ()


@dataclass(frozen=True)
class NormalizedPartnership:
    label: str
    innings_number: int | None
    runs: int | None
    balls: int | None


@dataclass(frozen=True)
class UnifiedMatchRecord:
    id: str
    source: Literal["provider", "database"]
    name: str
    home_team: str
    away_team: str
    home_short: str | None
    away_short: str | None
    tournament_name: str | None
    match_format: str | None
    is_womens: bool
    match_status: str
    status_text: str | None
    result_summary: str | None
    winner: str | None
    toss_info: str | None
    venue: str | None
    scheduled_at: datetime | None
    scheduled_has_time: bool
    series_display_label: str | None
    provider_match_id: str | None
    player_of_the_match: str | None
    innings: tuple[NormalizedInningsRecord, ...] = ()
    partnerships: tuple[NormalizedPartnership, ...] = ()
    scorecard_available: bool = False
    ball_record_count: int = 0
    is_stale: bool = False
    freshness_status: str = "UNKNOWN"
    attribution: str = "Data powered by CricketData.org"


@dataclass
class AskRetrievalOutcome:
    response_status: Literal["answered", "ambiguous", "insufficient_data"]
    deterministic_answer: str
    selected_match: UnifiedMatchRecord | None = None
    candidate_matches: list[dict[str, Any]] = field(default_factory=list)
    supporting_facts: list[str] = field(default_factory=list)
    unavailable_details: list[str] = field(default_factory=list)
    grounded_records_used: int = 0
    provider_matches_searched: int = 0
    db_matches_searched: int = 0
    scorecards_checked: int = 0
    used_ball_records: bool = False
    attribution: str = "Data powered by CricketData.org"
    can_use_gemini_phrasing: bool = False


def is_bowler_wicket_dismissal(dismissal_or_type: str | None) -> bool:
    """Return False for run-outs, retired hurt/out, obstructing field, timed out, etc."""
    if not dismissal_or_type:
        return True
    low = dismissal_or_type.strip().lower()
    if not low:
        return True
    return not any(token in low for token in _NON_BOWLER_DISMISSALS)


def _format_ist_display(dt: datetime | None, *, has_time: bool = True) -> str | None:
    if dt is None:
        return None
    ist_dt = to_ist(dt)
    date_part = ist_dt.strftime("%d %b %Y").lstrip("0")
    if not has_time:
        return date_part
    time_part = ist_dt.strftime("%I:%M %p")
    return f"{date_part} · {time_part} IST"


def _extract_team_from_inning_label(label: str, home_team: str, away_team: str) -> str | None:
    cleaned = re.sub(r"\s+inning(?:s)?\s*\d*.*$", "", label, flags=re.IGNORECASE).strip()
    low = cleaned.lower()
    home_l = home_team.lower()
    away_l = away_team.lower()
    if home_l and (low == home_l or low.startswith(home_l)):
        return home_team
    if away_l and (low == away_l or low.startswith(away_l)):
        return away_team
    return cleaned or None


def _parse_team_mentions(question: str) -> tuple[str, ...]:
    low = question.lower()
    found: list[tuple[int, str]] = []
    seen: set[str] = set()

    # Check longest canonical names/aliases first so "sri lanka" wins over substrings.
    for alias in sorted(_TEAM_SYNONYMS, key=len, reverse=True):
        if len(alias) < 3:
            continue
        m = re.search(rf"\b{re.escape(alias)}\b", low)
        if m:
            canonical = _TEAM_SYNONYMS[alias]
            if canonical not in seen:
                seen.add(canonical)
                found.append((m.start(), canonical))

    # Match uppercase short codes (e.g. IND, SL, CSK, RCB, NZ, SA) cleanly without false positives.
    for code, canonical in _SHORT_CODE_TEAMS.items():
        if canonical in seen:
            continue
        m = re.search(rf"\b{re.escape(code)}\b", question)
        if m:
            seen.add(canonical)
            found.append((m.start(), canonical))

    # Also allow lowercase short codes strictly inside "X vs Y" patterns.
    vs_match = re.search(r"\b([a-z]{2,5})\s+(?:vs|v)\s+([a-z]{2,5})\b", low)
    if vs_match:
        for grp in (vs_match.group(1), vs_match.group(2)):
            canonical = _SHORT_CODE_TEAMS.get(grp.upper())
            if canonical and canonical not in seen:
                seen.add(canonical)
                found.append((vs_match.start(), canonical))

    found.sort(key=lambda item: item[0])
    return tuple(name for _, name in found[:4])


def _parse_date_mentions(
    question: str,
    *,
    now: datetime | None = None,
) -> tuple[tuple[str, ...], tuple[tuple[int, int], ...]]:
    low = question.lower()
    exact_dates: list[str] = []
    month_days: list[tuple[int, int]] = []

    today_str = ist_today_iso(now)
    today_dt = datetime.fromisoformat(today_str)
    if re.search(r"\btoday\b", low):
        exact_dates.append(today_str)
    if re.search(r"\btomorrow\b", low):
        iso = (today_dt + timedelta(days=1)).date().isoformat()
        if iso not in exact_dates:
            exact_dates.append(iso)
    if re.search(r"\byesterday\b", low):
        iso = (today_dt - timedelta(days=1)).date().isoformat()
        if iso not in exact_dates:
            exact_dates.append(iso)

    for m in re.finditer(r"\b(20\d{2})-(\d{2})-(\d{2})\b", low):
        iso = m.group(0)
        if iso not in exact_dates:
            exact_dates.append(iso)

    for m in re.finditer(r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b", low):
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= month <= 12 and 1 <= day <= 31:
            iso = f"{year:04d}-{month:02d}-{day:02d}"
            if iso not in exact_dates:
                exact_dates.append(iso)

    month_alt = "|".join(_MONTHS.keys())
    # "22 Dec 2026" or "22 December"
    for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({month_alt})(?:,?\s+(20\d{{2}}))?\b", low):
        day = int(m.group(1))
        month = _MONTHS[m.group(2)]
        year_s = m.group(3)
        if not (1 <= day <= 31):
            continue
        if year_s:
            iso = f"{int(year_s):04d}-{month:02d}-{day:02d}"
            if iso not in exact_dates:
                exact_dates.append(iso)
        elif (month, day) not in month_days:
            month_days.append((month, day))

    # "Dec 22, 2026" or "December 22"
    for m in re.finditer(rf"\b({month_alt})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(20\d{{2}}))?\b", low):
        month = _MONTHS[m.group(1)]
        day = int(m.group(2))
        year_s = m.group(3)
        if not (1 <= day <= 31):
            continue
        if year_s:
            iso = f"{int(year_s):04d}-{month:02d}-{day:02d}"
            if iso not in exact_dates:
                exact_dates.append(iso)
        elif (month, day) not in month_days:
            month_days.append((month, day))

    return tuple(exact_dates), tuple(month_days)


def _extract_player_query(question: str, known_teams: tuple[str, ...]) -> str | None:
    low = " ".join(question.strip().lower().split())
    candidates: list[str] = []
    patterns = (
        r"how (?:many runs|much) did ([a-z][a-z\s.'-]{1,40}?)\s+(?:score|make|get|hit)\b",
        r"how many wickets did ([a-z][a-z\s.'-]{1,40}?)\s+(?:take|pick|get|claim)\b",
        r"what (?:did|was) ([a-z][a-z\s.'-]{1,40}?)(?:'s|’s)\s+(?:score|runs|wickets|figures|stats|batting|bowling)\b",
        r"(?:runs|wickets|stats|score|figures) (?:for|of) ([a-z][a-z\s.'-]{1,40}?)(?:\s+in\b|\s+against\b|\s+vs\b|\s+on\b|\?|$)",
    )
    for pat in patterns:
        m = re.search(pat, low)
        if m:
            raw = m.group(1).strip(" .,'\"?")
            # Remove trailing stopwords or leading "the"
            raw = re.sub(r"^(?:the|batter|batsman|bowler|player)\s+", "", raw).strip()
            raw = re.sub(r"\s+(?:total|score|runs|wickets)$", "", raw).strip()
            if raw and len(raw) >= 3 and raw not in known_teams:
                # Reject generic pronouns/words
                if raw not in {"they", "he", "she", "them", "team", "india", "match", "who", "highest", "most", "first", "second"}:
                    candidates.append(raw)
    return candidates[0] if candidates else None


def parse_cricket_question(question: str, *, now: datetime | None = None) -> ParsedCricketQuery:
    """Extract structured match, date, series, player, innings, and stat intent from free text."""
    cleaned = " ".join(question.strip().split())
    low = cleaned.lower()

    teams = _parse_team_mentions(cleaned)
    exact_dates, month_days = _parse_date_mentions(cleaned, now=now)
    series_hints = tuple(kw for kw in _SERIES_KEYWORDS if kw in low)

    match_format: str | None = None
    if re.search(r"\bt20is?\b|\bt20\b", low):
        match_format = "T20"
    elif re.search(r"\b(?:odis?|one[- ]day)\b", low):
        match_format = "ODI"
    elif re.search(r"\blist\s*a\b", low):
        match_format = "LIST_A"
    elif re.search(r"\btests?\b", low):
        match_format = "TEST"
    elif re.search(r"\bt10\b", low):
        match_format = "T10"

    is_womens: bool | None = None
    if re.search(r"\b(women|women's|womens|wpl|wbbl)\b", low):
        is_womens = True
    elif re.search(r"\b(men|men's|mens)\b", low):
        is_womens = False

    match_number: int | None = None
    mn = re.search(r"\b(\d+)(?:st|nd|rd|th)\s+(?:match|t20i?|odi|test)\b|\bmatch\s+(\d+)\b", low)
    if mn:
        val = int(mn.group(1) or mn.group(2))
        if 1 <= val <= 100:
            match_number = val

    innings_number: int | None = None
    inn_m = re.search(r"\b(first|1st|second|2nd|third|3rd|fourth|4th)\s+inn(?:ing|ings)?\b", low)
    if inn_m:
        innings_number = _ORDINAL_WORDS.get(inn_m.group(1))

    player_query = _extract_player_query(cleaned, teams)

    # Determine intent with highest precision first.
    intent: QueryIntent = "general_match"
    if re.search(r"\b(highest|most|top|best|leading)\s+(?:run\s*)?scorer\b|\bmost runs\b|\bwho scored the most\b|\bhighest individual score\b", low):
        intent = "highest_run_scorer"
    elif re.search(r"\b(highest|most|top|best|leading)\s+(?:wicket\s*)?taker\b|\bmost wickets\b|\bwho took the most\b|\bbest bowler\b|\btop bowler\b", low):
        intent = "highest_wicket_taker"
    elif re.search(r"\bpartnership\b", low):
        intent = "highest_partnership"
    elif player_query is not None:
        intent = "player_stats"
    elif re.search(r"\b(who won|winner|result|won by|margin|beat|defeated)\b", low):
        intent = "match_result"
    elif re.search(r"\b(what happened in|summary of|summarise|summarize)\b", low) and innings_number is not None:
        intent = "innings_summary"
    elif re.search(r"\b(first|1st|second|2nd|third|3rd|fourth|4th)\s+inn(?:ing|ings)?\b", low) and not re.search(r"\b(total|score|runs)\b", low):
        intent = "innings_summary"
    elif re.search(r"\b(total score|team total|final score|what was .* score|how many runs did .* score|total runs)\b", low):
        intent = "team_total"
    elif re.search(r"\b(current score|live score|what is the score|score right now|latest score|score now)\b", low):
        intent = "current_score"
    elif re.search(r"\bextras?\b", low):
        intent = "extras"
    elif re.search(r"\b(required run rate|rrr|target|runs needed)\b", low):
        intent = "target_rrr"
    elif re.search(r"\bscore\b", low) and teams:
        intent = "team_total"

    is_unsupported = bool(_UNSUPPORTED_EXTERNAL_TOPICS.search(low))
    if (
        intent == "general_match"
        and not is_unsupported
        and match_number is None
        and len(teams) < 2
        and (
            _SCHEDULE_QUERY_RE.search(cleaned)
            or (
                (exact_dates or month_days or series_hints)
                and re.search(r"\b(matches?|games?|fixtures?|schedule|playing)\b", low)
            )
        )
    ):
        intent = "schedule_query"

    return ParsedCricketQuery(
        raw_question=cleaned,
        teams=teams,
        exact_dates=exact_dates,
        month_days=month_days,
        series_hints=series_hints,
        match_format=match_format,
        is_womens=is_womens,
        match_number=match_number,
        innings_number=innings_number,
        player_query=player_query,
        intent=intent,
        is_unsupported_topic=is_unsupported,
    )


def _from_provider_match(
    match: ExternalMatch,
    scorecard: ExternalMatchScorecard | None,
    attribution: str,
) -> UnifiedMatchRecord:
    innings_out: list[NormalizedInningsRecord] = []
    partnerships_out: list[NormalizedPartnership] = []

    if scorecard is not None and scorecard.innings:
        for idx, sc_inn in enumerate(scorecard.innings, start=1):
            team_name = _extract_team_from_inning_label(sc_inn.inning, match.home_team.name, match.away_team.name)
            bowling_team = (
                match.away_team.name
                if team_name == match.home_team.name
                else match.home_team.name
                if team_name == match.away_team.name
                else None
            )
            total_runs: int | None = None
            wickets: int | None = None
            overs: str | None = None
            # Prefer authoritative innings total summary, then top-level score row matching this innings.
            if sc_inn.total_summary:
                tm = re.match(r"^(\d+)(?:/(\d+))?(?:\s*\(([^)]+?)(?:\s*ov)?\))?", sc_inn.total_summary.strip())
                if tm:
                    total_runs = int(tm.group(1))
                    wickets = int(tm.group(2)) if tm.group(2) is not None else 0
                    overs = tm.group(3).strip() if tm.group(3) else None
            if total_runs is None and match.scores:
                matched_score = next(
                    (s for s in match.scores if s.inning.strip().lower() == sc_inn.inning.strip().lower()),
                    None,
                )
                if matched_score is None and idx - 1 < len(match.scores):
                    matched_score = match.scores[idx - 1]
                if matched_score is not None:
                    total_runs = matched_score.runs
                    wickets = matched_score.wickets
                    overs = matched_score.overs

            bat_rows = tuple(
                NormalizedBatterStat(
                    name=b.player_name,
                    team=team_name,
                    innings_number=idx,
                    innings_label=sc_inn.inning,
                    runs=b.runs,
                    balls=b.balls,
                    fours=b.fours,
                    sixes=b.sixes,
                    strike_rate=b.strike_rate,
                    dismissal=b.dismissal,
                )
                for b in sc_inn.batting
                if isinstance(b, ExternalBattingEntry) and b.runs is not None
            )
            bowl_rows = tuple(
                NormalizedBowlerStat(
                    name=bw.player_name,
                    team=bowling_team,
                    innings_number=idx,
                    innings_label=sc_inn.inning,
                    wickets=bw.wickets,
                    runs=bw.runs,
                    overs=bw.overs,
                    maidens=bw.maidens,
                    economy=bw.economy,
                )
                for bw in sc_inn.bowling
                if isinstance(bw, ExternalBowlingEntry) and bw.wickets is not None
            )
            fow_labels = tuple(f.label for f in sc_inn.fall_of_wickets if f.label)
            innings_out.append(
                NormalizedInningsRecord(
                    innings_number=idx,
                    label=sc_inn.inning,
                    batting_team=team_name,
                    total_runs=total_runs,
                    wickets=wickets,
                    overs=overs,
                    extras_total=sc_inn.extras_total,
                    extras_detail=sc_inn.extras_detail,
                    target_runs=match.target_runs if idx == 2 else None,
                    runs_remaining=None,
                    required_run_rate=None,
                    is_completed=(match.match_status in {"completed", "abandoned"}),
                    batting=bat_rows,
                    bowling=bowl_rows,
                    fall_of_wickets=fow_labels,
                )
            )
    elif match.scores:
        for idx, s in enumerate(match.scores, start=1):
            team_name = _extract_team_from_inning_label(s.inning, match.home_team.name, match.away_team.name)
            innings_out.append(
                NormalizedInningsRecord(
                    innings_number=idx,
                    label=s.inning,
                    batting_team=team_name,
                    total_runs=s.runs,
                    wickets=s.wickets,
                    overs=s.overs,
                    extras_total=None,
                    extras_detail=None,
                    target_runs=match.target_runs if idx == 2 else None,
                    runs_remaining=None,
                    required_run_rate=None,
                    is_completed=(match.match_status in {"completed", "abandoned"}),
                )
            )

    if scorecard is not None and scorecard.partnerships:
        for pt in scorecard.partnerships:
            rm = re.search(r"\b(\d+)\s*\((\d+)\)", pt)
            runs_p = int(rm.group(1)) if rm else None
            balls_p = int(rm.group(2)) if rm else None
            partnerships_out.append(
                NormalizedPartnership(label=pt, innings_number=None, runs=runs_p, balls=balls_p)
            )

    has_detailed_sc = bool(
        scorecard is not None and any(inn.batting or inn.bowling for inn in scorecard.innings)
    )
    return UnifiedMatchRecord(
        id=match.id,
        source="provider",
        name=match.name,
        home_team=match.home_team.name,
        away_team=match.away_team.name,
        home_short=match.home_team.short_name,
        away_short=match.away_team.short_name,
        tournament_name=match.tournament_name,
        match_format=match.match_format,
        is_womens=match.is_womens,
        match_status=match.match_status,
        status_text=match.status_text,
        result_summary=(scorecard.result_summary if scorecard else None) or match.result_summary,
        winner=(scorecard.winner if scorecard else None) or match.winner,
        toss_info=(scorecard.toss_info if scorecard else None) or match.toss_info,
        venue=match.venue,
        scheduled_at=match.scheduled_at,
        scheduled_has_time=match.scheduled_has_time,
        series_display_label=match.series_display_label or match.match_number_label,
        provider_match_id=match.provider_match_id,
        player_of_the_match=scorecard.player_of_the_match if scorecard else None,
        innings=tuple(innings_out),
        partnerships=tuple(partnerships_out),
        scorecard_available=has_detailed_sc,
        ball_record_count=len(scorecard.ball_by_ball) if scorecard and scorecard.ball_by_ball_available else 0,
        is_stale=match.is_stale,
        freshness_status=match.freshness_status,
        attribution=attribution,
    )


def _fetch_db_candidate_matches(
    db: Session,
    parsed: ParsedCricketQuery,
    *,
    explicit_match_id: str | None = None,
    limit: int = 40,
) -> list[Match]:
    """Run bounded, indexed queries on public.matches without loading deliveries yet."""
    if explicit_match_id and ":" not in explicit_match_id:
        row = (
            db.scalars(
                select(Match)
                .options(
                    joinedload(Match.home_team),
                    joinedload(Match.away_team),
                    joinedload(Match.innings).joinedload(Innings.batting_team),
                    joinedload(Match.innings).joinedload(Innings.bowling_team),
                )
                .where(Match.id == explicit_match_id)
            )
            .unique()
            .first()
        )
        return [row] if row is not None else []

    stmt = (
        select(Match)
        .options(
            joinedload(Match.home_team),
            joinedload(Match.away_team),
            joinedload(Match.innings).joinedload(Innings.batting_team),
            joinedload(Match.innings).joinedload(Innings.bowling_team),
        )
        .order_by(Match.scheduled_at.desc())
        .limit(limit)
    )
    if parsed.intent == "schedule_query" and parsed.exact_dates:
        parsed_days = [datetime.fromisoformat(d).replace(tzinfo=timezone.utc) for d in parsed.exact_dates]
        # Generous outer UTC bounds; exact IST calendar date filtering happens in Python via ist_date_iso().
        min_utc = min(parsed_days) - timedelta(days=1)
        max_utc = max(parsed_days) + timedelta(days=2)
        stmt = stmt.where(
            or_(
                Match.match_status == "live",
                (Match.scheduled_at >= min_utc) & (Match.scheduled_at <= max_utc),
            )
        )
    if parsed.teams:
        team_filters = []
        for t in parsed.teams:
            pattern = f"%{t}%"
            team_filters.append(func.lower(Team.name).like(pattern))
            team_filters.append(func.lower(Team.short_name).like(pattern))
        matching_team_ids = select(Team.id).where(or_(*team_filters))
        stmt = stmt.where(
            or_(
                Match.home_team_id.in_(matching_team_ids),
                Match.away_team_id.in_(matching_team_ids),
                func.lower(Match.competition_name).like(f"%{parsed.teams[0]}%"),
            )
        )
    return list(db.scalars(stmt).unique().all())


def _hydrate_db_match_record(db: Session, match: Match) -> UnifiedMatchRecord:
    """Load persisted deliveries for ONLY the single selected DB match and compute exact stats."""
    balls = list(
        db.scalars(
            select(Ball)
            .where(Ball.match_id == match.id)
            .order_by(Ball.sequence_number.asc())
        ).all()
    )
    scorecards = calculate_innings_scorecards(balls)
    empty_sc = calculate_scorecard(())

    innings_out: list[NormalizedInningsRecord] = []
    partnerships_out: list[NormalizedPartnership] = []
    for inn in sorted(match.innings, key=lambda x: x.innings_number):
        sc = scorecards.get(inn.id, empty_sc)
        inn_balls = [b for b in balls if b.innings_id == inn.id]
        bat_map: dict[str, dict[str, int]] = {}
        bowl_map: dict[str, dict[str, int]] = {}
        p_runs = 0
        p_balls = 0
        p_pair: tuple[str, str] | None = None
        for b in inn_balls:
            if b.striker_name:
                st = bat_map.setdefault(b.striker_name, {"runs": 0, "balls": 0, "fours": 0, "sixes": 0})
                st["runs"] += b.batsman_runs
                if b.extra_type != "wide":
                    st["balls"] += 1
                if b.batsman_runs == 4:
                    st["fours"] += 1
                if b.batsman_runs == 6:
                    st["sixes"] += 1
            if b.bowler_name:
                bw = bowl_map.setdefault(b.bowler_name, {"runs": 0, "wickets": 0, "legal": 0})
                if b.extra_type not in {"bye", "leg_bye", "penalty"}:
                    bw["runs"] += b.total_runs
                if b.is_legal_delivery:
                    bw["legal"] += 1
                if b.is_wicket and is_bowler_wicket_dismissal(b.wicket_type):
                    bw["wickets"] += 1
            if b.striker_name and b.non_striker_name:
                pair = tuple(sorted((b.striker_name, b.non_striker_name)))
                if p_pair is None:
                    p_pair = pair
                p_runs += b.total_runs
                if b.is_legal_delivery:
                    p_balls += 1
                if b.is_wicket:
                    partnerships_out.append(
                        NormalizedPartnership(
                            label=f"{p_runs} ({p_balls}) — {p_pair[0]} & {p_pair[1]}",
                            innings_number=inn.innings_number,
                            runs=p_runs,
                            balls=p_balls,
                        )
                    )
                    p_pair = None
                    p_runs = 0
                    p_balls = 0
        if p_pair is not None and (p_runs > 0 or p_balls > 0):
            partnerships_out.append(
                NormalizedPartnership(
                    label=f"{p_runs} ({p_balls}) — {p_pair[0]} & {p_pair[1]} (active)",
                    innings_number=inn.innings_number,
                    runs=p_runs,
                    balls=p_balls,
                )
            )

        bat_stats = tuple(
            NormalizedBatterStat(
                name=name,
                team=inn.batting_team.name,
                innings_number=inn.innings_number,
                innings_label=f"{inn.batting_team.name} Innings {inn.innings_number}",
                runs=st["runs"],
                balls=st["balls"],
                fours=st["fours"],
                sixes=st["sixes"],
                strike_rate=round((st["runs"] / st["balls"]) * 100, 1) if st["balls"] > 0 else None,
                dismissal=None,
            )
            for name, st in bat_map.items()
        )
        bowl_stats = tuple(
            NormalizedBowlerStat(
                name=name,
                team=inn.bowling_team.name,
                innings_number=inn.innings_number,
                innings_label=f"{inn.batting_team.name} Innings {inn.innings_number}",
                wickets=bw["wickets"],
                runs=bw["runs"],
                overs=f"{bw['legal'] // 6}.{bw['legal'] % 6}",
                maidens=None,
                economy=round(bw["runs"] / (bw["legal"] / 6.0), 2) if bw["legal"] > 0 else None,
            )
            for name, bw in bowl_map.items()
        )

        runs_rem: int | None = None
        rrr: float | None = None
        if inn.target_runs is not None:
            runs_rem = max(0, inn.target_runs - sc.total_runs)
            balls_rem = max(0, match.overs_limit * 6 - sc.legal_balls)
            if not inn.is_completed and runs_rem > 0 and balls_rem > 0:
                rrr = round(runs_rem / (balls_rem / 6.0), 2)
            elif runs_rem == 0:
                rrr = 0.0

        eb = sc.extras_breakdown
        extras_parts = [
            p
            for p in (
                f"wd {eb.wide}" if eb.wide else None,
                f"nb {eb.no_ball}" if eb.no_ball else None,
                f"b {eb.bye}" if eb.bye else None,
                f"lb {eb.leg_bye}" if eb.leg_bye else None,
                f"p {eb.penalty}" if eb.penalty else None,
            )
            if p
        ]
        innings_out.append(
            NormalizedInningsRecord(
                innings_number=inn.innings_number,
                label=f"{inn.batting_team.name} Innings {inn.innings_number}",
                batting_team=inn.batting_team.name,
                total_runs=sc.total_runs,
                wickets=sc.wickets,
                overs=sc.overs,
                extras_total=sc.extras,
                extras_detail=", ".join(extras_parts) if extras_parts else None,
                target_runs=inn.target_runs,
                runs_remaining=runs_rem,
                required_run_rate=rrr,
                current_striker=inn.striker_name,
                current_non_striker=inn.non_striker_name,
                current_bowler=inn.bowler_name,
                is_completed=inn.is_completed,
                batting=bat_stats,
                bowling=bowl_stats,
            )
        )

    result_summary: str | None = None
    winner: str | None = None
    if match.match_status == "completed" and len(innings_out) >= 2:
        i1, i2 = innings_out[0], innings_out[1]
        if i1.total_runs is not None and i2.total_runs is not None:
            if i2.total_runs > i1.total_runs and i2.wickets is not None:
                wkts_left = max(0, 10 - i2.wickets)
                winner = i2.batting_team
                result_summary = f"{i2.batting_team} won by {wkts_left} wicket{'s' if wkts_left != 1 else ''}"
            elif i1.total_runs > i2.total_runs:
                margin = i1.total_runs - i2.total_runs
                winner = i1.batting_team
                result_summary = f"{i1.batting_team} won by {margin} run{'s' if margin != 1 else ''}"
            else:
                result_summary = "Match tied"

    return UnifiedMatchRecord(
        id=match.id,
        source="database",
        name=f"{match.home_team.name} vs {match.away_team.name}",
        home_team=match.home_team.name,
        away_team=match.away_team.name,
        home_short=match.home_team.short_name,
        away_short=match.away_team.short_name,
        tournament_name=match.competition_name,
        match_format=f"{match.overs_limit}-over",
        is_womens=bool(re.search(r"\bwomen\b", match.competition_name, re.IGNORECASE)),
        match_status=match.match_status,
        status_text=result_summary,
        result_summary=result_summary,
        winner=winner,
        toss_info=None,
        venue=match.venue,
        scheduled_at=match.scheduled_at,
        scheduled_has_time=True,
        series_display_label=None,
        provider_match_id=match.id,
        player_of_the_match=None,
        innings=tuple(innings_out),
        partnerships=tuple(partnerships_out),
        scorecard_available=any(inn.batting or inn.bowling for inn in innings_out),
        ball_record_count=len(balls),
        is_stale=False,
        freshness_status="FRESH" if match.match_status == "live" else "UNKNOWN",
        attribution="Simulated demo data — not official cricket statistics." if match.id == "demo" else "Krikbuzz Live PostgreSQL match ledger",
    )


def _match_text_haystack(m: dict[str, Any]) -> str:
    return " ".join(
        filter(
            None,
            [
                m.get("name"),
                m.get("home_team"),
                m.get("away_team"),
                m.get("home_short"),
                m.get("away_short"),
                m.get("tournament_name"),
                m.get("series_display_label"),
            ],
        )
    ).lower()


def _score_candidate(
    meta: dict[str, Any],
    parsed: ParsedCricketQuery,
) -> tuple[int, int]:
    """Return (relevance_score, team_matches_count) for ranking match candidates accurately."""
    score = 0
    team_hits = 0
    home_l = (meta.get("home_team") or "").lower()
    away_l = (meta.get("away_team") or "").lower()
    home_s = (meta.get("home_short") or "").lower()
    away_s = (meta.get("away_short") or "").lower()
    hay = _match_text_haystack(meta)

    for team in parsed.teams:
        if team in home_l or team in away_l or (home_s and team == home_s) or (away_s and team == away_s):
            team_hits += 1
        elif team in hay:
            team_hits += 1

    if parsed.teams:
        if len(parsed.teams) >= 2 and team_hits >= 2:
            score += 40
        elif len(parsed.teams) == 1 and team_hits == 1:
            score += 25
        elif team_hits > 0:
            # Partial team match when two specific teams were requested — strongly downranked.
            score += 5
        else:
            return 0, 0

    sched_dt: datetime | None = meta.get("scheduled_at")
    if sched_dt is not None and (parsed.exact_dates or parsed.month_days):
        ist_iso = ist_date_iso(sched_dt)
        ist_dt = to_ist(sched_dt)
        if ist_iso in parsed.exact_dates or (ist_dt.month, ist_dt.day) in parsed.month_days:
            score += 20
        else:
            score -= 8

    if parsed.match_format and meta.get("match_format"):
        if str(meta["match_format"]).upper() == parsed.match_format:
            score += 6
        else:
            score -= 4

    if parsed.is_womens is not None:
        if bool(meta.get("is_womens")) == parsed.is_womens:
            score += 8
        else:
            score -= 10

    for hint in parsed.series_hints:
        if hint in hay:
            score += 6

    if parsed.match_number is not None:
        lbl = (meta.get("series_display_label") or "").lower()
        name_l = (meta.get("name") or "").lower()
        if re.search(rf"\b{parsed.match_number}(?:st|nd|rd|th)\b|\bmatch\s+{parsed.match_number}\b", f"{lbl} {name_l}"):
            score += 12

    if meta.get("scorecard_available"):
        score += 3

    # When no team/date/series hint exists at all, prefer live matches with score data slightly.
    if not parsed.teams and not parsed.exact_dates and not parsed.month_days and not parsed.series_hints:
        if meta.get("match_status") == "live":
            score += 10
        elif meta.get("has_scores"):
            score += 4

    return score, team_hits


def _format_external_score_summary(scores: tuple[Any, ...], home_team: str, away_team: str) -> str | None:
    parts: list[str] = []
    for s in scores:
        if s.runs is None:
            continue
        team = _extract_team_from_inning_label(s.inning, home_team, away_team) or s.inning
        wkts = f"/{s.wickets}" if s.wickets is not None else ""
        ov = f" ({s.overs} ov)" if s.overs else ""
        parts.append(f"{team} {s.runs}{wkts}{ov}")
    return " · ".join(parts) if parts else None


def _compute_db_scores_map(db: Session | None, matches: list[Match]) -> dict[str, str]:
    if db is None or not matches:
        return {}
    ids = [m.id for m in matches if m.match_status in {"live", "completed", "abandoned"}]
    if not ids:
        return {}
    try:
        balls = list(
            db.scalars(
                select(Ball)
                .where(Ball.match_id.in_(ids))
                .order_by(Ball.sequence_number.asc())
            ).all()
        )
    except (DatabaseUnavailableError, SQLAlchemyError):
        return {}
    by_match: dict[str, list[Ball]] = {}
    for b in balls:
        by_match.setdefault(b.match_id, []).append(b)
    out: dict[str, str] = {}
    for m in matches:
        m_balls = by_match.get(m.id)
        if not m_balls:
            continue
        sc_map = calculate_innings_scorecards(m_balls)
        parts: list[str] = []
        for inn in sorted(m.innings, key=lambda x: x.innings_number):
            sc = sc_map.get(inn.id)
            if sc is None:
                continue
            parts.append(f"{inn.batting_team.name} {sc.total_runs}/{sc.wickets} ({sc.overs} ov)")
        if parts:
            out[m.id] = " · ".join(parts)
    return out


def _candidate_summary_dict(meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": meta["id"],
        "name": meta["name"],
        "tournament_name": meta.get("tournament_name"),
        "series_display_label": meta.get("series_display_label"),
        "match_status": meta["match_status"],
        "scheduled_at": meta["scheduled_at"].isoformat() if meta.get("scheduled_at") else None,
        "scheduled_has_time": bool(meta.get("scheduled_has_time", True)),
        "scheduled_display_ist": _format_ist_display(
            meta.get("scheduled_at"),
            has_time=bool(meta.get("scheduled_has_time", True)),
        ),
        "current_score": meta.get("current_score"),
        "scorecard_available": bool(meta.get("scorecard_available", False)),
        "source": meta["source"],
        "is_stale": bool(meta.get("is_stale", False)),
        "freshness_status": meta.get("freshness_status") or "UNKNOWN",
    }


def _schedule_fact_line(meta: dict[str, Any]) -> str:
    label = meta["name"]
    if meta.get("tournament_name"):
        label += f" ({meta['tournament_name']})"
    parts = [label]
    dt_disp = _format_ist_display(
        meta.get("scheduled_at"),
        has_time=bool(meta.get("scheduled_has_time", True)),
    )
    if dt_disp:
        parts.append(dt_disp)
    status_lbl = str(meta["match_status"]).upper()
    if status_lbl == "LIVE" and meta.get("is_stale"):
        status_lbl = "LIVE (stale)"
    parts.append(status_lbl)
    if meta.get("current_score"):
        parts.append(str(meta["current_score"]))
    return " · ".join(parts)


def _format_target_label(
    parsed: ParsedCricketQuery,
    *,
    now: datetime,
) -> str:
    today_iso = ist_today_iso(now)
    parts: list[str] = []
    if parsed.exact_dates:
        date_labels = []
        for iso in parsed.exact_dates:
            dt = datetime.fromisoformat(iso).replace(tzinfo=timezone.utc)
            disp = dt.strftime("%d %b %Y").lstrip("0")
            date_labels.append(f"today ({disp}, IST)" if iso == today_iso else f"{disp} (IST)")
        parts.append(" and ".join(date_labels))
    elif parsed.month_days:
        md_labels = [
            f"{datetime(2026, mo, dy).strftime('%d %b').lstrip('0')} (IST)"
            for mo, dy in parsed.month_days
        ]
        parts.append(" and ".join(md_labels))
    if parsed.series_hints:
        parts.append(" / ".join(h.title() for h in parsed.series_hints))
    if parsed.teams:
        parts.append(" & ".join(t.title() for t in parsed.teams))
    if parsed.match_format:
        parts.append(parsed.match_format)
    if parsed.is_womens is True:
        parts.append("Women's")
    elif parsed.is_womens is False:
        parts.append("Men's")
    if not parts:
        return "live right now" if _SCHEDULE_LIVE_ONLY_RE.search(parsed.raw_question) else f"today ({datetime.fromisoformat(today_iso).strftime('%d %b %Y').lstrip('0')}, IST)"
    return " · ".join(parts)


def _answer_schedule_query(
    *,
    parsed: ParsedCricketQuery,
    provider_matches: list[ExternalMatch],
    db_matches: list[Match],
    scorecards_map: dict[str, ExternalMatchScorecard],
    db: Session | None,
    sync_service: CricketDataSyncService,
    now: datetime,
) -> AskRetrievalOutcome:
    provider_searched = len(provider_matches)
    db_searched = len(db_matches)
    attribution = sync_service.provider.attribution

    # Clearly distinguish unavailable data (nothing loaded anywhere) from an empty schedule.
    if provider_searched == 0 and db_searched == 0:
        return AskRetrievalOutcome(
            response_status="insufficient_data",
            deterministic_answer="Schedule data is currently unavailable — no synced or stored matches are loaded right now.",
            unavailable_details=[
                "No synced provider matches or stored database matches are available yet. External provider refresh was not triggered.",
            ],
            grounded_records_used=0,
            provider_matches_searched=0,
            db_matches_searched=0,
            scorecards_checked=0,
            attribution=attribution,
            can_use_gemini_phrasing=False,
        )

    today_iso = ist_today_iso(now)
    deduped_provider = deduplicate_cross_provider_matches(
        provider_matches,
        preferred_provider=sync_service.provider.provider_name,
    )
    db_scores = _compute_db_scores_map(db, db_matches)

    has_explicit_date = bool(parsed.exact_dates or parsed.month_days)
    live_only = bool(_SCHEDULE_LIVE_ONLY_RE.search(parsed.raw_question))
    # Default generic schedule queries (e.g. "show cricket schedule") to today in IST.
    filter_today_default = not has_explicit_date and not parsed.series_hints and not parsed.teams and not live_only
    target_exact_dates = parsed.exact_dates or ((today_iso,) if filter_today_default else ())
    target_month_days = parsed.month_days
    includes_today = today_iso in target_exact_dates

    all_entries: list[dict[str, Any]] = []
    for pm in deduped_provider:
        sc = scorecards_map.get(pm.id)
        sc_avail = bool(sc is not None and any(inn.batting or inn.bowling for inn in sc.innings))
        all_entries.append(
            {
                "id": pm.id,
                "source": "provider",
                "name": pm.name,
                "home_team": pm.home_team.name,
                "away_team": pm.away_team.name,
                "home_short": pm.home_team.short_name,
                "away_short": pm.away_team.short_name,
                "tournament_name": pm.tournament_name,
                "match_format": pm.match_format,
                "is_womens": pm.is_womens,
                "match_status": pm.match_status,
                "scheduled_at": pm.scheduled_at,
                "scheduled_has_time": pm.scheduled_has_time,
                "series_display_label": pm.series_display_label or pm.match_number_label,
                "current_score": _format_external_score_summary(pm.scores, pm.home_team.name, pm.away_team.name),
                "scorecard_available": sc_avail,
                "is_stale": bool(pm.is_stale),
                "freshness_status": pm.freshness_status,
            }
        )

    for dm in db_matches:
        if dm.id == "demo" and not parsed.teams and "demo" not in parsed.raw_question.lower():
            continue
        all_entries.append(
            {
                "id": dm.id,
                "source": "database",
                "name": f"{dm.home_team.name} vs {dm.away_team.name}",
                "home_team": dm.home_team.name,
                "away_team": dm.away_team.name,
                "home_short": dm.home_team.short_name,
                "away_short": dm.away_team.short_name,
                "tournament_name": dm.competition_name,
                "match_format": f"{dm.overs_limit}-over",
                "is_womens": bool(re.search(r"\bwomen\b", dm.competition_name, re.IGNORECASE)),
                "match_status": dm.match_status,
                "scheduled_at": dm.scheduled_at,
                "scheduled_has_time": True,
                "series_display_label": None,
                "current_score": db_scores.get(dm.id),
                "scorecard_available": dm.match_status in {"live", "completed"},
                "is_stale": False,
                "freshness_status": "FRESH" if dm.match_status == "live" else "UNKNOWN",
            }
        )

    matched: list[dict[str, Any]] = []
    for meta in all_entries:
        sched_dt: datetime | None = meta.get("scheduled_at")
        if live_only and (
            meta["match_status"] != "live"
            or meta.get("is_stale")
            or meta.get("freshness_status") != "FRESH"
        ):
            continue

        if target_exact_dates or target_month_days:
            if sched_dt is None:
                continue
            ist_iso = ist_date_iso(sched_dt)
            ist_dt = to_ist(sched_dt)
            date_hit = ist_iso in target_exact_dates or (ist_dt.month, ist_dt.day) in target_month_days
            # Multi-day TEST matches actively live and fresh today belong in today's schedule
            # without pulling in yesterday's completed, upcoming, stale, or limited-overs fixtures.
            multi_day_live_today = (
                includes_today
                and meta["match_status"] == "live"
                and not meta.get("is_stale")
                and str(meta.get("match_format") or "").upper() == "TEST"
                and ist_iso < today_iso
                and (now - sched_dt).total_seconds() <= 6 * 86400
            )
            if not date_hit and not multi_day_live_today:
                continue

        hay = _match_text_haystack(meta)
        if parsed.series_hints and not any(hint in hay for hint in parsed.series_hints):
            continue
        if parsed.teams:
            home_l = (meta.get("home_team") or "").lower()
            away_l = (meta.get("away_team") or "").lower()
            home_s = (meta.get("home_short") or "").lower()
            away_s = (meta.get("away_short") or "").lower()
            if not all(
                (t in home_l or t in away_l or (home_s and t == home_s) or (away_s and t == away_s) or t in hay)
                for t in parsed.teams
            ):
                continue
        if parsed.match_format and str(meta.get("match_format") or "").upper() != parsed.match_format:
            continue
        if parsed.is_womens is not None and bool(meta.get("is_womens")) != parsed.is_womens:
            continue
        matched.append(meta)

    target_label = _format_target_label(parsed, now=now)
    if not matched:
        return AskRetrievalOutcome(
            response_status="answered",
            deterministic_answer=(
                f"No cricket matches are scheduled or stored for {target_label} "
                f"across {provider_searched} synced match{'es' if provider_searched != 1 else ''} "
                f"and {db_searched} database match{'es' if db_searched != 1 else ''}."
            ),
            candidate_matches=[],
            supporting_facts=[],
            unavailable_details=[],
            grounded_records_used=0,
            provider_matches_searched=provider_searched,
            db_matches_searched=db_searched,
            scorecards_checked=0,
            attribution=attribution,
            can_use_gemini_phrasing=False,
        )

    def _sort_key(meta: dict[str, Any]) -> tuple[int, int, float, str, str]:
        st = meta["match_status"]
        rank = 0 if st == "live" else (1 if st == "upcoming" else (2 if st == "completed" else 3))
        stale_rank = 1 if (st == "live" and meta.get("is_stale")) else 0
        dt = meta.get("scheduled_at")
        ts = dt.timestamp() if isinstance(dt, datetime) else 0.0
        # Upcoming sorted earliest-first; live/completed sorted newest-first.
        ts_key = ts if st == "upcoming" else -ts
        return (rank, stale_rank, ts_key, meta["name"].lower(), meta["id"])

    matched.sort(key=_sort_key)

    counts: dict[str, int] = {}
    for m in matched:
        counts[m["match_status"]] = counts.get(m["match_status"], 0) + 1
    breakdown_parts = [
        f"{counts[k]} {k}"
        for k in ("live", "upcoming", "completed", "postponed", "abandoned")
        if counts.get(k, 0) > 0
    ]
    breakdown_text = f" ({', '.join(breakdown_parts)})" if breakdown_parts else ""
    max_display = 25
    shown = matched[:max_display]
    trunc_note = f" Showing the first {max_display}." if len(matched) > max_display else ""
    plural = "match" if len(matched) == 1 else "matches"

    return AskRetrievalOutcome(
        response_status="answered",
        deterministic_answer=(
            f"Found {len(matched)} {plural} for {target_label}{breakdown_text}.{trunc_note} "
            "Select any match below to view details or ask match-specific questions."
        ),
        candidate_matches=[_candidate_summary_dict(m) for m in shown],
        supporting_facts=[_schedule_fact_line(m) for m in shown],
        unavailable_details=[],
        grounded_records_used=len(shown),
        provider_matches_searched=provider_searched,
        db_matches_searched=db_searched,
        scorecards_checked=sum(1 for m in shown if m.get("scorecard_available")),
        attribution=attribution,
        can_use_gemini_phrasing=False,
    )


def _match_header_line(rec: UnifiedMatchRecord) -> str:
    dt_disp = _format_ist_display(rec.scheduled_at, has_time=rec.scheduled_has_time)
    parts = [rec.name]
    if rec.series_display_label:
        parts.append(rec.series_display_label)
    if dt_disp:
        parts.append(dt_disp)
    parts.append(rec.match_status.upper())
    return " · ".join(parts)


def _format_innings_total(inn: NormalizedInningsRecord) -> str:
    if inn.total_runs is None:
        return f"{inn.label}: score unavailable"
    w = inn.wickets if inn.wickets is not None else 0
    ov = f" ({inn.overs} ov)" if inn.overs else ""
    ex = f", extras {inn.extras_total}" if inn.extras_total is not None else ""
    return f"{inn.batting_team or inn.label}: {inn.total_runs}/{w}{ov}{ex}"


def _filter_innings(rec: UnifiedMatchRecord, innings_number: int | None) -> list[NormalizedInningsRecord]:
    if innings_number is None:
        return list(rec.innings)
    return [inn for inn in rec.innings if inn.innings_number == innings_number]


def _format_batting_line(b: NormalizedBatterStat) -> str:
    team_part = f", {b.team}" if b.team else ""
    balls_part = f" ({b.balls} balls)" if b.balls is not None else ""
    return f"{b.name} — {b.runs} runs{balls_part}{team_part}"


def _format_bowling_line(bw: NormalizedBowlerStat) -> str:
    team_part = f", {bw.team}" if bw.team else ""
    fig = f"{bw.wickets}/{bw.runs}" if bw.runs is not None else f"{bw.wickets} wkt{'s' if bw.wickets != 1 else ''}"
    ov_part = f" ({bw.overs} ov)" if bw.overs else ""
    return f"{bw.name} — {fig}{ov_part}{team_part}"


def compute_record_answer(
    rec: UnifiedMatchRecord,
    parsed: ParsedCricketQuery,
) -> tuple[str, list[str], list[str], bool]:
    """Return (deterministic_answer, supporting_facts, unavailable_details, has_verified_fact)."""
    facts: list[str] = []
    missing: list[str] = []
    header = _match_header_line(rec)
    scoped_innings = _filter_innings(rec, parsed.innings_number)
    all_batters = [b for inn in scoped_innings for b in inn.batting]
    all_bowlers = [bw for inn in scoped_innings for bw in inn.bowling]

    for inn in rec.innings:
        if inn.total_runs is not None:
            facts.append(_format_innings_total(inn))

    if parsed.is_unsupported_topic:
        missing.append("Official rankings, career records, weather, pitch reports, and external stats are not available in stored match data.")
        return (
            f"For {header}, that requested statistic is not available in the stored match records.",
            facts[:3],
            missing,
            False,
        )

    # 1. Highest run scorer (with tie handling).
    if parsed.intent == "highest_run_scorer":
        if not all_batters:
            missing.append("Individual batting scorecard is not stored for this match yet.")
            return (
                f"Highest run scorer is unavailable for {header} because no individual batting scorecard is stored yet.",
                facts,
                missing,
                False,
            )
        max_runs = max(b.runs for b in all_batters)
        leaders = [b for b in all_batters if b.runs == max_runs]
        scope_text = f" in innings {parsed.innings_number}" if parsed.innings_number else " in the match"
        if len(leaders) > 1:
            names = "; ".join(_format_batting_line(b) for b in leaders)
            answer = f"Tied highest run scorers for {header}{scope_text}: {names}."
        else:
            answer = f"Highest run scorer for {header}{scope_text}: {_format_batting_line(leaders[0])}."
        facts = [_format_batting_line(b) for b in sorted(all_batters, key=lambda x: -x.runs)[:5]] + facts
        return answer, facts[:6], missing, True

    # 2. Highest wicket taker (bowler wickets only + tie handling).
    if parsed.intent == "highest_wicket_taker":
        if not all_bowlers:
            missing.append("Individual bowling scorecard is not stored for this match yet.")
            return (
                f"Highest wicket taker is unavailable for {header} because no individual bowling scorecard is stored yet.",
                facts,
                missing,
                False,
            )
        with_wkts = [bw for bw in all_bowlers if bw.wickets > 0]
        if not with_wkts:
            return (
                f"No bowler wickets are recorded for {header}"
                + (f" in innings {parsed.innings_number}." if parsed.innings_number else "."),
                facts,
                missing,
                True,
            )
        max_wkts = max(bw.wickets for bw in with_wkts)
        leaders = [bw for bw in with_wkts if bw.wickets == max_wkts]
        scope_text = f" in innings {parsed.innings_number}" if parsed.innings_number else " in the match"
        if len(leaders) > 1:
            names = "; ".join(_format_bowling_line(bw) for bw in leaders)
            answer = f"Tied highest wicket takers for {header}{scope_text}: {names}."
        else:
            answer = f"Highest wicket taker for {header}{scope_text}: {_format_bowling_line(leaders[0])}."
        facts = [_format_bowling_line(bw) for bw in sorted(with_wkts, key=lambda x: (-x.wickets, x.runs or 999))[:5]] + facts
        return answer, facts[:6], missing, True

    # 3. Specific player stats.
    if parsed.intent == "player_stats" and parsed.player_query:
        pq = parsed.player_query.lower()
        bat_hits = [b for b in all_batters if pq in b.name.lower()]
        bowl_hits = [bw for bw in all_bowlers if pq in bw.name.lower()]
        if not bat_hits and not bowl_hits:
            if not rec.scorecard_available:
                missing.append("Detailed player scorecard is not stored for this match yet.")
                return (
                    f"Statistics for '{parsed.player_query}' are unavailable for {header} because the detailed scorecard is not stored yet.",
                    facts,
                    missing,
                    False,
                )
            missing.append(f"No player matching '{parsed.player_query}' was found in the stored scorecard.")
            return (
                f"No scorecard entry matching '{parsed.player_query}' was found for {header}.",
                facts[:3],
                missing,
                False,
            )
        parts: list[str] = []
        player_facts: list[str] = []
        for b in bat_hits:
            details = [f"{b.runs} runs"]
            if b.balls is not None:
                details.append(f"{b.balls} balls")
            if b.fours is not None:
                details.append(f"{b.fours} fours")
            if b.sixes is not None:
                details.append(f"{b.sixes} sixes")
            if b.strike_rate is not None:
                details.append(f"SR {b.strike_rate:.1f}")
            if b.dismissal:
                details.append(b.dismissal)
            line = f"Batting ({b.innings_label}): {b.name} — {', '.join(details)}"
            parts.append(line)
            player_facts.append(line)
        for bw in bowl_hits:
            ov = f" in {bw.overs} ov" if bw.overs else ""
            runs_c = f"/{bw.runs}" if bw.runs is not None else ""
            eco = f", econ {bw.economy:.2f}" if bw.economy is not None else ""
            line = f"Bowling ({bw.innings_label}): {bw.name} — {bw.wickets}{runs_c}{ov}{eco}"
            parts.append(line)
            player_facts.append(line)
        return f"Stored stats for {header}: " + "; ".join(parts) + ".", player_facts + facts[:2], missing, True

    # 4. Highest partnership.
    if parsed.intent == "highest_partnership":
        scoped_p = [
            p for p in rec.partnerships
            if parsed.innings_number is None or p.innings_number == parsed.innings_number
        ]
        if not scoped_p:
            missing.append("Partnership breakdown is not available in the stored scorecard for this match.")
            return (
                f"Highest partnership details are not available in the stored data for {header}.",
                facts[:3],
                missing,
                False,
            )
        with_runs = [p for p in scoped_p if p.runs is not None]
        if with_runs:
            best_p = max(with_runs, key=lambda p: (p.runs or 0, -(p.balls or 0)))
            return (
                f"Highest partnership for {header}: {best_p.label}.",
                [p.label for p in sorted(with_runs, key=lambda x: -(x.runs or 0))[:3]] + facts[:2],
                missing,
                True,
            )
        return (
            f"Stored partnership entries for {header}: {scoped_p[0].label}.",
            [p.label for p in scoped_p[:3]],
            missing,
            True,
        )

    # 5. Match result / win margin.
    if parsed.intent == "match_result":
        if rec.match_status in {"completed", "abandoned"} and rec.result_summary:
            ans = f"Result for {header}: {rec.result_summary}."
            if rec.player_of_the_match:
                ans += f" Player of the Match: {rec.player_of_the_match}."
                facts.append(f"Player of the Match: {rec.player_of_the_match}")
            return ans, facts, missing, True
        if rec.match_status == "live":
            missing.append("Match is still live — no official final result exists yet.")
            score_txt = "; ".join(_format_innings_total(i) for i in rec.innings if i.total_runs is not None)
            return (
                f"{header} is currently live, so there is no official final result yet."
                + (f" Current score: {score_txt}." if score_txt else ""),
                facts,
                missing,
                True,
            )
        if rec.match_status == "upcoming":
            missing.append("Match has not started yet — no result is available.")
            return (
                f"{header} is scheduled as upcoming, so there is no result yet.",
                facts,
                missing,
                True,
            )
        missing.append("Official result summary is not present in the stored record.")
        return (
            f"Official match result is not available in the stored data for {header}.",
            facts,
            missing,
            False,
        )

    # 6. Team total (authoritative innings total incl. extras).
    if parsed.intent == "team_total":
        target_inns = scoped_innings
        if parsed.teams:
            matched_by_team = [
                inn for inn in scoped_innings
                if inn.batting_team and any(t in inn.batting_team.lower() for t in parsed.teams)
            ]
            # If user explicitly asked for a single team's total (e.g. "What was India's total score?"), narrow strictly.
            if len(parsed.teams) == 1 and matched_by_team:
                target_inns = matched_by_team
        with_score = [i for i in target_inns if i.total_runs is not None]
        if not with_score:
            missing.append("Authoritative innings total is not available in stored records for that team/innings.")
            return (
                f"Team total is not available in the stored data for {header}.",
                facts,
                missing,
                False,
            )
        lines = [_format_innings_total(i) for i in with_score]
        return f"Authoritative total for {header}: " + "; ".join(lines) + ".", lines + (
            [f"Result: {rec.result_summary}"] if rec.result_summary else []
        ), missing, True

    # 7. Innings summary ("What happened in the first innings?").
    if parsed.intent == "innings_summary":
        if not scoped_innings:
            missing.append(f"Innings {parsed.innings_number} data is not available in the stored record.")
            return (
                f"Innings {parsed.innings_number} is not available in the stored data for {header}.",
                facts,
                missing,
                False,
            )
        inn = scoped_innings[0]
        parts = [_format_innings_total(inn)]
        inn_facts = [_format_innings_total(inn)]
        if inn.batting:
            max_r = max(b.runs for b in inn.batting)
            top_b = [b for b in inn.batting if b.runs == max_r]
            top_txt = ", ".join(_format_batting_line(b) for b in top_b)
            parts.append(f"Top batter: {top_txt}")
            inn_facts.append(f"Top batter: {top_txt}")
        else:
            missing.append("Individual batting figures for this innings are not stored.")
        if inn.bowling:
            with_w = [bw for bw in inn.bowling if bw.wickets > 0]
            if with_w:
                max_w = max(bw.wickets for bw in with_w)
                top_bw = [bw for bw in with_w if bw.wickets == max_w]
                bw_txt = ", ".join(_format_bowling_line(bw) for bw in top_bw)
                parts.append(f"Top bowler: {bw_txt}")
                inn_facts.append(f"Top bowler: {bw_txt}")
        if inn.extras_total is not None:
            ex_txt = f"Extras: {inn.extras_total}" + (f" ({inn.extras_detail})" if inn.extras_detail else "")
            inn_facts.append(ex_txt)
        if inn.fall_of_wickets:
            inn_facts.append("Fall of wickets: " + ", ".join(inn.fall_of_wickets[:5]))
        return f"Innings {inn.innings_number} summary for {header}: " + " · ".join(parts) + ".", inn_facts, missing, True

    # 8. Current / live score.
    if parsed.intent == "current_score":
        with_score = [i for i in rec.innings if i.total_runs is not None]
        if not with_score:
            missing.append("Score data is not yet available in stored records.")
            return (
                f"No score is available yet for {header}.",
                facts,
                missing,
                False,
            )
        lines = [_format_innings_total(i) for i in with_score]
        status_note = f" ({rec.status_text})" if rec.status_text and rec.match_status == "live" else ""
        stale_note = " Note: feed data may be delayed/stale." if rec.is_stale or rec.freshness_status == "DELAYED" else ""
        return f"Score for {header}: " + "; ".join(lines) + status_note + "." + stale_note, lines, missing, True

    # 9. Extras.
    if parsed.intent == "extras":
        with_ex = [i for i in scoped_innings if i.extras_total is not None]
        if not with_ex:
            missing.append("Extras breakdown is not available in stored scorecard records for this match.")
            return f"Extras data is not available for {header}.", facts, missing, False
        ex_lines = [
            f"{i.batting_team or i.label}: {i.extras_total}" + (f" ({i.extras_detail})" if i.extras_detail else "")
            for i in with_ex
        ]
        return f"Extras for {header}: " + "; ".join(ex_lines) + ".", ex_lines, missing, True

    # 10. Target / required run rate.
    if parsed.intent == "target_rrr":
        chase = next((i for i in reversed(rec.innings) if i.target_runs is not None), None)
        if chase is None:
            missing.append("Target / required run rate is not available for this match state.")
            return f"Target / required run rate is not available for {header}.", facts, missing, False
        parts = [f"Target: {chase.target_runs} runs"]
        if chase.runs_remaining is not None:
            parts.append(f"{chase.runs_remaining} remaining")
        if chase.required_run_rate is not None:
            parts.append(f"RRR {chase.required_run_rate:.2f}")
        return f"Chase info for {header}: " + " · ".join(parts) + ".", parts + facts[:2], missing, True

    # 11. General match overview.
    if rec.result_summary:
        ans = f"{header}: {rec.result_summary}."
    elif facts:
        ans = f"{header}: " + "; ".join(facts[:2]) + "."
    else:
        ans = f"{header} is stored with status '{rec.match_status}'."
    if not rec.scorecard_available:
        missing.append("Detailed player batting/bowling scorecard is not stored for this match yet.")
    return ans, facts, missing, bool(rec.result_summary or facts)


def retrieve_and_answer(
    *,
    question: str,
    sync_service: CricketDataSyncService,
    settings: Settings,
    db: Session | None = None,
    match_id: str | None = None,
    series_id: str | None = None,
    now: datetime | None = None,
) -> AskRetrievalOutcome:
    """Search synced provider cache + bounded PostgreSQL records with zero external API calls."""
    ref_now = now or datetime.now(timezone.utc)
    parsed = parse_cricket_question(question, now=ref_now)

    # 1. Gather ALL public cached provider matches (strictly read-only, zero quota spent).
    provider_matches, _, _ = sync_service.query_matches(
        page=1,
        page_size=1000,
        settings=settings,
        now=ref_now,
    )
    scorecards_map: dict[str, ExternalMatchScorecard] = dict(getattr(sync_service, "_scorecards_by_id", {}))  # noqa: SLF001

    # 1b. Merge persisted external matches when migration 0007 tables exist (zero provider hits).
    ext_tables_ready = False
    if db is not None:
        try:
            ext_tables_ready = external_tables_exist(db)
            if ext_tables_ready:
                persisted_ext = search_persisted_external_matches(
                    db,
                    teams=parsed.teams,
                    match_id=(
                        match_id
                        if (match_id and ":" in match_id and parsed.intent != "schedule_query")
                        else None
                    ),
                    limit=200 if parsed.intent == "schedule_query" else 100,
                )
                by_ext_id = {m.id: m for m in provider_matches}
                active_provider = sync_service.provider.provider_name
                direct_ext_id = (
                    match_id
                    if (match_id and ":" in match_id and parsed.intent != "schedule_query")
                    else None
                )
                for pm in persisted_ext:
                    fresh_pm = sync_service._apply_freshness(pm, settings=settings, now=ref_now)  # noqa: SLF001
                    if fresh_pm.id != direct_ext_id and not is_publicly_visible_provider_match(
                        fresh_pm,
                        active_provider=active_provider,
                        now=ref_now,
                    ):
                        continue
                    existing = by_ext_id.get(fresh_pm.id)
                    if existing is None:
                        by_ext_id[fresh_pm.id] = fresh_pm
                    elif (
                        existing.match_status not in {"completed", "abandoned"}
                        and fresh_pm.match_status in {"completed", "abandoned"}
                    ):
                        by_ext_id[fresh_pm.id] = fresh_pm
                provider_matches = list(by_ext_id.values())
        except (DatabaseUnavailableError, SQLAlchemyError):
            ext_tables_ready = False

    provider_searched = len(provider_matches)

    def _get_stored_scorecard(ext_match_id: str) -> ExternalMatchScorecard | None:
        cached = scorecards_map.get(ext_match_id)
        if cached is not None:
            return cached
        if db is not None and ext_tables_ready:
            try:
                loaded = load_external_scorecard_by_match_id(db, ext_match_id)
                if loaded is not None:
                    scorecards_map[ext_match_id] = loaded[0]
                    return loaded[0]
            except (DatabaseUnavailableError, SQLAlchemyError):
                return None
        return None

    # 2. Gather bounded indexed PostgreSQL matches (existing applied tables only).
    db_matches: list[Match] = []
    if db is not None:
        try:
            db_matches = _fetch_db_candidate_matches(db, parsed, explicit_match_id=match_id)
        except (DatabaseUnavailableError, SQLAlchemyError):
            db_matches = []
    db_searched = len(db_matches)

    # Filter by series_id when supplied.
    if series_id:
        slug_norm = series_id.strip().lower()
        provider_matches = [
            m for m in provider_matches
            if m.tournament_name and re.sub(r"[^a-z0-9]+", "-", m.tournament_name.lower()).strip("-") == slug_norm
        ]
        db_matches = [
            m for m in db_matches
            if re.sub(r"[^a-z0-9]+", "-", m.competition_name.lower()).strip("-") == slug_norm
        ]

    # 3. Direct lookup when match_id is explicitly provided (schedule queries always answer schedule-wide).
    if parsed.intent == "schedule_query":
        return _answer_schedule_query(
            parsed=parsed,
            provider_matches=provider_matches,
            db_matches=db_matches,
            scorecards_map=scorecards_map,
            db=db,
            sync_service=sync_service,
            now=ref_now,
        )

    if match_id:
        if ":" in match_id:
            pm = sync_service.get_match(match_id, settings=settings)
            if pm is None:
                pm = next((m for m in provider_matches if m.id == match_id), None)
            if pm is None:
                return AskRetrievalOutcome(
                    response_status="insufficient_data",
                    deterministic_answer="The selected match could not be found in stored records.",
                    unavailable_details=["Selected match ID is not present in the synced cache or persisted external matches."],
                    provider_matches_searched=provider_searched,
                    db_matches_searched=db_searched,
                    attribution=sync_service.provider.attribution,
                )
            sc = _get_stored_scorecard(pm.id)
            rec = _from_provider_match(pm, sc, sync_service.provider.attribution)
            ans, facts, missing, has_fact = compute_record_answer(rec, parsed)
            return AskRetrievalOutcome(
                response_status="answered" if has_fact else "insufficient_data",
                deterministic_answer=ans,
                selected_match=rec,
                supporting_facts=facts,
                unavailable_details=missing,
                grounded_records_used=1 + (1 if sc is not None and rec.scorecard_available else 0),
                provider_matches_searched=provider_searched,
                db_matches_searched=db_searched,
                scorecards_checked=1 if sc is not None else 0,
                used_ball_records=rec.ball_record_count > 0,
                attribution=rec.attribution,
                can_use_gemini_phrasing=has_fact,
            )
        db_row = next((m for m in db_matches if m.id == match_id), None)
        if db_row is None:
            return AskRetrievalOutcome(
                response_status="insufficient_data",
                deterministic_answer="The selected match could not be found in the database.",
                unavailable_details=["Selected match ID does not exist in PostgreSQL."],
                provider_matches_searched=provider_searched,
                db_matches_searched=db_searched,
                attribution="Krikbuzz Live PostgreSQL",
            )
        rec = _hydrate_db_match_record(db, db_row) if db is not None else None
        if rec is None:
            return AskRetrievalOutcome(
                response_status="insufficient_data",
                deterministic_answer="Database is unavailable to read the selected match.",
                provider_matches_searched=provider_searched,
                db_matches_searched=db_searched,
            )
        ans, facts, missing, has_fact = compute_record_answer(rec, parsed)
        return AskRetrievalOutcome(
            response_status="answered" if has_fact else "insufficient_data",
            deterministic_answer=ans,
            selected_match=rec,
            supporting_facts=facts,
            unavailable_details=missing,
            grounded_records_used=1 + (1 if rec.ball_record_count > 0 else 0),
            provider_matches_searched=provider_searched,
            db_matches_searched=db_searched,
            scorecards_checked=1 if rec.scorecard_available else 0,
            used_ball_records=rec.ball_record_count > 0,
            attribution=rec.attribution,
            can_use_gemini_phrasing=has_fact,
        )

    # 4. Score all candidates across BOTH stores without loading DB ball rows yet.
    scored_candidates: list[tuple[int, int, dict[str, Any], ExternalMatch | Match]] = []
    for pm in provider_matches:
        sc = scorecards_map.get(pm.id)
        sc_avail = bool(sc is not None and any(inn.batting or inn.bowling for inn in sc.innings))
        meta = {
            "id": pm.id,
            "source": "provider",
            "name": pm.name,
            "home_team": pm.home_team.name,
            "away_team": pm.away_team.name,
            "home_short": pm.home_team.short_name,
            "away_short": pm.away_team.short_name,
            "tournament_name": pm.tournament_name,
            "match_format": pm.match_format,
            "is_womens": pm.is_womens,
            "match_status": pm.match_status,
            "scheduled_at": pm.scheduled_at,
            "scheduled_has_time": pm.scheduled_has_time,
            "series_display_label": pm.series_display_label or pm.match_number_label,
            "scorecard_available": sc_avail,
            "has_scores": bool(pm.scores),
        }
        rel, team_hits = _score_candidate(meta, parsed)
        if rel > 0:
            scored_candidates.append((rel, team_hits, meta, pm))

    for dm in db_matches:
        # Exclude demo simulator match from generic queries unless user explicitly mentioned demo/its teams.
        if dm.id == "demo" and not parsed.teams and "demo" not in parsed.raw_question.lower():
            continue
        meta = {
            "id": dm.id,
            "source": "database",
            "name": f"{dm.home_team.name} vs {dm.away_team.name}",
            "home_team": dm.home_team.name,
            "away_team": dm.away_team.name,
            "home_short": dm.home_team.short_name,
            "away_short": dm.away_team.short_name,
            "tournament_name": dm.competition_name,
            "match_format": f"{dm.overs_limit}-over",
            "is_womens": bool(re.search(r"\bwomen\b", dm.competition_name, re.IGNORECASE)),
            "match_status": dm.match_status,
            "scheduled_at": dm.scheduled_at,
            "scheduled_has_time": True,
            "series_display_label": None,
            "scorecard_available": dm.match_status in {"live", "completed"},
            "has_scores": dm.match_status in {"live", "completed"},
        }
        rel, team_hits = _score_candidate(meta, parsed)
        if rel > 0:
            scored_candidates.append((rel, team_hits, meta, dm))

    # Reject weak partial-team hits when user named two distinct teams (never answer wrong fixture).
    if len(parsed.teams) >= 2:
        scored_candidates = [c for c in scored_candidates if c[1] >= 2]
    elif len(parsed.teams) == 1:
        scored_candidates = [c for c in scored_candidates if c[1] >= 1]

    if not scored_candidates:
        target_desc = " vs ".join(t.title() for t in parsed.teams[:2]) if parsed.teams else "that query"
        return AskRetrievalOutcome(
            response_status="insufficient_data",
            deterministic_answer=(
                f"No stored match matching {target_desc} was found across "
                f"{provider_searched} synced match{'es' if provider_searched != 1 else ''} "
                f"and {db_searched} database match{'es' if db_searched != 1 else ''}."
            ),
            unavailable_details=[
                f"No stored match matched {target_desc}. External provider refresh was not triggered to protect daily API quota.",
            ],
            grounded_records_used=0,
            provider_matches_searched=provider_searched,
            db_matches_searched=db_searched,
            scorecards_checked=len(scorecards_map),
            attribution=sync_service.provider.attribution,
        )

    scored_candidates.sort(
        key=lambda c: (
            -c[0],
            -(c[2]["scheduled_at"].timestamp()) if c[2].get("scheduled_at") else 0.0,
            c[2]["id"],
        )
    )

    top_score = scored_candidates[0][0]
    # Treat candidates within 3 points of top_score (e.g. only tie-breaker scorecard diff) as ambiguous!
    # Ignore scorecard tie-breaker (+3) for ambiguity detection so user chooses between matches with same teams/date/series.
    top_tier = [c for c in scored_candidates if (top_score - c[0]) <= 3]

    if len(top_tier) > 1:
        # If no teams were specified AND multiple live matches exist, still ask cleanly to select.
        options = [_candidate_summary_dict(c[2]) for c in top_tier[:6]]
        return AskRetrievalOutcome(
            response_status="ambiguous",
            deterministic_answer=(
                f"Multiple stored matches match your question ({len(top_tier)} found). "
                "Please select the specific match below so I can answer accurately."
            ),
            candidate_matches=options,
            unavailable_details=["Include a date, tournament/series name, or pick one of the matches below."],
            grounded_records_used=len(top_tier),
            provider_matches_searched=provider_searched,
            db_matches_searched=db_searched,
            scorecards_checked=sum(1 for c in top_tier if c[2].get("scorecard_available")),
            attribution=sync_service.provider.attribution,
        )

    _rel, _hits, chosen_meta, chosen_obj = scored_candidates[0]
    if chosen_meta["source"] == "provider":
        assert isinstance(chosen_obj, ExternalMatch)
        sc = _get_stored_scorecard(chosen_obj.id)
        rec = _from_provider_match(chosen_obj, sc, sync_service.provider.attribution)
        sc_checked = 1 if sc is not None else 0
    else:
        assert isinstance(chosen_obj, Match)
        assert db is not None
        rec = _hydrate_db_match_record(db, chosen_obj)
        sc_checked = 1 if rec.scorecard_available else 0

    ans, facts, missing, has_fact = compute_record_answer(rec, parsed)
    return AskRetrievalOutcome(
        response_status="answered" if has_fact else "insufficient_data",
        deterministic_answer=ans,
        selected_match=rec,
        supporting_facts=facts,
        unavailable_details=missing,
        grounded_records_used=1 + (1 if rec.scorecard_available else 0),
        provider_matches_searched=provider_searched,
        db_matches_searched=db_searched,
        scorecards_checked=sc_checked,
        used_ball_records=rec.ball_record_count > 0,
        attribution=rec.attribution,
        can_use_gemini_phrasing=has_fact,
    )
