"""Grounded match context builder, AI commentary prompts, Ask the Match, and throttling."""

import asyncio
from collections import defaultdict, deque
from dataclasses import dataclass
import json
import logging
import math
import re
import time
from typing import Any
from uuid import UUID, uuid4

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.config import Settings, get_settings
from app.core.redis import RedisManager, redis_manager
from app.models.ball import Ball
from app.models.innings import Innings
from app.models.match import Match
from app.services.gemini import GeminiClient, GeminiError, gemini_client
from app.services.matches import MatchNotFoundError
from app.services.scorecard import calculate_innings_scorecards, calculate_scorecard

logger = logging.getLogger(__name__)

_OFF_TOPIC_REDIRECT = (
    "I can only answer questions about this cricket match. "
    "Try asking about the score, overs, wickets, extras, recent deliveries, or player stats."
)
_INSUFFICIENT_DATA_REPLY = (
    "I don't have enough match data to answer that yet. "
    "(Not available in stored match data.)"
)
_NO_PLAYER_DATA_REPLY = (
    "I don't have enough match data to answer that yet. "
    "(Player-level statistics are not available in the stored match data.)"
)

_CRICKET_KEYWORDS = (
    "match",
    "score",
    "run",
    "runs",
    "wicket",
    "wickets",
    "over",
    "overs",
    "ball",
    "balls",
    "innings",
    "batter",
    "batsman",
    "bowler",
    "striker",
    "non-striker",
    "extra",
    "extras",
    "wide",
    "no-ball",
    "no ball",
    "bye",
    "leg-bye",
    "leg bye",
    "boundary",
    "four",
    "six",
    "rate",
    "target",
    "team",
    "batting",
    "bowling",
    "chase",
    "chasing",
    "partnership",
    "dismiss",
    "out",
    "summary",
    "status",
    "venue",
    "who",
    "lead",
    "highest",
    "most",
    "best",
    "top",
    "last",
    "latest",
    "recent",
    "current",
    "ahead",
    "need",
)

_OBVIOUS_OFF_TOPIC_PATTERNS = re.compile(
    r"\b(weather|recipe|cook|movie|president|election|capital of|poem|joke|"
    r"homework|python code|javascript|bitcoin|stock price|cryptocurrency|translate)\b",
    re.IGNORECASE,
)
_PLAYER_STATS_QUERY = re.compile(
    r"\b(who scored|most runs|top scorer|highest scorer|most wickets|best bowler|"
    r"striker|bowler|batter|batsman|partnership|dismissed)\b",
    re.IGNORECASE,
)
_BALL_STATS_QUERY = re.compile(
    r"\b(who|most|top|highest|best|last|latest|recent|runs?|wickets?|overs?|extras?|wide|no[- ]?ball|rate|boundaries?|fours?|sixes?|balls?)\b",
    re.IGNORECASE,
)

MAX_COMMENTARY_LENGTH = 240
MAX_CONTEXT_RECENT_BALLS = 20

COMMENTARY_SYSTEM_INSTRUCTION = (
    "You are a concise, factual cricket commentator. Write EXACTLY ONE single line "
    "(under 25 words, no markdown, no newlines) describing ONLY the delivery given in JSON. "
    "Mention batter, bowler, runs, boundaries, wickets, and extras only when supported by the JSON. "
    "Never invent player actions, shot names not implied by runs, injuries, crowds, records, "
    "or events not present in the JSON. If striker or bowler is null, omit that player's name."
)

ASK_SYSTEM_INSTRUCTION = (
    "You are Krikbuzz Live's match assistant. Answer concisely for cricket fans using ONLY "
    "the verified MATCH_DATA JSON supplied by the backend. Never invent scores, overs, "
    "players, partnerships, injuries, weather, or historical facts. If the answer is not "
    "supported by MATCH_DATA, reply exactly: "
    "'That information is not available in the stored match data.' "
    "If the question is unrelated to this match, politely redirect the user to match questions. "
    "Keep answers concise (1 to 3 short sentences, plain text)."
)


