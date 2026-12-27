import { parseOversToBalls } from "./liveMatchMerge";
import type { ExternalMatch, UnifiedScorecardResponse } from "../types/api";

const NON_DISMISSAL_RE = /\b(?:not\s*out|did\s*not\s*bat|retired\s*hurt|absent\s*hurt|yet\s*to\s*bat)\b/i;

export function getPopulatedInnings(
  scorecard: UnifiedScorecardResponse | null | undefined,
): UnifiedScorecardResponse["innings"] {
  if (!scorecard || !Array.isArray(scorecard.innings)) return [];
  return scorecard.innings.filter((inn) => inn.batting.length > 0 || inn.bowling.length > 0);
}

export function isScorecardPopulated(
  scorecard: UnifiedScorecardResponse | null | undefined,
): boolean {
  return getPopulatedInnings(scorecard).length > 0;
}

export function getInningsBowlingBalls(
  inn: UnifiedScorecardResponse["innings"][number],
): number {
  let total = 0;
  for (const bw of inn.bowling) {
    const balls = parseOversToBalls(bw.overs);
    if (balls !== null && balls > 0) total += balls;
  }
  return total;
}

export function getScorecardBowlingBalls(
  scorecard: UnifiedScorecardResponse,
): number {
  let total = 0;
  for (const inn of getPopulatedInnings(scorecard)) {
    total += getInningsBowlingBalls(inn);
  }
  return total;
}

export function getScorecardDismissedBatters(
  scorecard: UnifiedScorecardResponse,
): number | null {
  let hasBatting = false;
  let total = 0;
  for (const inn of getPopulatedInnings(scorecard)) {
    for (const bat of inn.batting) {
      hasBatting = true;
      if (!bat.dismissal || !bat.dismissal.trim()) {
        return null;
      }
      if (!NON_DISMISSAL_RE.test(bat.dismissal)) {
        total += 1;
      }
    }
  }
  return hasBatting ? total : null;
}

