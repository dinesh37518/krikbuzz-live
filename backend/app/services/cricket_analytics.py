"""Grounded broadcast-style cricket analytics builder.

Strict data-integrity rules:
- Derives over-by-over Worm, Manhattan, Run Rate (CRR/RRR), Phase Breakdown,
  Wicket Timeline, Partnership Progression, and Boundary Distribution strictly
  from persisted ball records or genuine cached scorecard metadata.
- Never invents over-by-over curves from innings totals alone.
- Never calculates required run rate without a genuine target and remaining balls.
- Never fabricates wagon-wheel / shot-direction coordinates (`shot_zone_available=False`).
"""

from collections import defaultdict
import re
from typing import Any

from app.schemas.cricket_data import (
    BoundaryDistributionSchema,
    InningsAnalyticsSchema,
    MatchAnalyticsResponse,
    OverSummaryPointSchema,
    PartnershipAnalyticsSchema,
    PhaseBreakdownItemSchema,
    WicketTimelineEventSchema,
)
from app.services.cricket_data.base import ExternalMatch, ExternalMatchScorecard


def overs_string_to_balls(overs_str: str | None) -> int:
    """Convert decimal cricket overs (e.g. '47.2' -> 284 balls) safely."""
    if not overs_str:
        return 0
    text = str(overs_str).strip()
    if not text:
        return 0
    parts = text.split(".", 1)
    try:
        ov = max(0, int(parts[0]))
        balls = int(parts[1][0]) if len(parts) > 1 and parts[1] and parts[1][0].isdigit() else 0
        balls = max(0, min(balls, 5))
        return ov * 6 + balls
    except ValueError:
        return 0


def _compute_run_rate(runs: int | None, balls: int) -> float | None:
    if runs is None or balls <= 0:
        return None
    return round((runs / balls) * 6.0, 2)


