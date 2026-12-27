import type { ExternalMatch } from "../types/api";

const STRICT_TERMINAL_STATUSES = new Set<ExternalMatch["match_status"]>([
  "completed",
  "abandoned",
]);

const FULL_OVERS_BY_FORMAT: Partial<Record<ExternalMatch["match_format"], number>> = {
  T20: 120,
  T10: 60,
  ODI: 300,
  LIST_A: 300,
};

// Accepts whole overs ("0", "20") or single ball digit 0..6 ("1.2", "19.5", "49.6").
// Rejects malformed values such as "10.20", "12.3.4", "-1", "19.7", and non-numeric strings.
const VALID_OVERS_RE = /^(\d+)(?:\.([0-6]))?$/;

/**
 * Strictly parse cricket overs notation into total balls.
 * Returns null for missing, negative, or malformed inputs (never fabricates 0).
 */
export function parseOversToBalls(overs: string | null | undefined): number | null {
  if (!overs) return null;
  const cleaned = overs.trim();
  if (!cleaned) return null;
  const match = VALID_OVERS_RE.exec(cleaned);
  if (!match) return null;
  const completedOvers = Number(match[1]);
  const remBalls = match[2] !== undefined ? Number(match[2]) : 0;
  if (!Number.isSafeInteger(completedOvers) || !Number.isSafeInteger(remBalls)) {
    return null;
  }
  const extraOvers = Math.floor(remBalls / 6);
  return (completedOvers + extraOvers) * 6 + (remBalls % 6);
}

/**
 * Compute honest current run rate strictly from valid numeric runs and valid positive balls.
 * Returns null whenever data is missing, malformed, or zero balls have been bowled.
 */
export function computeCurrentRunRate(
  runs: number | null | undefined,
  overs: string | null | undefined,
): number | null {
  if (typeof runs !== "number" || !Number.isFinite(runs) || runs < 0) return null;
  const balls = parseOversToBalls(overs);
  if (balls === null || balls <= 0) return null;
  return Math.round((runs / balls) * 600) / 100;
}

/**
 * Return true when an innings entry appears completed in limited-overs cricket
 * (all out or scheduled overs reached) so UI never mislabels it as active CRR.
 */
export function isInningsCompleted(
  entry: ExternalMatch["scores"][number],
  matchFormat: ExternalMatch["match_format"],
): boolean {
  if (entry.wickets !== null && entry.wickets >= 10) return true;
  const fullBalls = FULL_OVERS_BY_FORMAT[matchFormat];
  if (fullBalls === undefined) return false;
  const balls = parseOversToBalls(entry.overs);
  return balls !== null && balls >= fullBalls;
}

