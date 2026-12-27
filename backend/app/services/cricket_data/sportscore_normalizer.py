"""Strict normalization helpers for SportScore public cricket API v1 payloads.

Built exclusively from verified live JSON responses observed at:
- GET /api/v1/cricket/live/
- GET /api/v1/fixtures/?sport=cricket&date=YYYY-MM-DD
- GET /api/v1/match/?sport=cricket&slug=MATCH_SLUG
- GET /api/v1/search/?sport=cricket&q=QUERY

Design invariants:
- Never invents missing player statistics, IDs, toss info, partnerships, FOW, or prose commentary.
- Uses strict legal-ball overs parsing (never float arithmetic for ball comparison).
- Preserves genuine zero values (0 runs, 0 wickets, 0 fours, 0 maidens) distinctly from None.
- Keeps provider_updated_at strictly populated from SportScore's real `updated` field only.
"""

from datetime import datetime, timezone
import re
from typing import Any

from app.services.cricket_data.base import (
    ExternalBattingEntry,
    ExternalBowlingEntry,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchFormat,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ExternalTeam,
)
from app.services.cricket_data.normalizer import (
    _WOMENS_RE,
    clean_text,
    infer_category,
    is_placeholder_team_name,
    parse_utc_datetime_with_precision,
    safe_float,
    safe_https_url,
    safe_int,
)
from app.services.cricket_data.status_validator import StatusValidationResult

SPORTSCORE_ATTRIBUTION = "Powered by SportScore"
_VALID_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9\-_]{0,140}$", re.IGNORECASE)
_VALID_OVERS_RE = re.compile(r"^(\d+)(?:\.([0-6]))?$")
_URL_SLUG_RE = re.compile(r"/cricket/match/([^/?#]+)/?", re.IGNORECASE)
_EXPLICIT_FORMAT_PATTERNS: tuple[tuple[re.Pattern[str], ExternalMatchFormat], ...] = (
    (re.compile(r"\b(?:test\s+series|test\s+match|test\s+championship|tests?)\b", re.IGNORECASE), "TEST"),
    (re.compile(r"\b(?:odi\s+series|odis?|one[- ]day\s+international)\b", re.IGNORECASE), "ODI"),
    (re.compile(r"\b(?:t20i?s?|twenty20)\b", re.IGNORECASE), "T20"),
    (re.compile(r"\bt10\b", re.IGNORECASE), "T10"),
    (re.compile(r"\blist\s+a\b", re.IGNORECASE), "LIST_A"),
)


def extract_sportscore_slug(raw_url_or_slug: Any) -> str | None:
    """Extract a safe canonical match slug from a SportScore URL path or slug string."""
    if not isinstance(raw_url_or_slug, str):
        return None
    text = raw_url_or_slug.strip()
    if not text:
        return None
    url_match = _URL_SLUG_RE.search(text)
    candidate = url_match.group(1).strip() if url_match else text.strip("/")
    if not _VALID_SLUG_RE.match(candidate):
        return None
    return candidate.lower()


def _normalize_overs_string(raw_overs: Any) -> str | None:
    """Normalize valid cricket overs values (int/str/float) into canonical overs notation."""
    if isinstance(raw_overs, bool) or raw_overs is None:
        return None
    if isinstance(raw_overs, int):
        return str(raw_overs) if raw_overs >= 0 else None
    if isinstance(raw_overs, float):
        if raw_overs < 0:
            return None
        # Convert e.g. 10.0 -> "10", 3.4 -> "3.4" while validating ball digit <= 6 below.
        text = str(int(raw_overs)) if raw_overs.is_integer() else f"{raw_overs:g}"
    elif isinstance(raw_overs, str):
        text = raw_overs.strip()
    else:
        return None
    if not text or not _VALID_OVERS_RE.match(text):
        return None
    return text


def parse_sportscore_overs_to_balls(raw_overs: Any) -> int | None:
    """Strictly convert SportScore overs into legal balls (never treats 10.1 as decimal)."""
    norm = _normalize_overs_string(raw_overs)
    if norm is None:
        return None
    m = _VALID_OVERS_RE.match(norm)
    if m is None:
        return None
    completed_overs = int(m.group(1))
    rem_balls = int(m.group(2)) if m.group(2) is not None else 0
    extra_overs, mod_balls = divmod(rem_balls, 6)
    return (completed_overs + extra_overs) * 6 + mod_balls