@dataclass(frozen=True)
class DeliveryCommentaryContext:
    """Verified persisted delivery snapshot fed into commentary generation."""

    match_id: str
    competition_name: str
    batting_team: str
    bowling_team: str
    innings_number: int
    sequence_number: int
    over_number: int
    ball_in_over: int
    striker: str | None
    non_striker: str | None
    bowler: str | None
    batsman_runs: int
    extras: int
    total_runs: int
    extra_type: str | None
    is_wicket: bool
    wicket_type: str | None
    is_legal_delivery: bool
    is_simulated: bool
    innings_score: int
    innings_wickets: int
    innings_overs: str
    dismissal_details: dict[str, Any] | None = None


def build_commentary_prompts(ctx: DeliveryCommentaryContext) -> tuple[str, str]:
    """Build grounded (system_instruction, user_prompt) for one persisted ball."""
    payload: dict[str, Any] = {
        "match_id": ctx.match_id,
        "innings": ctx.innings_number,
        "batting_team": ctx.batting_team,
        "bowling_team": ctx.bowling_team,
        "seq": ctx.sequence_number,
        "over_number": ctx.over_number,
        "ball_in_over": ctx.ball_in_over,
        "striker": ctx.striker,
        "bowler": ctx.bowler,
        "batsman_runs": ctx.batsman_runs,
        "extras": ctx.extras,
        "total_runs": ctx.total_runs,
        "extra_type": ctx.extra_type,
        "is_boundary_four": ctx.batsman_runs == 4 and ctx.extra_type != "wide",
        "is_boundary_six": ctx.batsman_runs == 6 and ctx.extra_type != "wide",
        "is_wicket": ctx.is_wicket,
        "wicket_type": ctx.wicket_type,
        "is_legal_delivery": ctx.is_legal_delivery,
        "is_simulated": ctx.is_simulated,
        "score_after_ball": f"{ctx.innings_score}/{ctx.innings_wickets}",
        "overs_after_ball": ctx.innings_overs,
    }
    if ctx.is_wicket and ctx.dismissal_details:
        payload["dismissal_details"] = ctx.dismissal_details
    user_prompt = f"DELIVERY_DATA={json.dumps(payload, separators=(',', ':'))}"
    return COMMENTARY_SYSTEM_INSTRUCTION, user_prompt


def sanitize_one_line_commentary(raw_text: str) -> str:
    """Normalize provider output to a single concise line."""
    first_line = next((line.strip() for line in raw_text.splitlines() if line.strip()), "")
    normalized = " ".join(first_line.split())
    normalized = normalized.strip("`\"'")
    if len(normalized) > MAX_COMMENTARY_LENGTH:
        normalized = normalized[: MAX_COMMENTARY_LENGTH - 1].rstrip() + "…"
    return normalized


def is_off_topic_question(question: str) -> bool:
    """Detect clearly unrelated questions before invoking Gemini."""
    cleaned = question.strip().lower()
    if _OBVIOUS_OFF_TOPIC_PATTERNS.search(cleaned):
        return True
    return not any(keyword in cleaned for keyword in _CRICKET_KEYWORDS)


_NON_BOWLER_WICKET_TYPES = frozenset(
    {
        "run_out",
        "run out",
        "retired_hurt",
        "retired hurt",
        "retired_out",
        "retired out",
        "obstructing_field",
        "obstructing the field",
        "timed_out",
        "timed out",
        "handled_ball",
        "handled the ball",
        "absent_hurt",
        "absent hurt",
    }
)


def _is_bowler_wicket(wicket_type: str | None) -> bool:
    if not wicket_type:
        return True
    return wicket_type.strip().lower() not in _NON_BOWLER_WICKET_TYPES