function parseIsoMs(value: string | null | undefined): number | null {
  if (!value) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * Format elapsed age strictly from `provider_updated_at` (never from `last_provider_fetch_at`).
 * Returns null when absent or skewed more than 60s into the future.
 */
export function formatProviderAgeLabel(
  providerUpdatedAt: string | null | undefined,
  nowMs: number = Date.now(),
): string | null {
  const ts = parseIsoMs(providerUpdatedAt);
  if (ts === null || ts > nowMs + 60_000) return null;
  const ageSeconds = Math.max(0, Math.floor((nowMs - ts) / 1000));
  if (ageSeconds < 60) return `${ageSeconds}s ago`;
  const mins = Math.floor(ageSeconds / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  return `${hrs}h ${mins % 60}m ago`;
}

function matchProgressKey(match: ExternalMatch): [number, number, number, number, boolean] {
  const inningsCount = match.scores.length;
  let totalBalls = 0;
  let totalRuns = 0;
  let totalWickets = 0;
  let hasMalformedOvers = false;
  for (const s of match.scores) {
    if (s.overs && s.overs.trim()) {
      const parsed = parseOversToBalls(s.overs);
      if (parsed === null) {
        hasMalformedOvers = true;
      } else {
        totalBalls += parsed;
      }
    }
    if (typeof s.runs === "number" && Number.isFinite(s.runs)) {
      totalRuns += s.runs;
    }
    if (typeof s.wickets === "number" && Number.isFinite(s.wickets) && s.wickets >= 0) {
      totalWickets += s.wickets;
    }
  }
  return [inningsCount, totalBalls, totalRuns, totalWickets, hasMalformedOvers];
}

function pickNewerTimestamp(
  existing: string | null | undefined,
  incoming: string | null | undefined,
): string | null | undefined {
  const exMs = parseIsoMs(existing);
  const inMs = parseIsoMs(incoming);
  if (inMs !== null && (exMs === null || inMs >= exMs)) {
    return incoming;
  }
  if (exMs !== null) {
    return existing;
  }
  return incoming ?? existing;
}

function hasScoreProgressRegression(existing: ExternalMatch, incoming: ExternalMatch): boolean {
  const [exInn, exBalls, exRuns, exWickets] = matchProgressKey(existing);
  const [inInn, inBalls, inRuns, inWickets] = matchProgressKey(incoming);
  if (inInn < exInn) return true;
  if (inBalls < exBalls) return true;
  if (inRuns < exRuns) return true;
  if (inWickets < exWickets) return true;
  return false;
}

export function hasRealScorePlay(match: ExternalMatch): boolean {
  return match.scores.some((s) => {
    const balls = parseOversToBalls(s.overs) ?? 0;
    return (s.runs ?? 0) > 0 || (s.wickets ?? 0) > 0 || balls > 0;
  });
}

/**
 * Return true only when the match carries genuine provider score/innings data.
 * Empty arrays, all-null entries, and legacy unstarted 0/0 (0) placeholders flagged
 * `raw_status.has_scores === false` return false so UI never renders fake 0/0 scores.
 */
export function hasValidScoreData(match: ExternalMatch): boolean {
  if (!Array.isArray(match.scores) || match.scores.length === 0) return false;
  const hasAnyScoreField = match.scores.some(
    (s) =>
      (typeof s.runs === "number" && Number.isFinite(s.runs)) ||
      (typeof s.wickets === "number" && Number.isFinite(s.wickets)) ||
      (typeof s.overs === "string" && s.overs.trim().length > 0),
  );
  if (!hasAnyScoreField) return false;
  const rawHasScores =
    match.raw_status && typeof match.raw_status === "object"
      ? (match.raw_status as Record<string, unknown>).has_scores
      : undefined;
  if (rawHasScores === false && !hasRealScorePlay(match)) {
    return false;
  }
  return true;
}

export type ScoreAvailabilityState =
  | "live_with_score"
  | "live_no_score"
  | "upcoming"
  | "stale"
  | "completed"
  | "unknown";

export function getScoreAvailabilityState(match: ExternalMatch): ScoreAvailabilityState {
  if (match.match_status === "completed" || match.match_status === "abandoned") {
    return "completed";
  }
  if (match.match_status === "upcoming" || match.match_status === "postponed") {
    return "upcoming";
  }
  if (match.match_status === "live") {
    if (
      match.is_stale ||
      match.freshness_status === "STALE" ||
      match.freshness_status === "DELAYED"
    ) {
      return "stale";
    }
    if (match.status_confidence === "unverified" || match.freshness_status === "UNKNOWN") {
      return "unknown";
    }
    return hasValidScoreData(match) ? "live_with_score" : "live_no_score";
  }
  return "unknown";
}

/**
 * Return true when applying `incoming`'s score/status fields over `existing` would
 * regress newer match state.
 * - Completed/abandoned matches are protected unconditionally.
 * - Populated scores cannot be wiped by an empty non-terminal incoming score array.
 * - Strictly newer `provider_updated_at` authorizes legitimate corrections (including
 *   downward score/overs revisions); strictly older `provider_updated_at` is rejected.
 * - A newer `last_provider_fetch_at` alone never proves newer upstream data and never
 *   authorizes downward innings, balls, runs, or wickets regressions or non-authoritative
 *   `live` -> `upcoming`/`unknown` downgrades when `provider_updated_at` is missing or unchanged.
 */
export function isIncomingMatchStale(
  existing: ExternalMatch,
  incoming: ExternalMatch,
): boolean {
  if (existing.id !== incoming.id) return false;

  // Protect completed/abandoned matches unconditionally before timestamp checks.
  const exStrictTerminal = STRICT_TERMINAL_STATUSES.has(existing.match_status);
  const inStrictTerminal = STRICT_TERMINAL_STATUSES.has(incoming.match_status);
  if (exStrictTerminal && !inStrictTerminal) {
    return true;
  }

  // Never let an empty non-terminal score array erase real populated play (e.g. live/postponed/unknown).
  // Allow empty fresh payloads to replace unstarted 0/0 (0) placeholders so timestamps stay accurate.
  if (!inStrictTerminal && hasRealScorePlay(existing) && incoming.scores.length === 0) {
    return true;
  }

  const exProv = parseIsoMs(existing.provider_updated_at);
  const inProv = parseIsoMs(incoming.provider_updated_at);
  const hasBothProv = exProv !== null && inProv !== null;
  if (hasBothProv && inProv < exProv) {
    return true;
  }

  const [, , , , exMalformed] = matchProgressKey(existing);
  const [, , , , inMalformed] = matchProgressKey(incoming);
  if (
    !inStrictTerminal &&
    inMalformed &&
    ((existing.scores.length > 0 && !exMalformed) ||
      (existing.match_status === "live" && incoming.match_status === "live"))
  ) {
    return true;
  }

  // Strictly newer upstream provider_updated_at authorizes legitimate corrections,
  // including downward score/overs revisions (subject to the guards above).
  if (hasBothProv && inProv > exProv) {
    return false;
  }

  const exFetch = parseIsoMs(existing.last_provider_fetch_at);
  const inFetch = parseIsoMs(incoming.last_provider_fetch_at);
  if (exFetch !== null && inFetch !== null && inFetch < exFetch) {
    return true;
  }

  if (existing.match_status === "postponed" && incoming.match_status === "live") {
    const fetchNewer = exFetch !== null && inFetch !== null && inFetch > exFetch;
    if (!fetchNewer) {
      return true;
    }
  }

  // Without strictly newer provider_updated_at, do not regress a live match to upcoming/unknown.
  if (
    existing.match_status === "live" &&
    (incoming.match_status === "upcoming" || incoming.match_status === "unknown")
  ) {
    return true;
  }

  // Protect populated scores against regressions across all non-terminal transitions
  // when provider_updated_at is missing or unchanged.
  if (
    !exStrictTerminal &&
    !inStrictTerminal &&
    existing.scores.length > 0 &&
    incoming.scores.length > 0 &&
    hasScoreProgressRegression(existing, incoming)
  ) {
    return true;
  }

  return false;
}

/**
 * Merge an incoming backend match snapshot with the existing one conservatively:
 * - Rejected snapshots (terminal downgrades, strictly older `provider_updated_at`,
 *   non-authoritative score/status regressions, malformed overs, empty non-terminal
 *   scores, or older `last_provider_fetch_at`) return `existing` untouched so retained
 *   scores are never marked freshly updated or validated.
 * - Accepted updates keep `last_provider_fetch_at` distinct from `provider_updated_at`
 *   and never regress timestamps or backend freshness metadata.
 * - Populated existing scores are preserved if an accepted terminal transition carries
 *   empty/malformed scores or a non-authoritative score regression.
 */
export function mergeMatchSnapshot(
  existing: ExternalMatch,
  incoming: ExternalMatch,
): ExternalMatch {
  if (existing.id !== incoming.id) return incoming;

  if (isIncomingMatchStale(existing, incoming)) {
    return existing;
  }

  const exProv = parseIsoMs(existing.provider_updated_at);
  const inProv = parseIsoMs(incoming.provider_updated_at);
  const hasAuthoritativeProviderUpdate = exProv !== null && inProv !== null && inProv > exProv;
  const inStrictTerminal = STRICT_TERMINAL_STATUSES.has(incoming.match_status);

  const exFetch = parseIsoMs(existing.last_provider_fetch_at);
  const inFetch = parseIsoMs(incoming.last_provider_fetch_at);
  const incomingNotOlderFetch =
    inFetch !== null ? exFetch === null || inFetch >= exFetch : exFetch === null;

  const [, , , , inMalformed] = matchProgressKey(incoming);
  const terminalScoreRegression =
    inStrictTerminal &&
    !hasAuthoritativeProviderUpdate &&
    existing.scores.length > 0 &&
    incoming.scores.length > 0 &&
    hasScoreProgressRegression(existing, incoming);
  const preserveScores =
    existing.scores.length > 0 &&
    (incoming.scores.length === 0 || inMalformed || terminalScoreRegression);

  const freshnessMeta = {
    last_provider_fetch_at: pickNewerTimestamp(
      existing.last_provider_fetch_at,
      incoming.last_provider_fetch_at,
    ),
    last_successful_sync_at: pickNewerTimestamp(
      existing.last_successful_sync_at,
      incoming.last_successful_sync_at,
    ),
    provider_updated_at: pickNewerTimestamp(
      existing.provider_updated_at,
      incoming.provider_updated_at,
    ),
    data_age_seconds: incomingNotOlderFetch
      ? (incoming.data_age_seconds ?? existing.data_age_seconds)
      : existing.data_age_seconds,
    freshness_status: incomingNotOlderFetch
      ? (incoming.freshness_status ?? existing.freshness_status)
      : existing.freshness_status,
    is_stale: incomingNotOlderFetch
      ? (incoming.is_stale ?? existing.is_stale)
      : existing.is_stale,
  };

  if (terminalScoreRegression) {
    return {
      ...incoming,
      scores: existing.scores,
      last_provider_fetch_at: existing.last_provider_fetch_at,
      last_successful_sync_at: existing.last_successful_sync_at,
      provider_updated_at: existing.provider_updated_at,
      data_age_seconds: existing.data_age_seconds,
      freshness_status: existing.freshness_status,
      is_stale: existing.is_stale,
    };
  }

  return {
    ...incoming,
    ...freshnessMeta,
    ...(preserveScores ? { scores: existing.scores } : {}),
  };
}

/**
 * Merge a refreshed match list into the previous list without letting older
 * per-match payloads overwrite newer displayed scores or freeze freshness metadata.
 */
export function mergeMatchListPreservingNewer(
  prevMatches: ExternalMatch[],
  incomingMatches: ExternalMatch[],
): ExternalMatch[] {
  if (prevMatches.length === 0) return incomingMatches;
  const prevById = new Map<string, ExternalMatch>();
  for (const m of prevMatches) {
    prevById.set(m.id, m);
  }
  return incomingMatches.map((incoming) => {
    const existing = prevById.get(incoming.id);
    return existing ? mergeMatchSnapshot(existing, incoming) : incoming;
  });
}