def _build_team(name: Any, slug: Any, logo: Any) -> ExternalTeam:
    cleaned_name = clean_text(name, max_len=120)
    if is_placeholder_team_name(cleaned_name):
        return ExternalTeam(name="TBD", short_name=None, logo_url=None, is_placeholder=True)
    return ExternalTeam(
        name=cleaned_name or "TBD",
        short_name=None,
        logo_url=safe_https_url(logo),
        is_placeholder=False,
    )


def _classify_status(
    *,
    raw_status: str | None,
    status_text: str | None,
    result_text: str | None,
    has_scores: bool,
    has_scheduled_at: bool,
    both_placeholders: bool,
) -> StatusValidationResult:
    st = (raw_status or "").strip().lower()
    txt = (status_text or "").strip().lower()
    res_txt = (result_text or "").strip().lower()
    evidence: dict[str, Any] = {
        "endpoint": "sportscore",
        "provider_status": st or None,
        "status_text": status_text,
        "result_text": result_text,
        "has_scores": has_scores,
        "has_scheduled_at": has_scheduled_at,
        "both_teams_placeholder": both_placeholders,
    }
    if any(k in txt or k in res_txt for k in ("abandoned", "no result", "cancelled", "canceled")) or st in {
        "abandoned",
        "cancelled",
        "canceled",
        "no_result",
    }:
        return StatusValidationResult("abandoned", "verified", "sportscore_abandoned", evidence)
    if "postponed" in txt or st == "postponed":
        return StatusValidationResult("postponed", "verified", "sportscore_postponed", evidence)
    if st in {"finished", "completed", "ended", "result"} or " won by " in res_txt:
        return StatusValidationResult("completed", "verified", "sportscore_finished", evidence)
    if both_placeholders:
        if st in {"notstarted", "not_started", "upcoming", "scheduled", "fixture"} and not has_scores:
            return StatusValidationResult("upcoming", "low", "placeholder_teams_scheduled", evidence)
        return StatusValidationResult("unknown", "unverified", "placeholder_teams_unverified", evidence)
    if st == "live":
        if has_scores or txt or has_scheduled_at:
            return StatusValidationResult("live", "verified", "sportscore_status_live", evidence)
        return StatusValidationResult("unknown", "unverified", "sportscore_live_insufficient_evidence", evidence)
    if st in {"notstarted", "not_started", "upcoming", "scheduled", "fixture"}:
        return StatusValidationResult(
            "upcoming",
            "verified" if has_scheduled_at else "low",
            "sportscore_scheduled",
            evidence,
        )
    return StatusValidationResult("unknown", "unverified", "sportscore_unknown_status", evidence)


def _infer_format(
    *,
    competition: str | None,
    name: str,
    category: str,
    scores: list[ExternalInningsScore],
) -> ExternalMatchFormat:
    combined = f"{competition or ''} {name}"
    for pattern, fmt in _EXPLICIT_FORMAT_PATTERNS:
        if pattern.search(combined):
            if fmt == "ODI" and category == "domestic":
                return "LIST_A"
            return fmt
    # Only infer TEST from legal balls > 300 (>50 overs) on non-domestic fixtures.
    if category == "international":
        balls = [b for s in scores if (b := parse_sportscore_overs_to_balls(s.overs)) is not None]
        if balls and max(balls) > 300:
            return "TEST"
    return "OTHER"


_PLACEHOLDER_SCORE_TEXTS = frozenset({"", "-", "—", "–", "n/a", "na", "tbd"})


def _has_real_score_text(raw_score_text: Any) -> bool:
    if not isinstance(raw_score_text, str):
        return False
    cleaned = raw_score_text.strip().lower()
    return cleaned not in _PLACEHOLDER_SCORE_TEXTS and any(ch.isdigit() for ch in cleaned)