def build_match_context(db: Session, match_id: str) -> dict[str, Any]:
    """Assemble bounded, verified JSON context exclusively from PostgreSQL."""
    match = (
        db.scalars(
            select(Match)
            .options(
                joinedload(Match.home_team),
                joinedload(Match.away_team),
                joinedload(Match.innings).joinedload(Innings.batting_team),
                joinedload(Match.innings).joinedload(Innings.bowling_team),
            )
            .where(Match.id == match_id)
        )
        .unique()
        .first()
    )
    if match is None:
        raise MatchNotFoundError(f"Match '{match_id}' was not found.")

    balls = list(
        db.scalars(
            select(Ball)
            .where(Ball.match_id == match.id)
            .order_by(Ball.sequence_number.asc())
        ).all()
    )
    scorecards_by_innings = calculate_innings_scorecards(balls)
    empty_sc = calculate_scorecard(())

    innings_number_by_id: dict[UUID, int] = {}
    innings_context: list[dict[str, Any]] = []
    for inn in sorted(match.innings, key=lambda item: item.innings_number):
        innings_number_by_id[inn.id] = inn.innings_number
        sc = scorecards_by_innings.get(inn.id, empty_sc)
        inn_balls = [b for b in balls if b.innings_id == inn.id]

        batter_totals: dict[str, dict[str, int]] = {}
        bowler_totals: dict[str, dict[str, int]] = {}
        partnerships: list[dict[str, Any]] = []
        p_runs = 0
        p_balls = 0
        p_pair: tuple[str, str] | None = None
        for ball in inn_balls:
            if ball.striker_name:
                stats = batter_totals.setdefault(
                    ball.striker_name, {"runs": 0, "balls_faced": 0}
                )
                stats["runs"] += ball.batsman_runs
                if ball.extra_type != "wide":
                    stats["balls_faced"] += 1
            if ball.bowler_name:
                bstats = bowler_totals.setdefault(
                    ball.bowler_name, {"runs_conceded": 0, "wickets": 0, "legal_balls": 0}
                )
                if ball.extra_type not in {"bye", "leg_bye", "penalty"}:
                    bstats["runs_conceded"] += ball.total_runs
                if ball.is_legal_delivery:
                    bstats["legal_balls"] += 1
                if ball.is_wicket and _is_bowler_wicket(ball.wicket_type):
                    bstats["wickets"] += 1
            if ball.striker_name and ball.non_striker_name:
                pair = tuple(sorted((ball.striker_name, ball.non_striker_name)))
                if p_pair is None:
                    p_pair = pair
                p_runs += ball.total_runs
                if ball.is_legal_delivery:
                    p_balls += 1
                if ball.is_wicket:
                    partnerships.append(
                        {"batters": list(p_pair), "runs": p_runs, "balls": p_balls, "completed": True}
                    )
                    p_pair = None
                    p_runs = 0
                    p_balls = 0
        if p_pair is not None and (p_runs > 0 or p_balls > 0):
            partnerships.append(
                {"batters": list(p_pair), "runs": p_runs, "balls": p_balls, "completed": False}
            )

        runs_remaining: int | None = None
        required_run_rate: float | None = None
        if inn.target_runs is not None:
            runs_remaining = max(0, inn.target_runs - sc.total_runs)
            balls_rem = max(0, match.overs_limit * 6 - sc.legal_balls)
            if not inn.is_completed and runs_remaining > 0 and balls_rem > 0:
                required_run_rate = round(runs_remaining / (balls_rem / 6.0), 2)
            elif runs_remaining == 0:
                required_run_rate = 0.0

        innings_context.append(
            {
                "innings_number": inn.innings_number,
                "batting_team": inn.batting_team.name,
                "bowling_team": inn.bowling_team.name,
                "is_completed": inn.is_completed,
                "target_runs": inn.target_runs,
                "runs_remaining": runs_remaining,
                "required_run_rate": required_run_rate,
                "current_striker": inn.striker_name,
                "current_non_striker": inn.non_striker_name,
                "current_bowler": inn.bowler_name,
                "score": sc.total_runs,
                "batsman_runs": sc.batsman_runs,
                "wickets": sc.wickets,
                "legal_balls": sc.legal_balls,
                "overs": sc.overs,
                "run_rate": sc.run_rate,
                "extras": {
                    "total": sc.extras,
                    "wide": sc.extras_breakdown.wide,
                    "no_ball": sc.extras_breakdown.no_ball,
                    "bye": sc.extras_breakdown.bye,
                    "leg_bye": sc.extras_breakdown.leg_bye,
                    "penalty": sc.extras_breakdown.penalty,
                },
                "partnerships": sorted(
                    partnerships, key=lambda p: (-p["runs"], p["balls"])
                ),
                "batters": [
                    {"name": name, **stats}
                    for name, stats in sorted(
                        batter_totals.items(),
                        key=lambda item: (-item[1]["runs"], item[0]),
                    )
                ],
                "bowlers": [
                    {"name": name, **stats}
                    for name, stats in sorted(
                        bowler_totals.items(),
                        key=lambda item: (-item[1]["wickets"], item[1]["runs_conceded"], item[0]),
                    )
                ],
            }
        )

    recent_balls = [
        {
            "seq": b.sequence_number,
            "innings": innings_number_by_id.get(b.innings_id),
            "over": b.over_number,
            "ball_in_over": b.ball_in_over,
            "striker": b.striker_name,
            "bowler": b.bowler_name,
            "batsman_runs": b.batsman_runs,
            "extras": b.extras,
            "total_runs": b.total_runs,
            "extra_type": b.extra_type,
            "is_wicket": b.is_wicket,
            "wicket_type": b.wicket_type,
            "is_legal_delivery": b.is_legal_delivery,
            "is_simulated": b.is_simulated,
        }
        for b in balls[-MAX_CONTEXT_RECENT_BALLS:]
    ]

    has_player_names = any(b.striker_name or b.bowler_name for b in balls)

    return {
        "match_id": match.id,
        "competition_name": match.competition_name,
        "venue": match.venue,
        "match_status": match.match_status,
        "current_innings": match.current_innings,
        "overs_limit": match.overs_limit,
        "home_team": {"name": match.home_team.name, "short_name": match.home_team.short_name},
        "away_team": {"name": match.away_team.name, "short_name": match.away_team.short_name},
        "total_persisted_balls": len(balls),
        "has_player_tracking": has_player_names,
        "innings": innings_context,
        "recent_balls": recent_balls,
    }


