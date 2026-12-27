"""Evidence-grounded innings-end AI summary generator (Bonus G2).

Every summary is strictly backed by persisted deliveries and innings records.
A summary is marked 'completed' ONLY when exactly three distinct, verifiable
highlights can be extracted from stored data. Otherwise it is persisted as
'insufficient_data' — zero fabricated statistics or narratives.
"""

from collections import defaultdict
import json
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.config import Settings, get_settings
from app.models.ball import Ball
from app.models.innings import Innings
from app.models.innings_summary import InningsSummary
from app.models.match import Match
from app.services.gemini import GeminiClient, GeminiError, gemini_client
from app.services.matches import MatchNotFoundError
from app.services.scorecard import calculate_scorecard

logger = logging.getLogger(__name__)

_SUMMARY_SYSTEM_INSTRUCTION = (
    "You are a factual cricket broadcast editor. Write ONE concise overview sentence "
    "(under 30 words, plain text, no markdown) summarizing ONLY the verified INNINGS_FACTS JSON. "
    "Do NOT invent any runs, wickets, overs, player names, shot descriptions, or events not in JSON."
)


class InningsNotFoundError(LookupError):
    """Raised when the requested innings number does not exist for a match."""


def extract_supported_highlights(
    innings: Innings,
    balls: list[Ball],
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Deterministically build innings summary metrics and up to 3 grounded highlights."""
    sc = calculate_scorecard(balls)
    batting_team = innings.batting_team.name if innings.batting_team else "Batting team"
    bowling_team = innings.bowling_team.name if innings.bowling_team else "Bowling team"

    batter_runs: dict[str, dict[str, int]] = defaultdict(lambda: {"runs": 0, "balls": 0})
    bowler_stats: dict[str, dict[str, int]] = defaultdict(
        lambda: {"wickets": 0, "runs": 0, "legal_balls": 0}
    )
    over_runs: dict[int, int] = defaultdict(int)
    over_wickets: dict[int, int] = defaultdict(int)
    partnerships: list[dict[str, Any]] = []
    p_runs = 0
    p_balls = 0
    p_pair: tuple[str, str] | None = None
    fours = 0
    sixes = 0

    for ball in balls:
        over_runs[ball.over_number] += ball.total_runs
        if ball.is_wicket:
            over_wickets[ball.over_number] += 1
        if ball.batsman_runs == 4:
            fours += 1
        elif ball.batsman_runs == 6:
            sixes += 1

        if ball.striker_name:
            br = batter_runs[ball.striker_name]
            br["runs"] += ball.batsman_runs
            if ball.extra_type != "wide":
                br["balls"] += 1

        if ball.bowler_name:
            bs = bowler_stats[ball.bowler_name]
            if ball.extra_type not in {"bye", "leg_bye", "penalty"}:
                bs["runs"] += ball.total_runs
            if ball.is_legal_delivery:
                bs["legal_balls"] += 1
            if ball.is_wicket and ball.wicket_type != "run_out":
                bs["wickets"] += 1

        if ball.striker_name and ball.non_striker_name:
            pair = tuple(sorted((ball.striker_name, ball.non_striker_name)))
            if p_pair is None:
                p_pair = pair
            p_runs += ball.total_runs
            if ball.is_legal_delivery:
                p_balls += 1
            if ball.is_wicket:
                partnerships.append({"batters": p_pair, "runs": p_runs, "balls": p_balls})
                p_pair = None
                p_runs = 0
                p_balls = 0
    if p_pair is not None and (p_runs > 0 or p_balls > 0):
        partnerships.append({"batters": p_pair, "runs": p_runs, "balls": p_balls})

    candidates: list[dict[str, str]] = []

    # 1. Top batting contribution
    if batter_runs:
        name, stats = max(batter_runs.items(), key=lambda item: (item[1]["runs"], -item[1]["balls"]))
        if stats["runs"] > 0:
            candidates.append(
                {
                    "category": "batting",
                    "title": f"Top scorer: {name}",
                    "detail": f"{name} scored {stats['runs']} runs off {stats['balls']} balls for {batting_team}.",
                    "evidence": f"runs={stats['runs']}, balls={stats['balls']}",
                }
            )

    # 2. Key partnership
    if partnerships:
        best_p = max(partnerships, key=lambda p: (p["runs"], -p["balls"]))
        if best_p["runs"] >= 1:
            b1, b2 = best_p["batters"]
            candidates.append(
                {
                    "category": "partnership",
                    "title": f"Key stand: {best_p['runs']} runs",
                    "detail": f"{b1} and {b2} added {best_p['runs']} runs in {best_p['balls']} legal balls.",
                    "evidence": f"partnership_runs={best_p['runs']}, balls={best_p['balls']}",
                }
            )

    # 3. Leading bowling performance
    wicket_bowlers = [(n, s) for n, s in bowler_stats.items() if s["wickets"] > 0]
    if wicket_bowlers:
        b_name, b_st = min(wicket_bowlers, key=lambda item: (-item[1]["wickets"], item[1]["runs"]))
        ov_full, ov_rem = divmod(b_st["legal_balls"], 6)
        candidates.append(
            {
                "category": "bowling",
                "title": f"Bowling impact: {b_name}",
                "detail": (
                    f"{b_name} took {b_st['wickets']} wicket{'s' if b_st['wickets'] != 1 else ''} "
                    f"for {b_st['runs']} runs in {ov_full}.{ov_rem} overs for {bowling_team}."
                ),
                "evidence": f"wickets={b_st['wickets']}, runs_conceded={b_st['runs']}",
            }
        )

    # 4. Fallback supported category: highest-scoring over
    if len(candidates) < 3 and over_runs:
        ov_num, ov_r = max(over_runs.items(), key=lambda item: (item[1], -item[0]))
        if ov_r > 0:
            w = over_wickets.get(ov_num, 0)
            candidates.append(
                {
                    "category": "scoring_over",
                    "title": f"Peak over: Over {ov_num + 1} ({ov_r} runs)",
                    "detail": (
                        f"Over {ov_num + 1} produced {ov_r} runs"
                        + (f" with {w} wicket{'s' if w != 1 else ''}." if w > 0 else ".")
                    ),
                    "evidence": f"over={ov_num + 1}, runs={ov_r}, wickets={w}",
                }
            )

    # 5. Fallback supported category: boundaries / extras summary
    if len(candidates) < 3 and (fours > 0 or sixes > 0):
        candidates.append(
            {
                "category": "boundaries",
                "title": f"Boundary tally: {fours} fours, {sixes} sixes",
                "detail": (
                    f"{batting_team} hit {fours} four{'s' if fours != 1 else ''} and "
                    f"{sixes} six{'es' if sixes != 1 else ''} ({fours * 4 + sixes * 6} boundary runs)."
                ),
                "evidence": f"fours={fours}, sixes={sixes}",
            }
        )

    # 6. Fallback supported category: extras summary when non-zero
    if len(candidates) < 3 and sc.extras > 0:
        candidates.append(
            {
                "category": "extras",
                "title": f"Extras conceded: {sc.extras}",
                "detail": f"{bowling_team} conceded {sc.extras} extras in the innings.",
                "evidence": f"extras={sc.extras}",
            }
        )

    facts = {
        "batting_team": batting_team,
        "bowling_team": bowling_team,
        "innings_number": innings.innings_number,
        "final_score": sc.total_runs,
        "final_wickets": sc.wickets,
        "final_overs": sc.overs,
        "run_rate": sc.run_rate,
        "total_balls_recorded": len(balls),
    }
    return facts, candidates[:3]


def _default_overview_text(facts: dict[str, Any]) -> str:
    return (
        f"{facts['batting_team']} finished on {facts['final_score']}/{facts['final_wickets']} "
        f"in {facts['final_overs']} overs (run rate {facts['run_rate']:.2f})."
    )


def get_innings_summary(
    db: Session,
    match_id: str,
    innings_number: int,
) -> InningsSummary | None:
    """Return the latest persisted summary for an innings, or None if not generated yet."""
    match = db.get(Match, match_id)
    if match is None:
        raise MatchNotFoundError(f"Match '{match_id}' was not found.")

    innings = db.scalar(
        select(Innings).where(
            Innings.match_id == match_id,
            Innings.innings_number == innings_number,
        )
    )
    if innings is None:
        raise InningsNotFoundError(f"Innings {innings_number} not found for match '{match_id}'.")

    return db.scalar(
        select(InningsSummary)
        .where(InningsSummary.innings_id == innings.id)
        .order_by(InningsSummary.source_sequence_boundary.desc())
        .limit(1)
    )


async def generate_innings_summary(
    db: Session,
    match_id: str,
    innings_number: int,
    *,
    client: GeminiClient = gemini_client,
    settings: Settings | None = None,
) -> InningsSummary:
    """Idempotently generate and persist an innings summary with exactly 3 grounded highlights."""
    cfg = settings or get_settings()
    match = (
        db.scalars(
            select(Match)
            .options(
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

    innings = next((i for i in match.innings if i.innings_number == innings_number), None)
    if innings is None:
        raise InningsNotFoundError(f"Innings {innings_number} not found for match '{match_id}'.")

    balls = list(
        db.scalars(
            select(Ball)
            .where(Ball.innings_id == innings.id)
            .order_by(Ball.sequence_number.asc())
        ).all()
    )
    boundary_seq = max((b.sequence_number for b in balls), default=0)

    existing = db.scalar(
        select(InningsSummary).where(
            InningsSummary.innings_id == innings.id,
            InningsSummary.source_sequence_boundary == boundary_seq,
        )
    )
    if existing is not None and existing.status in {"completed", "insufficient_data"}:
        return existing

    facts, highlights = extract_supported_highlights(innings, balls)
    if len(highlights) < 3:
        record = existing or InningsSummary(
            match_id=match_id,
            innings_id=innings.id,
            innings_number=innings_number,
            source_sequence_boundary=boundary_seq,
        )
        record.final_score = facts["final_score"]
        record.final_wickets = facts["final_wickets"]
        record.final_overs = facts["final_overs"]
        record.overview_text = (
            "Insufficient stored delivery data to produce three verified innings highlights."
        )
        record.highlights_json = []
        record.status = "insufficient_data"
        record.model_name = None
        record.error_category = None
        if existing is None:
            db.add(record)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing_after = db.scalar(
                select(InningsSummary).where(
                    InningsSummary.innings_id == innings.id,
                    InningsSummary.source_sequence_boundary == boundary_seq,
                )
            )
            if existing_after is not None:
                return existing_after
            raise
        db.refresh(record)
        return record

    overview = _default_overview_text(facts)
    model_used: str | None = "deterministic-facts"
    error_cat: str | None = None

    if cfg.gemini_api_key is not None:
        try:
            raw_overview, resolved_model = await client.generate_text(
                system_instruction=_SUMMARY_SYSTEM_INSTRUCTION,
                user_prompt=(
                    f"INNINGS_FACTS={json.dumps(facts, separators=(',', ':'))}\n"
                    f"HIGHLIGHTS={json.dumps(highlights, separators=(',', ':'))}"
                ),
                max_output_tokens=90,
                temperature=0.1,
                settings=cfg,
            )
            cleaned = " ".join(raw_overview.splitlines()).strip().strip("`\"'")
            if cleaned:
                overview = cleaned[:280]
                model_used = resolved_model
        except GeminiError as exc:
            error_cat = exc.category
            logger.warning(
                "Gemini innings summary enhancement unavailable (%s); using verified deterministic summary.",
                exc.category,
            )

    record = existing or InningsSummary(
        match_id=match_id,
        innings_id=innings.id,
        innings_number=innings_number,
        source_sequence_boundary=boundary_seq,
    )
    record.final_score = facts["final_score"]
    record.final_wickets = facts["final_wickets"]
    record.final_overs = facts["final_overs"]
    record.overview_text = overview
    record.highlights_json = highlights
    record.status = "completed"
    record.model_name = model_used
    record.error_category = error_cat

    if existing is None:
        db.add(record)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_after = db.scalar(
            select(InningsSummary).where(
                InningsSummary.innings_id == innings.id,
                InningsSummary.source_sequence_boundary == boundary_seq,
            )
        )
        if existing_after is not None:
            return existing_after
        raise
    db.refresh(record)
    return record