def _parse_side_innings(
    team_name: str,
    raw_innings: Any,
    *,
    skip_unstarted_zero: bool,
    score_text: Any = None,
    generic_in_progress_both_zero: bool = False,
) -> list[ExternalInningsScore]:
    out: list[ExternalInningsScore] = []
    if not isinstance(raw_innings, list):
        return out
    has_explicit_score_text = _has_real_score_text(score_text)
    for idx, entry in enumerate(raw_innings[:4], start=1):
        if not isinstance(entry, dict):
            continue
        runs = safe_int(entry.get("runs"))
        wickets = safe_int(entry.get("wickets"))
        overs = _normalize_overs_string(entry.get("overs"))
        balls = parse_sportscore_overs_to_balls(overs) if overs is not None else None
        is_all_zero_or_none = (
            (runs is None or runs == 0)
            and (wickets is None or wickets == 0)
            and (balls is None or balls == 0)
        )
        if runs is None and wickets is None and overs is None:
            continue
        if len(raw_innings) == 1 and is_all_zero_or_none:
            # Skip unstarted 0/0 (0) placeholders; preserve genuine started 0/0 innings
            # when balls > 0, wickets > 0, or provider score text explicitly reports a score.
            if skip_unstarted_zero:
                continue
            if not has_explicit_score_text:
                continue
            if generic_in_progress_both_zero:
                continue
        label = f"{team_name} Inning {idx}" + (" (Super Over)" if entry.get("super_over") is True else "")
        out.append(ExternalInningsScore(inning=label, runs=runs, wickets=wickets, overs=overs))
    return out


def _resolve_winner_name(
    raw_winner: Any,
    home_team: ExternalTeam,
    away_team: ExternalTeam,
) -> str | None:
    if not isinstance(raw_winner, str):
        return None
    w = raw_winner.strip().lower()
    if w == "home" and not home_team.is_placeholder:
        return home_team.name
    if w == "away" and not away_team.is_placeholder:
        return away_team.name
    if w in {"", "none", "draw", "tie"}:
        return None
    return clean_text(raw_winner, max_len=120)