def compute_match_fact(context: dict[str, Any], question: str) -> str | None:
    """Compute exact deterministic answers from stored match context without LLM arithmetic."""
    q = " ".join(question.strip().lower().split())
    innings_list: list[dict[str, Any]] = context.get("innings") or []
    active_num = context.get("current_innings")
    active = next((i for i in innings_list if i.get("innings_number") == active_num), None)
    if active is None and innings_list:
        active = innings_list[-1]

    if context.get("total_persisted_balls", 0) == 0 and _BALL_STATS_QUERY.search(q):
        return _INSUFFICIENT_DATA_REPLY

    if not innings_list or active is None:
        return _INSUFFICIENT_DATA_REPLY

    all_batters = [b for inn in innings_list for b in (inn.get("batters") or [])]
    all_bowlers = [b for inn in innings_list for b in (inn.get("bowlers") or [])]
    all_partnerships = [p for inn in innings_list for p in (inn.get("partnerships") or [])]

    # Top scorer / most runs (handles ties accurately)
    if re.search(r"\b(top scorer|highest scorer|highest run scorer|most runs|who scored the most)\b", q):
        if not all_batters:
            return _INSUFFICIENT_DATA_REPLY
        max_runs = max(b["runs"] for b in all_batters)
        leaders = [b for b in all_batters if b["runs"] == max_runs]
        if len(leaders) > 1:
            joined = "; ".join(f"{b['name']} ({b['runs']} runs, {b['balls_faced']} balls)" for b in leaders)
            return f"Tied top scorers: {joined}."
        best = leaders[0]
        return (
            f"{best['name']} is the top scorer with {best['runs']} runs "
            f"off {best['balls_faced']} balls."
        )

    # Most wickets / top bowler (bowler wickets only + ties)
    if re.search(r"\b(most wickets|highest wicket|top wicket|best bowler|who took the most)\b", q):
        if not all_bowlers:
            return _INSUFFICIENT_DATA_REPLY
        with_wkts = [b for b in all_bowlers if b["wickets"] > 0]
        if not with_wkts:
            return _INSUFFICIENT_DATA_REPLY
        max_wkts = max(b["wickets"] for b in with_wkts)
        leaders = [b for b in with_wkts if b["wickets"] == max_wkts]
        if len(leaders) > 1:
            joined = "; ".join(
                f"{b['name']} ({b['wickets']} wkts for {b['runs_conceded']} runs)"
                for b in leaders
            )
            return f"Tied highest wicket takers: {joined}."
        best = leaders[0]
        return (
            f"{best['name']} has taken the most wickets with {best['wickets']} "
            f"wicket{'s' if best['wickets'] != 1 else ''} for {best['runs_conceded']} runs."
        )

    # Match result / winner (completed matches only)
    if re.search(r"\b(who won|winner|result|won by)\b", q):
        if context.get("match_status") != "completed" or len(innings_list) < 2:
            return (
                f"Match status is {context.get('match_status')}; no official final result is available yet."
            )
        i1, i2 = innings_list[0], innings_list[1]
        if i2["score"] > i1["score"]:
            wkts_left = max(0, 10 - i2["wickets"])
            return f"{i2['batting_team']} won by {wkts_left} wicket{'s' if wkts_left != 1 else ''}."
        if i1["score"] > i2["score"]:
            margin = i1["score"] - i2["score"]
            return f"{i1['batting_team']} won by {margin} run{'s' if margin != 1 else ''}."
        return "Match tied."

    # Specific innings summary
    inn_m = re.search(r"\b(first|1st|second|2nd)\s+inn(?:ing|ings)?\b", q)
    if inn_m:
        target_num = 1 if inn_m.group(1) in {"first", "1st"} else 2
        target_inn = next((i for i in innings_list if i.get("innings_number") == target_num), None)
        if target_inn is None:
            return _INSUFFICIENT_DATA_REPLY
        return (
            f"Innings {target_num} ({target_inn['batting_team']}): "
            f"{target_inn['score']}/{target_inn['wickets']} in {target_inn['overs']} overs "
            f"(extras: {target_inn['extras']['total']})."
        )

    # Specific batter runs ("how many runs did X score")
    batter_q = re.search(r"how many runs did ([a-z][a-z\s.'-]{1,40}?)\s+(?:score|make|get)\b", q)
    if batter_q:
        target_name = batter_q.group(1).strip()
        match_batter = next(
            (b for b in all_batters if target_name in b["name"].lower()),
            None,
        )
        if match_batter is None:
            return _INSUFFICIENT_DATA_REPLY
        return (
            f"{match_batter['name']} has scored {match_batter['runs']} runs "
            f"off {match_batter['balls_faced']} balls."
        )

    # Highest partnership
    if "partnership" in q:
        if not all_partnerships:
            return _INSUFFICIENT_DATA_REPLY
        best_p = max(all_partnerships, key=lambda p: (p["runs"], -p["balls"]))
        b1, b2 = best_p["batters"]
        return (
            f"The highest partnership is {best_p['runs']} runs "
            f"({best_p['balls']} balls) between {b1} and {b2}."
        )

    # Target & required run rate
    if "required run rate" in q or "rrr" in q:
        if active.get("required_run_rate") is None or active.get("target_runs") is None:
            return _INSUFFICIENT_DATA_REPLY
        return (
            f"The required run rate is {active['required_run_rate']:.2f} "
            f"(target {active['target_runs']}, {active['runs_remaining']} needed)."
        )

    if "target" in q:
        if active.get("target_runs") is None:
            return _INSUFFICIENT_DATA_REPLY
        rem = active.get("runs_remaining")
        suffix = f" ({rem} runs remaining)." if rem is not None else "."
        return f"The target is {active['target_runs']} runs{suffix}"

    # Current run rate
    if "current run rate" in q or "run rate" in q or "crr" in q:
        return (
            f"The current run rate is {active['run_rate']:.2f} "
            f"({active['score']}/{active['wickets']} in {active['overs']} overs)."
        )

    # Wickets fallen
    if re.search(r"\bhow many wickets\b|\btotal wickets\b", q):
        return (
            f"{active['wickets']} wicket{'s have' if active['wickets'] != 1 else ' has'} "
            f"fallen in innings {active['innings_number']} ({active['score']}/{active['wickets']})."
        )

    # Total score / runs
    if re.search(r"\b(total runs|current score|what is the score)\b", q):
        return (
            f"{active['batting_team']} are {active['score']}/{active['wickets']} "
            f"after {active['overs']} overs."
        )

    return None