def _phase_ranges(overs_limit: int | None, max_over: int) -> list[tuple[str, int, int]]:
    limit = overs_limit or max_over
    if limit >= 40:
        return [("Powerplay", 1, 10), ("Middle", 11, 40), ("Death", 41, max(limit, 41))]
    if limit >= 16:
        return [("Powerplay", 1, 6), ("Middle", 7, 15), ("Death", 16, max(limit, 16))]
    if limit >= 6:
        pp_end = max(2, limit // 3)
        mid_end = max(pp_end + 1, (limit * 2) // 3)
        return [("Powerplay", 1, pp_end), ("Middle", pp_end + 1, mid_end), ("Death", mid_end + 1, limit)]
    return [("Innings", 1, max(limit, 1))]


def build_analytics_from_balls(
    *,
    match_id: str,
    innings_meta: list[dict[str, Any]],
    balls: list[Any],
    overs_limit: int | None = None,
    is_demo: bool = False,
) -> MatchAnalyticsResponse:
    """Compute genuine broadcast analytics straight from persisted Ball records."""
    by_innings: dict[int, list[Any]] = defaultdict(list)
    for b in balls:
        inn_num = getattr(b, "innings_number", None) or 1
        by_innings[int(inn_num)].append(b)

    meta_by_num = {int(m["innings_number"]): m for m in innings_meta}
    all_inn_nums = sorted(set(meta_by_num.keys()) | set(by_innings.keys()))

    out_innings: list[InningsAnalyticsSchema] = []
    any_over = False
    any_wickets = False
    any_partnerships = False
    any_boundaries = False

    for inn_num in all_inn_nums:
        meta = meta_by_num.get(inn_num, {})
        inn_balls = sorted(by_innings.get(inn_num, []), key=lambda x: getattr(x, "sequence_number", 0))
        team_name = str(meta.get("batting_team_name") or f"Innings {inn_num}")
        target_runs: int | None = meta.get("target_runs")
        is_completed = bool(meta.get("is_completed", False))
        max_balls = (overs_limit * 6) if overs_limit and overs_limit > 0 else None

        by_over: dict[int, list[Any]] = defaultdict(list)
        cum_runs = 0
        cum_wkts = 0
        legal_balls_total = 0
        dots = 0
        ones_twos_threes = 0
        fours = 0
        sixes = 0
        extra_balls = 0
        wickets_events: list[WicketTimelineEventSchema] = []
        partnerships: list[PartnershipAnalyticsSchema] = []

        p_runs = 0
        p_balls = 0
        p_batters: set[str] = set()
        p_wkt_num = 1

        for b in inn_balls:
            over_idx = int(getattr(b, "over_number", 0)) + 1
            by_over[over_idx].append(b)
            t_runs = int(getattr(b, "total_runs", 0) or 0)
            bat_runs = int(getattr(b, "batsman_runs", 0) or 0)
            is_legal = bool(getattr(b, "is_legal_delivery", True))
            extra_type = getattr(b, "extra_type", None)
            is_wkt = bool(getattr(b, "is_wicket", False))

            cum_runs += t_runs
            p_runs += t_runs
            if is_legal:
                legal_balls_total += 1
            if extra_type != "wide":
                p_balls += 1

            striker = getattr(b, "striker_name", None) or getattr(b, "striker", None)
            non_striker = getattr(b, "non_striker_name", None) or getattr(b, "non_striker", None)
            if striker:
                p_batters.add(str(striker))
            if non_striker:
                p_batters.add(str(non_striker))

            if extra_type in {"wide", "no_ball", "bye", "leg_bye", "penalty"} and getattr(b, "extras", 0):
                extra_balls += 1
            elif bat_runs == 0 and t_runs == 0:
                dots += 1
            elif bat_runs == 4:
                fours += 1
            elif bat_runs == 6:
                sixes += 1
            elif bat_runs in {1, 2, 3}:
                ones_twos_threes += 1

            if is_wkt:
                cum_wkts += 1
                over_num = int(getattr(b, "over_number", 0))
                ball_in_over = int(getattr(b, "ball_in_over", 0))
                wickets_events.append(
                    WicketTimelineEventSchema(
                        wicket_number=cum_wkts,
                        over_ball=f"{over_num}.{ball_in_over}",
                        batter=str(striker) if striker else None,
                        bowler=str(getattr(b, "bowler_name", None) or getattr(b, "bowler", None) or "") or None,
                        team_score=f"{cum_runs}/{cum_wkts}",
                        dismissal=str(getattr(b, "wicket_type", None) or "out"),
                    )
                )
                bat_list = sorted(p_batters)[:2]
                partnerships.append(
                    PartnershipAnalyticsSchema(
                        wicket_number=p_wkt_num,
                        label=f"Wicket {p_wkt_num}: {p_runs} ({p_balls})",
                        batter_one=bat_list[0] if len(bat_list) >= 1 else None,
                        batter_two=bat_list[1] if len(bat_list) >= 2 else None,
                        runs=p_runs,
                        balls=p_balls,
                    )
                )
                p_wkt_num += 1
                p_runs = 0
                p_balls = 0
                p_batters = set()

        # Include ongoing unbeaten partnership if balls were faced after the last wicket.
        if p_balls > 0 or p_runs > 0:
            bat_list = sorted(p_batters)[:2]
            partnerships.append(
                PartnershipAnalyticsSchema(
                    wicket_number=p_wkt_num,
                    label=f"Wicket {p_wkt_num} (unbroken): {p_runs} ({p_balls})",
                    batter_one=bat_list[0] if len(bat_list) >= 1 else None,
                    batter_two=bat_list[1] if len(bat_list) >= 2 else None,
                    runs=p_runs,
                    balls=p_balls,
                )
            )

        overs_summary: list[OverSummaryPointSchema] = []
        running_runs = 0
        running_wkts = 0
        running_legal = 0
        phase_agg: dict[str, dict[str, int]] = defaultdict(lambda: {"runs": 0, "wickets": 0, "fours": 0, "sixes": 0, "balls": 0})
        max_ov = max(by_over.keys(), default=0)
        ranges = _phase_ranges(overs_limit, max_ov) if max_ov > 0 else []

        for ov in sorted(by_over.keys()):
            ov_balls = by_over[ov]
            ov_runs = sum(int(getattr(x, "total_runs", 0) or 0) for x in ov_balls)
            ov_wkts = sum(1 for x in ov_balls if getattr(x, "is_wicket", False))
            ov_fours = sum(1 for x in ov_balls if int(getattr(x, "batsman_runs", 0) or 0) == 4)
            ov_sixes = sum(1 for x in ov_balls if int(getattr(x, "batsman_runs", 0) or 0) == 6)
            ov_extras = sum(int(getattr(x, "extras", 0) or 0) for x in ov_balls)
            ov_legal = sum(1 for x in ov_balls if bool(getattr(x, "is_legal_delivery", True)))
            running_runs += ov_runs
            running_wkts += ov_wkts
            running_legal += ov_legal
            crr = _compute_run_rate(running_runs, running_legal) or 0.0
            rrr: float | None = None
            if target_runs is not None and max_balls is not None and not is_completed:
                rem_balls = max_balls - running_legal
                rem_runs = target_runs - running_runs
                if rem_balls > 0 and rem_runs > 0:
                    rrr = _compute_run_rate(rem_runs, rem_balls)
            overs_summary.append(
                OverSummaryPointSchema(
                    over=ov,
                    runs=ov_runs,
                    cumulative_runs=running_runs,
                    wickets=ov_wkts,
                    cumulative_wickets=running_wkts,
                    boundaries_fours=ov_fours,
                    boundaries_sixes=ov_sixes,
                    extras=ov_extras,
                    run_rate=crr,
                    required_run_rate=rrr,
                )
            )
            for pname, p_start, p_end in ranges:
                if p_start <= ov <= p_end:
                    phase_agg[pname]["runs"] += ov_runs
                    phase_agg[pname]["wickets"] += ov_wkts
                    phase_agg[pname]["fours"] += ov_fours
                    phase_agg[pname]["sixes"] += ov_sixes
                    phase_agg[pname]["balls"] += ov_legal
                    break

        phase_breakdown = [
            PhaseBreakdownItemSchema(
                phase=pname,
                overs_range=f"{p_start}-{p_end}",
                runs=phase_agg[pname]["runs"],
                wickets=phase_agg[pname]["wickets"],
                fours=phase_agg[pname]["fours"],
                sixes=phase_agg[pname]["sixes"],
                run_rate=_compute_run_rate(phase_agg[pname]["runs"], phase_agg[pname]["balls"]) or 0.0,
            )
            for pname, p_start, p_end in ranges
            if phase_agg[pname]["balls"] > 0 or phase_agg[pname]["runs"] > 0
        ]

        runs_rem: int | None = None
        curr_rrr: float | None = None
        if target_runs is not None and not is_completed and max_balls is not None:
            runs_rem = max(0, target_runs - cum_runs)
            rem_balls = max_balls - legal_balls_total
            if rem_balls > 0 and runs_rem > 0:
                curr_rrr = _compute_run_rate(runs_rem, rem_balls)

        if overs_summary:
            any_over = True
        if wickets_events:
            any_wickets = True
        if partnerships:
            any_partnerships = True
        if inn_balls:
            any_boundaries = True

        ov_display = f"{legal_balls_total // 6}.{legal_balls_total % 6}" if legal_balls_total else "0.0"
        out_innings.append(
            InningsAnalyticsSchema(
                innings_number=inn_num,
                label=f"{team_name} Inning {inn_num}",
                batting_team=team_name,
                total_runs=cum_runs,
                wickets=cum_wkts,
                overs=ov_display,
                run_rate=_compute_run_rate(cum_runs, legal_balls_total),
                target_runs=target_runs,
                runs_remaining=runs_rem,
                required_run_rate=curr_rrr,
                is_super_over=(inn_num > 2 and (overs_limit or 20) <= 50),
                overs_summary=overs_summary,
                phase_breakdown=phase_breakdown,
                wicket_timeline=wickets_events,
                partnerships=partnerships,
                boundary_distribution=(
                    BoundaryDistributionSchema(
                        dot_balls=dots,
                        singles_twos_threes=ones_twos_threes,
                        fours=fours,
                        sixes=sixes,
                        extras_balls=extra_balls,
                        fours_runs=fours * 4,
                        sixes_runs=sixes * 6,
                    )
                    if inn_balls
                    else None
                ),
            )
        )

    return MatchAnalyticsResponse(
        match_id=match_id,
        source="simulator",
        is_demo=is_demo,
        has_over_by_over=any_over,
        has_wickets_timeline=any_wickets,
        has_partnerships=any_partnerships,
        has_boundaries=any_boundaries,
        shot_zone_available=False,
        attribution="Simulated demo data — not official cricket statistics." if is_demo else None,
        innings=out_innings,
        unavailable_reason=None if any_over else "Over-by-over data is not available for this match.",
    )


_FOW_RE = re.compile(r"^(?:(\d+)-)?(\d+)(?:\s+(.+?))?(?:\s+(\d+(?:\.\d+)?)\s*ov)?$")


def build_analytics_from_provider(
    match: ExternalMatch,
    scorecard: ExternalMatchScorecard | None,
    *,
    attribution: str = "Data powered by CricketData.org",
) -> MatchAnalyticsResponse:
    """Build strictly grounded analytics from cached provider match + scorecard (never fabricates)."""
    out_innings: list[InningsAnalyticsSchema] = []
    any_wickets = False
    any_partnerships = False
    any_boundaries = False

    sc_innings = list(scorecard.innings) if scorecard is not None else []
    scores = list(match.scores)
    count = max(len(sc_innings), len(scores))

    for idx in range(count):
        sc_inn = sc_innings[idx] if idx < len(sc_innings) else None
        score_row = scores[idx] if idx < len(scores) else None
        label = (sc_inn.inning if sc_inn else None) or (score_row.inning if score_row else f"Innings {idx + 1}")
        team_name = re.sub(r"\s+inning(?:s)?\s*\d*.*$", "", label, flags=re.IGNORECASE).strip() or label
        is_super = "super over" in label.lower() or (
            match.match_format in {"T20", "T10", "ODI", "LIST_A"} and idx >= 2
        )

        runs = score_row.runs if score_row else None
        wkts = score_row.wickets if score_row else None
        overs = score_row.overs if score_row else None
        balls_cnt = overs_string_to_balls(overs)
        rr = _compute_run_rate(runs, balls_cnt)

        # Boundary distribution only when batting rows report fours/sixes.
        boundary: BoundaryDistributionSchema | None = None
        if sc_inn and sc_inn.batting:
            has_b_data = any(b.fours is not None or b.sixes is not None for b in sc_inn.batting)
            if has_b_data:
                f_total = sum(b.fours or 0 for b in sc_inn.batting)
                s_total = sum(b.sixes or 0 for b in sc_inn.batting)
                boundary = BoundaryDistributionSchema(
                    fours=f_total,
                    sixes=s_total,
                    fours_runs=f_total * 4,
                    sixes_runs=s_total * 6,
                )
                any_boundaries = True

        # Wicket timeline only from real fall_of_wickets strings.
        fow_events: list[WicketTimelineEventSchema] = []
        if sc_inn and sc_inn.fall_of_wickets:
            for w_idx, item in enumerate(sc_inn.fall_of_wickets, start=1):
                m_fow = _FOW_RE.match(item.label.strip())
                if m_fow:
                    w_no = int(m_fow.group(1)) if m_fow.group(1) else w_idx
                    fow_events.append(
                        WicketTimelineEventSchema(
                            wicket_number=w_no,
                            over_ball=m_fow.group(4),
                            batter=m_fow.group(3),
                            team_score=m_fow.group(2),
                            dismissal=item.label,
                        )
                    )
                else:
                    fow_events.append(
                        WicketTimelineEventSchema(wicket_number=w_idx, dismissal=item.label)
                    )
            if fow_events:
                any_wickets = True

        out_innings.append(
            InningsAnalyticsSchema(
                innings_number=idx + 1,
                label=label,
                batting_team=team_name,
                total_runs=runs,
                wickets=wkts,
                overs=overs,
                run_rate=rr,
                target_runs=match.target_runs if idx == 1 else None,
                is_super_over=is_super,
                overs_summary=[],
                phase_breakdown=[],
                wicket_timeline=fow_events,
                partnerships=[],
                boundary_distribution=boundary,
            )
        )

    # Attach top-level partnerships honestly to the first innings only when supplied by provider.
    if scorecard and scorecard.partnerships and out_innings:
        any_partnerships = True
        first = out_innings[0]
        p_entries = [
            PartnershipAnalyticsSchema(wicket_number=idx + 1, label=txt)
            for idx, txt in enumerate(scorecard.partnerships)
        ]
        out_innings[0] = first.model_copy(update={"partnerships": p_entries})

    return MatchAnalyticsResponse(
        match_id=match.id,
        source="provider",
        match_format=match.match_format,
        is_demo=False,
        has_over_by_over=False,
        has_wickets_timeline=any_wickets,
        has_partnerships=any_partnerships,
        has_boundaries=any_boundaries,
        shot_zone_available=False,
        attribution=attribution,
        innings=out_innings,
        unavailable_reason="Over-by-over data is not available for this match.",
    )