def normalize_sportscore_match(
    raw: Any,
    *,
    provider: str = "sportscore",
    source_endpoint: str = "sportscore_live",
    fetched_at: datetime | None = None,
    provider_updated_at: datetime | None = None,
) -> ExternalMatch | None:
    """Normalize a single SportScore match object strictly from observed fields."""
    if not isinstance(raw, dict):
        return None
    slug = extract_sportscore_slug(raw.get("url") or raw.get("slug"))
    if slug is None:
        return None

    home_team = _build_team(raw.get("home"), raw.get("home_slug"), raw.get("home_logo"))
    away_team = _build_team(raw.get("away"), raw.get("away_slug"), raw.get("away_logo"))
    competition = clean_text(raw.get("competition"), max_len=180)
    name = f"{home_team.name} vs {away_team.name}" + (f", {competition}" if competition else "")

    status_text = clean_text(raw.get("status_text"), max_len=240)
    result_text = clean_text(raw.get("result_text"), max_len=240)
    raw_status_str = clean_text(raw.get("status"), max_len=40)
    scheduled_at, scheduled_has_time = parse_utc_datetime_with_precision(raw.get("time"))

    st_lower = (status_text or "").strip().lower()
    skip_away_zero = "1st innings (home)" in st_lower
    skip_home_zero = "1st innings (away)" in st_lower
    raw_home_inns = raw.get("home_innings")
    raw_away_inns = raw.get("away_innings")
    home_score_text = raw.get("home_score_text") if raw.get("home_score_text") is not None else raw.get("home_score")
    away_score_text = raw.get("away_score_text") if raw.get("away_score_text") is not None else raw.get("away_score")

    def _is_single_zero_entry(inns: Any) -> bool:
        if not isinstance(inns, list) or len(inns) != 1 or not isinstance(inns[0], dict):
            return False
        e = inns[0]
        r = safe_int(e.get("runs"))
        w = safe_int(e.get("wickets"))
        o = _normalize_overs_string(e.get("overs"))
        b = parse_sportscore_overs_to_balls(o) if o is not None else None
        return (r is None or r == 0) and (w is None or w == 0) and (b is None or b == 0)

    generic_both_zero = (
        st_lower in {"", "in progress", "live"}
        and _is_single_zero_entry(raw_home_inns)
        and _is_single_zero_entry(raw_away_inns)
    )

    home_scores = (
        _parse_side_innings(
            home_team.name,
            raw_home_inns,
            skip_unstarted_zero=skip_home_zero,
            score_text=home_score_text,
            generic_in_progress_both_zero=generic_both_zero,
        )
        if not home_team.is_placeholder
        else []
    )
    away_scores = (
        _parse_side_innings(
            away_team.name,
            raw_away_inns,
            skip_unstarted_zero=skip_away_zero,
            score_text=away_score_text,
            generic_in_progress_both_zero=generic_both_zero,
        )
        if not away_team.is_placeholder
        else []
    )
    scores: list[ExternalInningsScore] = [*home_scores, *away_scores]

    # Do not fabricate missing scores; if innings arrays were empty, leave scores empty.
    validation = _classify_status(
        raw_status=raw_status_str,
        status_text=status_text,
        result_text=result_text,
        has_scores=len(scores) > 0,
        has_scheduled_at=scheduled_at is not None,
        both_placeholders=(home_team.is_placeholder and away_team.is_placeholder),
    )

    category = infer_category(
        name,
        competition,
        None,
        home_team_name=home_team.name,
        away_team_name=away_team.name,
    )
    match_format = _infer_format(competition=competition, name=name, category=category, scores=scores)
    is_womens = bool(_WOMENS_RE.search(f"{name} {competition or ''}"))
    country = clean_text(raw.get("country"), max_len=80)
    venue = clean_text(raw.get("venue"), max_len=200)
    venue_city = clean_text(raw.get("venue_city"), max_len=80)
    if venue and venue_city and venue_city.lower() not in venue.lower():
        venue = f"{venue}, {venue_city}"

    now_utc = fetched_at or datetime.now(timezone.utc)
    result_summary = (
        (result_text or status_text) if validation.status in {"completed", "abandoned"} else None
    )
    winner = (
        _resolve_winner_name(raw.get("winner"), home_team, away_team)
        if validation.status == "completed"
        else None
    )

    evidence = dict(validation.raw_evidence)
    evidence["scheduled_has_time"] = scheduled_has_time
    evidence["source_endpoint"] = source_endpoint
    opaque_id = clean_text(raw.get("id"), max_len=120)
    if opaque_id:
        evidence["provider_internal_id"] = opaque_id
    if isinstance(raw.get("coverage_mlive"), bool):
        evidence["coverage_mlive"] = raw["coverage_mlive"]
    home_slug = clean_text(raw.get("home_slug"), max_len=120)
    away_slug = clean_text(raw.get("away_slug"), max_len=120)
    if home_slug:
        evidence["home_slug"] = home_slug
    if away_slug:
        evidence["away_slug"] = away_slug

    return ExternalMatch(
        id=f"{provider}:{slug}",
        provider=provider,
        provider_match_id=slug,
        name=name,
        match_status=validation.status,
        status_text=status_text,
        match_format=match_format,
        category=category,
        is_womens=is_womens,
        tournament_name=competition,
        country=country,
        venue=venue,
        scheduled_at=scheduled_at,
        home_team=home_team,
        away_team=away_team,
        scores=tuple(scores),
        target_runs=None,
        toss_info=None,
        result_summary=result_summary,
        winner=winner,
        source_updated_at=provider_updated_at or now_utc,
        source_endpoint=source_endpoint,
        last_provider_fetch_at=now_utc,
        last_successful_sync_at=now_utc,
        provider_updated_at=provider_updated_at,
        is_stale=False,
        status_confidence=validation.confidence,
        status_reason=validation.reason,
        scheduled_has_time=scheduled_has_time,
        raw_status=evidence,
    )