async def answer_match_question(
    context: dict[str, Any],
    question: str,
    *,
    client: GeminiClient = gemini_client,
    settings: Settings | None = None,
) -> str:
    """Answer a match question strictly from verified database context."""
    cfg = settings or get_settings()
    cleaned_question = question.strip()

    if is_off_topic_question(cleaned_question):
        return _OFF_TOPIC_REDIRECT

    if context["total_persisted_balls"] == 0 and _BALL_STATS_QUERY.search(cleaned_question):
        return _INSUFFICIENT_DATA_REPLY

    if not context["has_player_tracking"] and _PLAYER_STATS_QUERY.search(cleaned_question):
        return _NO_PLAYER_DATA_REPLY

    verified_fact = compute_match_fact(context, cleaned_question)
    fact_line = f"VERIFIED_FACT={verified_fact}\n" if verified_fact else ""

    if verified_fact and cfg.gemini_api_key is None:
        return verified_fact

    user_prompt = (
        f"MATCH_DATA={json.dumps(context, separators=(',', ':'))}\n"
        f"{fact_line}"
        f"QUESTION={cleaned_question}"
    )
    try:
        raw_answer, _model = await client.generate_text(
            system_instruction=ASK_SYSTEM_INSTRUCTION,
            user_prompt=user_prompt,
            max_output_tokens=220,
            temperature=0.1,
            settings=cfg,
        )
    except GeminiError as exc:
        if verified_fact:
            logger.warning(
                "Ask Match AI Gemini phrasing failed (%s); returning deterministic verified fact.",
                exc.category,
            )
            return verified_fact
        raise
    answer = " ".join(raw_answer.split()).strip()
    if cfg.gemini_api_key is not None:
        secret_val = cfg.gemini_api_key.get_secret_value()
        if secret_val and secret_val in answer:
            logger.warning("Redacted unexpected secret echo from AI response.")
            return _INSUFFICIENT_DATA_REPLY
    return answer or _INSUFFICIENT_DATA_REPLY


