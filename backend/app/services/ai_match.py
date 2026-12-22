"""Grounded match context builder, AI commentary prompts, Ask the Match, and throttling."""

import asyncio
from collections import defaultdict, deque
from dataclasses import dataclass
import json
import logging
import re
import time
from typing import Any
from uuid import UUID

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.config import Settings, get_settings
from app.core.redis import RedisManager, redis_manager
from app.models.ball import Ball
from app.models.innings import Innings
from app.models.match import Match
from app.services.gemini import GeminiClient, gemini_client
from app.services.matches import MatchNotFoundError
from app.services.scorecard import calculate_innings_scorecards, calculate_scorecard

logger = logging.getLogger(__name__)

_OFF_TOPIC_REDIRECT = (
    "I can only answer questions about this cricket match. "
    "Try asking about the score, overs, wickets, extras, recent deliveries, or player stats."
)
_INSUFFICIENT_DATA_REPLY = (
    "That information is not available in the stored match data yet."
)
_NO_PLAYER_DATA_REPLY = (
    "Player-level statistics are not available in the stored match data."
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
    "Never invent player actions, shot names not implied by runs, injuries, crowds, records, "
    "or events not present in the JSON. If striker or bowler is null, omit player names."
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


def build_commentary_prompts(ctx: DeliveryCommentaryContext) -> tuple[str, str]:
    """Build grounded (system_instruction, user_prompt) for one persisted ball."""
    payload = {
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
        "is_wicket": ctx.is_wicket,
        "wicket_type": ctx.wicket_type,
        "is_legal_delivery": ctx.is_legal_delivery,
        "is_simulated": ctx.is_simulated,
        "score_after_ball": f"{ctx.innings_score}/{ctx.innings_wickets}",
        "overs_after_ball": ctx.innings_overs,
    }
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
                if ball.is_wicket and ball.wicket_type != "run_out":
                    bstats["wickets"] += 1

        innings_context.append(
            {
                "innings_number": inn.innings_number,
                "batting_team": inn.batting_team.name,
                "bowling_team": inn.bowling_team.name,
                "is_completed": inn.is_completed,
                "target_runs": inn.target_runs,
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

    user_prompt = (
        f"MATCH_DATA={json.dumps(context, separators=(',', ':'))}\n"
        f"QUESTION={cleaned_question}"
    )
    raw_answer, _model = await client.generate_text(
        system_instruction=ASK_SYSTEM_INSTRUCTION,
        user_prompt=user_prompt,
        max_output_tokens=220,
        temperature=0.1,
        settings=cfg,
    )
    answer = " ".join(raw_answer.split()).strip()
    if cfg.gemini_api_key is not None:
        secret_val = cfg.gemini_api_key.get_secret_value()
        if secret_val and secret_val in answer:
            logger.warning("Redacted unexpected secret echo from AI response.")
            return _INSUFFICIENT_DATA_REPLY
    return answer or _INSUFFICIENT_DATA_REPLY


class AskRateLimiter:
    """Per-user fixed-window rate limiter using Redis when connected, memory otherwise."""

    def __init__(self, redis_mgr: RedisManager = redis_manager) -> None:
        self._redis_manager = redis_mgr
        self._lock = asyncio.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    async def allow(self, user_id: UUID, limit_per_minute: int) -> bool:
        key = f"krikbuzz:ask-rl:{user_id}"
        client = self._redis_manager.client if self._redis_manager.is_connected else None
        if client is not None:
            try:
                count = await client.incr(key)
                if count == 1:
                    await client.expire(key, 60)
                return int(count) <= limit_per_minute
            except (RedisError, OSError, TimeoutError) as exc:
                logger.warning(
                    "Redis rate limit unavailable (%s); falling back to memory limiter.",
                    type(exc).__name__,
                )

        now = time.monotonic()
        cutoff = now - 60.0
        async with self._lock:
            bucket = self._buckets[str(user_id)]
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= limit_per_minute:
                return False
            bucket.append(now)
            return True


ask_rate_limiter = AskRateLimiter()