def _inning_entry_started(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    runs = safe_int(entry.get("runs")) or 0
    wickets = safe_int(entry.get("wickets")) or 0
    balls = parse_sportscore_overs_to_balls(entry.get("overs")) or 0
    return runs > 0 or wickets > 0 or balls > 0


def _match_scorecard_inning_label(
    inning_num: int,
    batting_runs: int | None,
    raw_match: dict[str, Any],
    home_team: str,
    away_team: str,
    *,
    total_sc_innings: int = 0,
    status_text: str | None = None,
) -> str:
    """Resolve an inning's team name strictly when home/away innings unambiguously match."""
    home_inns = raw_match.get("home_innings") if isinstance(raw_match.get("home_innings"), list) else []
    away_inns = raw_match.get("away_innings") if isinstance(raw_match.get("away_innings"), list) else []
    if len(home_inns) == 1 and len(away_inns) == 1:
        if batting_runs is not None:
            h_runs = safe_int(home_inns[0].get("runs")) if isinstance(home_inns[0], dict) else None
            a_runs = safe_int(away_inns[0].get("runs")) if isinstance(away_inns[0], dict) else None
            if h_runs == batting_runs and a_runs != batting_runs:
                return f"{home_team} Inning 1"
            if a_runs == batting_runs and h_runs != batting_runs:
                return f"{away_team} Inning 1"
        if inning_num == 1:
            home_started = _inning_entry_started(home_inns[0])
            away_started = _inning_entry_started(away_inns[0])
            if home_started and not away_started:
                return f"{home_team} Inning 1"
            if away_started and not home_started:
                return f"{away_team} Inning 1"
            if total_sc_innings == 1 and status_text:
                status_norm = status_text.strip().lower()
                if "1st innings (home)" in status_norm:
                    return f"{home_team} Inning 1"
                if "1st innings (away)" in status_norm:
                    return f"{away_team} Inning 1"
    return f"Inning {inning_num}"


def _extract_structured_ball_events(
    raw_comm: Any,
    home_team: str,
    away_team: str,
) -> tuple[str, ...]:
    """Normalize SportScore `cricket_commentary` strictly as factual structured delivery events.

    Never invents prose commentary or batter/bowler names that SportScore omits.
    """
    if not isinstance(raw_comm, dict):
        return ()
    inns = raw_comm.get("innings")
    if not isinstance(inns, list):
        return ()
    events: list[str] = []
    for inn in inns[:4]:
        if not isinstance(inn, dict):
            continue
        inn_num = safe_int(inn.get("inning"))
        side = str(inn.get("team") or "").strip().lower()
        team_lbl = home_team if side == "home" else (away_team if side == "away" else f"Inning {inn_num or '?'}")
        overs_list = inn.get("overs")
        if not isinstance(overs_list, list):
            continue
        for ov in overs_list[:150]:
            if not isinstance(ov, dict):
                continue
            ov_num = safe_int(ov.get("over"))
            balls = ov.get("balls")
            if not isinstance(balls, list):
                continue
            for b in balls[:20]:
                if not isinstance(b, dict):
                    continue
                b_num = safe_int(b.get("ball"))
                b_runs = safe_int(b.get("runs"))
                extra = clean_text(b.get("extra"), max_len=16)
                if ov_num is None or b_num is None or b_runs is None:
                    continue
                # Provider uses 1-indexed over numbers (over=1 -> 0.1..0.6).
                disp_ov = f"{max(0, ov_num - 1)}.{b_num}"
                run_word = "run" if b_runs == 1 else "runs"
                extra_part = f" ({extra})" if extra else ""
                events.append(f"{team_lbl} · {disp_ov} ov · {b_runs} {run_word}{extra_part}")
    return tuple(events[:400])


def normalize_sportscore_scorecard(
    payload: Any,
    *,
    fallback_slug: str,
    provider: str = "sportscore",
    fetched_at: datetime | None = None,
) -> tuple[ExternalMatchScorecard, ExternalMatch | None]:
    """Normalize a SportScore /api/v1/match/ response without fabricating missing fields."""
    now_utc = fetched_at or datetime.now(timezone.utc)
    if not isinstance(payload, dict):
        return (
            ExternalMatchScorecard(
                match_id=f"{provider}:{fallback_slug}",
                provider=provider,
                provider_match_id=fallback_slug,
                fetched_at=now_utc,
            ),
            None,
        )

    raw_match = payload.get("match") if isinstance(payload.get("match"), dict) else payload
    updated_raw = payload.get("updated")
    provider_updated_at, _has_t = parse_utc_datetime_with_precision(updated_raw)

    match = normalize_sportscore_match(
        raw_match,
        provider=provider,
        source_endpoint="sportscore_match",
        fetched_at=now_utc,
        provider_updated_at=provider_updated_at,
    )
    resolved_slug = match.provider_match_id if match else fallback_slug
    home_name = match.home_team.name if match else (clean_text(raw_match.get("home"), max_len=120) or "Home")
    away_name = match.away_team.name if match else (clean_text(raw_match.get("away"), max_len=120) or "Away")

    innings_out: list[ExternalScorecardInnings] = []
    sc_root = raw_match.get("scorecard")
    if isinstance(sc_root, dict) and isinstance(sc_root.get("innings"), list):
        sc_innings_list = sc_root["innings"][:10]
        total_sc_innings = len(sc_innings_list)
        match_status_text = match.status_text if match else clean_text(raw_match.get("status_text"), max_len=160)
        for idx, sc in enumerate(sc_innings_list, start=1):
            if not isinstance(sc, dict):
                continue
            inn_num = safe_int(sc.get("inning")) or idx
            batting_runs = safe_int(sc.get("batting_runs"))
            batting_balls = safe_int(sc.get("batting_balls"))
            extras_total = safe_int(sc.get("extras"))
            label = _match_scorecard_inning_label(
                inn_num,
                batting_runs,
                raw_match,
                home_name,
                away_name,
                total_sc_innings=total_sc_innings,
                status_text=match_status_text,
            )

            batting_out: list[ExternalBattingEntry] = []
            if isinstance(sc.get("batting"), list):
                for bat in sc["batting"]:
                    if not isinstance(bat, dict):
                        continue
                    pname = clean_text(bat.get("name"), max_len=120)
                    if not pname:
                        continue
                    dismissal = clean_text(bat.get("dismissal"), max_len=140)
                    if dismissal is None and bat.get("out") is False:
                        dismissal = "not out"
                    batting_out.append(
                        ExternalBattingEntry(
                            player_name=pname,
                            dismissal=dismissal,
                            runs=safe_int(bat.get("runs")),
                            balls=safe_int(bat.get("balls")),
                            fours=safe_int(bat.get("fours")),
                            sixes=safe_int(bat.get("sixes")),
                            strike_rate=safe_float(bat.get("sr")),
                            provider_player_id=None,  # SportScore omits player IDs
                        )
                    )

            bowling_out: list[ExternalBowlingEntry] = []
            if isinstance(sc.get("bowling"), list):
                for bowl in sc["bowling"]:
                    if not isinstance(bowl, dict):
                        continue
                    bname = clean_text(bowl.get("name"), max_len=120)
                    if not bname:
                        continue
                    bowling_out.append(
                        ExternalBowlingEntry(
                            player_name=bname,
                            overs=_normalize_overs_string(bowl.get("overs")),
                            maidens=safe_int(bowl.get("maidens")),
                            runs=safe_int(bowl.get("runs")),
                            wickets=safe_int(bowl.get("wickets")),
                            economy=safe_float(bowl.get("econ")),
                            wides=None,  # SportScore omits wides
                            no_balls=None,  # SportScore omits no-balls
                            provider_player_id=None,  # SportScore omits player IDs
                        )
                    )

            total_summary: str | None = None
            if batting_runs is not None:
                # Prefer legal balls summed from bowling lines when present, because SportScore's
                # batting_balls can include wides/no-balls and display e.g. "16 ov" for 15.4 legal ov.
                legal_bowl_balls = sum(
                    parse_sportscore_overs_to_balls(bw.overs) or 0
                    for bw in bowling_out
                    if bw.overs is not None
                )
                summary_balls = legal_bowl_balls if legal_bowl_balls > 0 else (batting_balls or 0)
                if summary_balls > 0:
                    ov_q, ov_r = divmod(summary_balls, 6)
                    ov_disp = f"{ov_q}" if ov_r == 0 else f"{ov_q}.{ov_r}"
                    total_summary = f"{batting_runs} ({ov_disp} ov)"
                else:
                    total_summary = f"{batting_runs}"

            innings_out.append(
                ExternalScorecardInnings(
                    inning=label,
                    batting=tuple(batting_out),
                    bowling=tuple(bowling_out),
                    extras_total=extras_total,
                    extras_detail=None,
                    total_summary=total_summary,
                    fall_of_wickets=(),
                )
            )

    ball_events = _extract_structured_ball_events(
        raw_match.get("cricket_commentary"),
        home_name,
        away_name,
    )

    return (
        ExternalMatchScorecard(
            match_id=f"{provider}:{resolved_slug}",
            provider=provider,
            provider_match_id=resolved_slug,
            innings=tuple(innings_out),
            partnerships=(),
            ball_by_ball_available=len(ball_events) > 0,
            ball_by_ball=ball_events,
            toss_info=None,
            result_summary=match.result_summary if match else None,
            winner=match.winner if match else None,
            player_of_the_match=None,
            fetched_at=now_utc,
        ),
        match,
    )