# Atomic Redis Lua sliding-window limiter using Redis server TIME (zero cross-instance skew).
# KEYS[1]: sorted set key | ARGV[1]: window_ms | ARGV[2]: limit | ARGV[3]: unique member id
# Returns {allowed (1 or 0), retry_after_seconds}.
_SLIDING_WINDOW_LUA = """
local t = redis.call('TIME')
local now_ms = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local window_ms = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
local member = ARGV[3]
local cutoff_ms = now_ms - window_ms
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', cutoff_ms)
local count = redis.call('ZCARD', KEYS[1])
if count >= limit then
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  local retry_ms = window_ms
  if oldest and oldest[2] then
    retry_ms = math.max(1000, window_ms - (now_ms - tonumber(oldest[2])))
  end
  redis.call('PEXPIRE', KEYS[1], window_ms + 1000)
  return {0, math.ceil(retry_ms / 1000)}
end
redis.call('ZADD', KEYS[1], now_ms, member)
redis.call('PEXPIRE', KEYS[1], window_ms + 1000)
return {1, 0}
"""


class RateLimiterUnavailableError(RuntimeError):
    """Raised when a fail-closed shared rate limiter cannot be enforced."""


class AskRateLimiter:
    """Per-user rolling sliding-window rate limiter using atomic Redis Lua.

    When fail_closed_when_configured=True and REDIS_URL is configured, Redis outages raise
    RateLimiterUnavailableError instead of falling back to per-process memory so multiple
    backend instances cannot bypass the shared limit.
    """

    def __init__(
        self,
        redis_mgr: RedisManager = redis_manager,
        *,
        key_prefix: str = "ask-rl",
        window_seconds: int = 60,
        fail_closed_when_configured: bool = False,
    ) -> None:
        self._redis_manager = redis_mgr
        self._key_prefix = key_prefix
        self._window_seconds = window_seconds
        self._fail_closed_when_configured = fail_closed_when_configured
        self._lock = asyncio.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    async def check_limit(
        self,
        user_id: UUID,
        limit: int,
        *,
        window_seconds: int | None = None,
    ) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds) for a rolling window of window_seconds."""
        effective_window = max(1, int(window_seconds if window_seconds is not None else self._window_seconds))
        safe_limit = max(1, int(limit))
        window_ms = effective_window * 1000
        key = f"krikbuzz:{self._key_prefix}:{user_id}"
        client = self._redis_manager.client if self._redis_manager.is_connected else None
        if client is None and self._fail_closed_when_configured and get_settings().is_redis_configured:
            # Attempt a bounded non-blocking reconnect (returns immediately while in backoff).
            if await self._redis_manager.ensure_connected():
                client = self._redis_manager.client if self._redis_manager.is_connected else None

        if client is not None:
            try:
                res = await client.eval(
                    _SLIDING_WINDOW_LUA,
                    1,
                    key,
                    str(window_ms),
                    str(safe_limit),
                    uuid4().hex,
                )
                allowed = bool(int(res[0]))
                retry_after = max(0, int(res[1])) if len(res) > 1 else (0 if allowed else effective_window)
                return allowed, (0 if allowed else max(1, retry_after))
            except (RedisError, OSError, TimeoutError, ValueError, TypeError, IndexError) as exc:
                self._redis_manager.mark_connection_failed(
                    failed_client=client,
                    reason=type(exc).__name__,
                )
                if self._fail_closed_when_configured and get_settings().is_redis_configured:
                    logger.warning(
                        "Shared Redis rate limit unavailable (%s); failing closed.",
                        type(exc).__name__,
                    )
                    raise RateLimiterUnavailableError(
                        "Shared rate limiting is temporarily unavailable."
                    ) from exc
                logger.warning(
                    "Redis rate limit unavailable (%s); falling back to per-process memory limiter.",
                    type(exc).__name__,
                )
        elif self._fail_closed_when_configured and get_settings().is_redis_configured:
            logger.warning("Shared Redis rate limit disconnected; failing closed.")
            raise RateLimiterUnavailableError(
                "Shared rate limiting is temporarily unavailable."
            )

        now = time.monotonic()
        cutoff = now - float(effective_window)
        async with self._lock:
            bucket = self._buckets[str(user_id)]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= safe_limit:
                retry_after = max(1, int(math.ceil((bucket[0] + float(effective_window)) - now)))
                return False, retry_after
            bucket.append(now)
            return True, 0

    async def allow(
        self,
        user_id: UUID,
        limit_per_minute: int,
        *,
        window_seconds: int | None = None,
    ) -> bool:
        allowed, _retry_after = await self.check_limit(
            user_id,
            limit_per_minute,
            window_seconds=window_seconds,
        )
        return allowed


ask_rate_limiter = AskRateLimiter(key_prefix="ask-rl")