function parseIsoMs(raw: string | null | undefined): number | null {
  if (!raw) return null;
  const parsed = Date.parse(raw);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * Return true when accepting `next` over `prev` would regress innings count,
 * player-level legal bowling overs, wickets, timestamps, or completeness.
 * Never merges rows from different innings across snapshots.
 */
export function isScorecardRegression(
  prev: UnifiedScorecardResponse | null | undefined,
  next: UnifiedScorecardResponse,
): boolean {
  if (!prev || prev.match_id !== next.match_id) return false;

  const prevInns = getPopulatedInnings(prev);
  const nextInns = getPopulatedInnings(next);
  const prevMs = parseIsoMs(prev.fetched_at);
  const nextMs = parseIsoMs(next.fetched_at);

  if (prevMs !== null && nextMs !== null && nextMs < prevMs) {
    return true;
  }
  if (prevInns.length > 0 && nextInns.length === 0) {
    return true;
  }
  if (prevInns.length > 0 && nextInns.length < prevInns.length) {
    return true;
  }
  if (prevInns.length > 0 && nextInns.length === prevInns.length) {
    const prevBalls = getScorecardBowlingBalls(prev);
    const nextBalls = getScorecardBowlingBalls(next);
    if (prevBalls > 0 && nextBalls < prevBalls) {
      return true;
    }
    if (nextBalls === prevBalls) {
      const prevWkts = getScorecardDismissedBatters(prev);
      const nextWkts = getScorecardDismissedBatters(next);
      if (
        prevWkts !== null &&
        nextWkts !== null &&
        nextWkts < prevWkts &&
        !(nextMs !== null && prevMs !== null && nextMs > prevMs)
      ) {
        return true;
      }
    }
  }
  return false;
}

/**
 * Return true when a live scorecard's innings progress exceeds the latest accepted live match summary.
 * Uses innings count, legal bowling overs (never batter balls faced, which can include no-balls),
 * and bowler wickets (mathematically <= team wickets).
 * Returns false for completed/abandoned matches or when the match summary omits overs.
 */
export function isScorecardAheadOfMatch(
  scorecard: UnifiedScorecardResponse | null | undefined,
  match: ExternalMatch | null | undefined,
): boolean {
  if (!scorecard || !match || match.match_status !== "live" || match.scores.length === 0) {
    return false;
  }
  const popInns = getPopulatedInnings(scorecard);
  if (popInns.length === 0) return false;
  if (popInns.length > match.scores.length) return true;

  const scoresByLabel = new Map<string, ExternalMatch["scores"][number]>();
  for (const s of match.scores) {
    if (s.inning) scoresByLabel.set(s.inning.trim().toLowerCase(), s);
  }

  for (const inn of popInns) {
    let matched = scoresByLabel.get(inn.inning.trim().toLowerCase());
    if (!matched && popInns.length === 1 && match.scores.length === 1) {
      matched = match.scores[0];
    }
    if (!matched) continue;

    if (matched.overs && matched.overs.trim()) {
      const matchBalls = parseOversToBalls(matched.overs);
      const innBowlBalls = getInningsBowlingBalls(inn);
      if (matchBalls !== null && innBowlBalls > 0 && innBowlBalls > matchBalls) {
        return true;
      }
    }
    if (matched.wickets !== null && inn.bowling.length > 0) {
      const innBowlWkts = inn.bowling.reduce((acc, bw) => acc + (bw.wickets ?? 0), 0);
      if (innBowlWkts > matched.wickets) {
        return true;
      }
    }
  }
  return false;
}

function getInningsDismissedBatters(
  inn: UnifiedScorecardResponse["innings"][number],
): number | null {
  if (inn.batting.length === 0) return null;
  let dismissed = 0;
  for (const bat of inn.batting) {
    if (!bat.dismissal || !bat.dismissal.trim()) {
      return null;
    }
    if (!NON_DISMISSAL_RE.test(bat.dismissal)) {
      dismissed += 1;
    }
  }
  return dismissed;
}

/**
 * Return true only when a live scorecard is a minor upstream skew (1..maxBallsAhead
 * legal bowling balls ahead) on the exact same innings and verified same team wicket count.
 * Never approves innings mismatches, wicket mismatches, missing dismissal/overs metadata,
 * or gaps larger than `maxBallsAhead` (default 2).
 */
export function isMinorFreshLoadSkewAllowed(
  scorecard: UnifiedScorecardResponse | null | undefined,
  match: ExternalMatch | null | undefined,
  maxBallsAhead = 2,
): boolean {
  if (!scorecard || !match || match.match_status !== "live" || match.scores.length === 0) {
    return false;
  }
  const popInns = getPopulatedInnings(scorecard);
  if (popInns.length === 0 || popInns.length !== match.scores.length) {
    return false;
  }

  const scoresByLabel = new Map<string, ExternalMatch["scores"][number]>();
  for (const s of match.scores) {
    if (s.inning) scoresByLabel.set(s.inning.trim().toLowerCase(), s);
  }

  let anyAhead = false;
  for (const inn of popInns) {
    let matched = scoresByLabel.get(inn.inning.trim().toLowerCase());
    if (!matched && popInns.length === 1 && match.scores.length === 1) {
      matched = match.scores[0];
    }
    if (!matched || matched.wickets === null || !matched.overs || !matched.overs.trim()) {
      return false;
    }

    const innDismissed = getInningsDismissedBatters(inn);
    if (innDismissed === null || innDismissed !== matched.wickets) {
      return false;
    }
    if (inn.bowling.length > 0) {
      const innBowlWkts = inn.bowling.reduce((acc, bw) => acc + (bw.wickets ?? 0), 0);
      if (innBowlWkts > matched.wickets) {
        return false;
      }
    }

    const matchBalls = parseOversToBalls(matched.overs);
    const innBowlBalls = getInningsBowlingBalls(inn);
    if (matchBalls === null || innBowlBalls <= 0) {
      return false;
    }
    const ballDiff = innBowlBalls - matchBalls;
    if (ballDiff > maxBallsAhead) {
      return false;
    }
    if (ballDiff > 0) {
      anyAhead = true;
    }
  }
  return anyAhead;
}
