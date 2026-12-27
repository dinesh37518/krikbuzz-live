import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, Calendar, Clock, MapPin, Radio, RefreshCw, Sparkles } from "lucide-react";
import { CricketAnalytics } from "../components/CricketAnalytics";
import { TeamIdentityBadge, PlayerAvatar } from "../components/CricketEntityMedia";
import { ProviderAttribution } from "../components/ProviderAttribution";
import { useAuth } from "../context/AuthContext";
import { ExternalMatchChatPanel } from "../components/ExternalMatchChatPanel";
import {
  displayFormatLabel,
  formatAgeLabel,
  getTrustBadge,
  isVerifiedLive,
  resolveTeamScores,
} from "../components/GlobalMatchCard";
import { useAutoRefresh } from "../hooks/useAutoRefresh";
import { useRecoveryPoll } from "../hooks/useRecoveryPoll";
import {
  ApiError,
  fetchAdminProviderScorecard,
  fetchExternalMatchUpdates,
  fetchGlobalMatchDetail,
  fetchMatchAnalytics,
  fetchPlayerPhotos,
  fetchUnifiedScorecard,
  getRetryAfterDelayMs,
  isAbortError,
  isRecoverablePollingError,
} from "../services/api";
import {
  formatLocalTimestamp,
  formatMatchDateIst,
  formatMatchDateTimeIst,
  formatMatchTimeIst,
  formatTossText,
  getSeriesMatchLabel,
  isMatchTodayIst,
} from "../utils/dateTimeIst";
import {
  computeCurrentRunRate,
  formatProviderAgeLabel,
  hasValidScoreData,
  isInningsCompleted,
  mergeMatchSnapshot,
} from "../utils/liveMatchMerge";
import {
  getPopulatedInnings,
  isMinorFreshLoadSkewAllowed,
  isScorecardAheadOfMatch,
  isScorecardPopulated,
  isScorecardRegression,
} from "../utils/scorecardSync";
import type {
  ExternalMatch,
  ExternalMatchUpdateItem,
  ExternalMatchUpdatesResponse,
  MatchAnalyticsResponse,
  PlayerPhotoMeta,
  UnifiedScorecardResponse,
} from "../types/api";

type MatchTab =
  | "Info"
  | "Live Score"
  | "Scorecard"
  | "Batting"
  | "Bowling"
  | "Commentary"
  | "Updates"
  | "Match Statistics"
  | "Graphs";

const MATCH_TAB_LABELS: Record<MatchTab, string> = {
  Info: "Match Overview",
  "Live Score": "Live Score",
  Scorecard: "Full Scorecard",
  Batting: "Batting",
  Bowling: "Bowling",
  Commentary: "Commentary",
  Updates: "Match Updates",
  "Match Statistics": "Match Statistics",
  Graphs: "Graphs",
};

const AHEAD_SYNC_STUCK_AFTER_MS = 60_000;

type ScorecardState = "loading" | "ready" | "empty" | "not_cached" | "syncing" | "sync_stalled" | "error";
type ScorecardSyncStatus = "idle" | "updating" | "error" | "ahead_minor" | "syncing_ahead" | "sync_stalled";

function formatScoreValue(runs: number | null, wickets: number | null, overs: string | null): string {
  const runsPart = runs !== null ? String(runs) : "–";
  const wktPart = wickets !== null ? `/${wickets}` : "";
  const ovPart = overs ? ` (${overs} ov)` : "";
  return `${runsPart}${wktPart}${ovPart}`;
}

export function RealMatchCentrePage() {
  const { matchId = "" } = useParams<{ matchId: string }>();
  const { token, user } = useAuth();
  const isAdmin = user?.role === "admin";
  const [match, setMatch] = useState<ExternalMatch | null>(null);
  const [scorecard, setScorecard] = useState<UnifiedScorecardResponse | null>(null);
  const [scorecardState, setScorecardState] = useState<ScorecardState>("loading");
  const [scorecardSyncStatus, setScorecardSyncStatus] = useState<ScorecardSyncStatus>("idle");
  const [scorecardRetryMinDelayMs, setScorecardRetryMinDelayMs] = useState(0);
  const [fetchingScorecard, setFetchingScorecard] = useState(false);
  const [scorecardFetchFeedback, setScorecardFetchFeedback] = useState<string | null>(null);
  const [updatesData, setUpdatesData] = useState<ExternalMatchUpdatesResponse | null>(null);
  const [updatesLoading, setUpdatesLoading] = useState(false);
  const [analytics, setAnalytics] = useState<MatchAnalyticsResponse | null>(null);
  const [analyticsLoading, setAnalyticsLoading] = useState(false);
  const [playerPhotos, setPlayerPhotos] = useState<Record<string, PlayerPhotoMeta>>({});
  const [activeTab, setActiveTab] = useState<MatchTab>("Info");
  const [userPickedTab, setUserPickedTab] = useState(false);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorRecoverable, setErrorRecoverable] = useState(false);
  const [refreshWarning, setRefreshWarning] = useState<string | null>(null);
  const [refreshWarningRecoverable, setRefreshWarningRecoverable] = useState(false);
  const [retryMinDelayMs, setRetryMinDelayMs] = useState(0);

  const activeMatchIdRef = useRef(matchId);
  activeMatchIdRef.current = matchId;
  const loadEpochRef = useRef(0);
  const latestMatchRef = useRef<ExternalMatch | null>(null);
  const lastMatchSignatureRef = useRef<string | null>(null);
  const scorecardRef = useRef<UnifiedScorecardResponse | null>(null);
  const scorecardStateRef = useRef<ScorecardState>("loading");
  const scorecardSyncStatusRef = useRef<ScorecardSyncStatus>("idle");
  const scorecardInFlightRef = useRef(false);
  const scorecardAdminSeqRef = useRef(0);
  const aheadMismatchSinceRef = useRef<number | null>(null);
  const lastScorecardRefreshAtRef = useRef<number>(0);
  const lastReconnectRefreshAtRef = useRef<number>(0);

  const buildMatchSignature = (m: ExternalMatch): string =>
    `${m.match_status}|${m.status_text ?? ""}|${m.scores.map((s) => `${s.inning}:${s.runs ?? ""}/${s.wickets ?? ""}(${s.overs ?? ""})`).join(",")}`;

  const loadScorecardSafe = useCallback(
    async (targetMatchId: string, myEpoch: number, signal?: AbortSignal) => {
      if (scorecardInFlightRef.current) {
        return;
      }
      scorecardInFlightRef.current = true;
      const myAdminSeq = scorecardAdminSeqRef.current;
      const prevAtStart = scorecardRef.current;
      const hadValidAtStart = Boolean(
        prevAtStart && prevAtStart.match_id === targetMatchId && isScorecardPopulated(prevAtStart),
      );
      if (hadValidAtStart) {
        setScorecardSyncStatus((prev) => {
          const next =
            prev === "error" ||
            prev === "ahead_minor" ||
            prev === "syncing_ahead" ||
            prev === "sync_stalled"
              ? prev
              : "updating";
          scorecardSyncStatusRef.current = next;
          return next;
        });
      }
      try {
        const sc = await fetchUnifiedScorecard(targetMatchId, signal);
        if (
          signal?.aborted ||
          loadEpochRef.current !== myEpoch ||
          activeMatchIdRef.current !== targetMatchId ||
          scorecardAdminSeqRef.current !== myAdminSeq
        ) {
          return;
        }
        const populated = isScorecardPopulated(sc);
        let activeMatch = latestMatchRef.current;
        const globalFetchMs = sc.global_score_fetched_at
          ? Date.parse(sc.global_score_fetched_at)
          : Number.NaN;
        const localMatchFetchMs = activeMatch?.last_provider_fetch_at
          ? Date.parse(activeMatch.last_provider_fetch_at)
          : Number.NaN;
        const matchSummaryNewerOnServer =
          Number.isFinite(globalFetchMs) &&
          (!Number.isFinite(localMatchFetchMs) || globalFetchMs > localMatchFetchMs);
        const aheadWithPotentiallyNewerServer =
          (sc.scorecard_ahead_of_live === true || isScorecardAheadOfMatch(sc, activeMatch)) &&
          (!Number.isFinite(globalFetchMs) ||
            !Number.isFinite(localMatchFetchMs) ||
            globalFetchMs !== localMatchFetchMs);
        const needsMatchResync =
          activeMatch?.match_status === "live" &&
          (matchSummaryNewerOnServer || aheadWithPotentiallyNewerServer);

        if (needsMatchResync) {
          try {
            const refreshedMatch = await fetchGlobalMatchDetail(targetMatchId, signal);
            if (
              !signal?.aborted &&
              loadEpochRef.current === myEpoch &&
              activeMatchIdRef.current === targetMatchId &&
              refreshedMatch.id === targetMatchId
            ) {
              const mergedMatch =
                latestMatchRef.current && latestMatchRef.current.id === refreshedMatch.id
                  ? mergeMatchSnapshot(latestMatchRef.current, refreshedMatch)
                  : refreshedMatch;
              latestMatchRef.current = mergedMatch;
              lastMatchSignatureRef.current = buildMatchSignature(mergedMatch);
              activeMatch = mergedMatch;
              setMatch(mergedMatch);
            }
          } catch {
            // Keep existing accepted match summary if coalesced re-sync fails transiently.
          }
        }

        if (
          signal?.aborted ||
          loadEpochRef.current !== myEpoch ||
          activeMatchIdRef.current !== targetMatchId ||
          scorecardAdminSeqRef.current !== myAdminSeq
        ) {
          return;
        }

        if (populated && isScorecardAheadOfMatch(sc, activeMatch)) {
          const prevSc = scorecardRef.current;
          const regressiveVsPrev = Boolean(
            prevSc && prevSc.match_id === sc.match_id && isScorecardRegression(prevSc, sc),
          );
          const minorAllowedOnFresh =
            !hadValidAtStart &&
            !regressiveVsPrev &&
            isMinorFreshLoadSkewAllowed(sc, activeMatch, 2);
          const stayingOnSameMinorSkew =
            hadValidAtStart &&
            scorecardSyncStatusRef.current === "ahead_minor" &&
            !regressiveVsPrev &&
            isMinorFreshLoadSkewAllowed(sc, activeMatch, 2);
          if (minorAllowedOnFresh || stayingOnSameMinorSkew) {
            aheadMismatchSinceRef.current = null;
            scorecardRef.current = sc;
            setScorecard(sc);
            scorecardStateRef.current = "ready";
            setScorecardState("ready");
            scorecardSyncStatusRef.current = "ahead_minor";
            setScorecardSyncStatus("ahead_minor");
            setScorecardRetryMinDelayMs(0);
            lastScorecardRefreshAtRef.current = Date.now();
            return;
          }
          const nowMs = Date.now();
          if (aheadMismatchSinceRef.current === null) {
            aheadMismatchSinceRef.current = nowMs;
          }
          const stalled = nowMs - aheadMismatchSinceRef.current >= AHEAD_SYNC_STUCK_AFTER_MS;
          const nextSync: ScorecardSyncStatus = stalled ? "sync_stalled" : "syncing_ahead";
          scorecardSyncStatusRef.current = nextSync;
          setScorecardSyncStatus(nextSync);
          if (!hadValidAtStart) {
            const nextSt: ScorecardState = stalled ? "sync_stalled" : "syncing";
            scorecardStateRef.current = nextSt;
            setScorecardState(nextSt);
          }
          lastScorecardRefreshAtRef.current = nowMs;
          return;
        }

        aheadMismatchSinceRef.current = null;
        const prevSc = scorecardRef.current;
        if (prevSc && prevSc.match_id === sc.match_id && isScorecardRegression(prevSc, sc)) {
          scorecardSyncStatusRef.current = "idle";
          setScorecardSyncStatus("idle");
          setScorecardRetryMinDelayMs(0);
          return;
        }

        scorecardRef.current = sc;
        setScorecard(sc);
        const nextState: ScorecardState = populated ? "ready" : "empty";
        scorecardStateRef.current = nextState;
        setScorecardState(nextState);
        scorecardSyncStatusRef.current = "idle";
        setScorecardSyncStatus("idle");
        setScorecardRetryMinDelayMs(0);
        lastScorecardRefreshAtRef.current = Date.now();
      } catch (err: unknown) {
        if (
          isAbortError(err) ||
          loadEpochRef.current !== myEpoch ||
          activeMatchIdRef.current !== targetMatchId ||
          scorecardAdminSeqRef.current !== myAdminSeq
        ) {
          return;
        }
        const prevSc = scorecardRef.current;
        const hasValidPrev = Boolean(
          prevSc && prevSc.match_id === targetMatchId && isScorecardPopulated(prevSc),
        );
        const recoverable = isRecoverablePollingError(err);
        if (hasValidPrev) {
          // Retain last valid scorecard while surfacing honest retry status for recoverable blips.
          const nextSync: ScorecardSyncStatus = recoverable ? "error" : "idle";
          scorecardSyncStatusRef.current = nextSync;
          setScorecardSyncStatus(nextSync);
          setScorecardRetryMinDelayMs(recoverable ? (getRetryAfterDelayMs(err) ?? 0) : 0);
          return;
        }
        if (err instanceof ApiError && err.status === 404) {
          scorecardRef.current = null;
          scorecardStateRef.current = "not_cached";
          setScorecard(null);
          setScorecardState("not_cached");
          scorecardSyncStatusRef.current = "idle";
          setScorecardSyncStatus("idle");
          setScorecardRetryMinDelayMs(0);
        } else {
          scorecardStateRef.current = "error";
          setScorecardState("error");
          const nextSync: ScorecardSyncStatus = recoverable ? "error" : "idle";
          scorecardSyncStatusRef.current = nextSync;
          setScorecardSyncStatus(nextSync);
          setScorecardRetryMinDelayMs(recoverable ? (getRetryAfterDelayMs(err) ?? 0) : 0);
        }
      } finally {
        if (loadEpochRef.current === myEpoch && activeMatchIdRef.current === targetMatchId) {
          scorecardInFlightRef.current = false;
        }
      }
    },
    [],
  );

  const loadUpdatesSafe = useCallback(
    async (targetMatchId: string, myEpoch: number, signal?: AbortSignal, silent = false) => {
      if (!silent) setUpdatesLoading(true);
      try {
        const res = await fetchExternalMatchUpdates(targetMatchId, 50, signal);
        if (signal?.aborted || loadEpochRef.current !== myEpoch || activeMatchIdRef.current !== targetMatchId) {
          return;
        }
        setUpdatesData(res);
      } catch (err: unknown) {
        if (isAbortError(err) || loadEpochRef.current !== myEpoch || activeMatchIdRef.current !== targetMatchId) {
          return;
        }
        if (!silent) setUpdatesData(null);
      } finally {
        if (loadEpochRef.current === myEpoch && activeMatchIdRef.current === targetMatchId) {
          setUpdatesLoading(false);
        }
      }
    },
    [],
  );

  const loadMatch = useCallback(
    async (signal?: AbortSignal, silent = false, forceScorecard = false) => {
      const targetMatchId = matchId;
      const myEpoch = loadEpochRef.current;
      if (silent) setRefreshing(true);
      else {
        scorecardStateRef.current = "loading";
        setLoading(true);
        setScorecardState("loading");
        setError(null);
        setErrorRecoverable(false);
      }
      try {
        const m = await fetchGlobalMatchDetail(targetMatchId, signal);
        if (signal?.aborted || loadEpochRef.current !== myEpoch || activeMatchIdRef.current !== targetMatchId) {
          return;
        }
        const prevMatch = latestMatchRef.current;
        const nextMatch =
          prevMatch && prevMatch.id === m.id ? mergeMatchSnapshot(prevMatch, m) : m;
        const nextSig = buildMatchSignature(nextMatch);
        const stateAdvanced =
          lastMatchSignatureRef.current !== null && lastMatchSignatureRef.current !== nextSig;
        latestMatchRef.current = nextMatch;
        lastMatchSignatureRef.current = nextSig;
        setMatch(nextMatch);
        setError(null);
        setErrorRecoverable(false);
        setRefreshWarning(null);
        setRefreshWarningRecoverable(false);
        setRetryMinDelayMs(0);

        const scorecardBehind = Boolean(scorecardRef.current?.scorecard_behind_live);
        const shouldRefreshScorecard =
          !silent ||
          forceScorecard ||
          stateAdvanced ||
          nextMatch.match_status === "live";
        const shouldRefreshUpdates =
          !silent ||
          forceScorecard ||
          stateAdvanced ||
          (nextMatch.match_status === "live" && scorecardBehind);
        const shouldRefreshAnalytics = !silent || forceScorecard || stateAdvanced;

        const followUpTasks: Promise<unknown>[] = [];
        if (shouldRefreshScorecard) {
          followUpTasks.push(loadScorecardSafe(targetMatchId, myEpoch, signal));
        }
        if (shouldRefreshUpdates) {
          followUpTasks.push(loadUpdatesSafe(targetMatchId, myEpoch, signal, silent));
        }
        if (shouldRefreshAnalytics) {
          if (!silent) setAnalyticsLoading(true);
          followUpTasks.push(
            fetchMatchAnalytics(targetMatchId, signal)
              .then((an) => {
                if (loadEpochRef.current === myEpoch && activeMatchIdRef.current === targetMatchId) {
                  setAnalytics(an);
                }
              })
              .catch(() => {
                if (!silent && loadEpochRef.current === myEpoch && activeMatchIdRef.current === targetMatchId) {
                  setAnalytics(null);
                }
              })
              .finally(() => {
                if (loadEpochRef.current === myEpoch && activeMatchIdRef.current === targetMatchId) {
                  setAnalyticsLoading(false);
                }
              }),
          );
        }
        if (!silent) {
          followUpTasks.push(
            fetchPlayerPhotos(signal)
              .then((res) => {
                if (loadEpochRef.current === myEpoch && activeMatchIdRef.current === targetMatchId) {
                  setPlayerPhotos(res.photos ?? {});
                }
              })
              .catch(() => undefined),
          );
        }
        if (followUpTasks.length > 0) {
          await Promise.allSettled(followUpTasks);
        }
      } catch (err: unknown) {
        if (isAbortError(err) || loadEpochRef.current !== myEpoch) return;
        const recoverable = isRecoverablePollingError(err);
        setRetryMinDelayMs(getRetryAfterDelayMs(err) ?? 0);
        if (silent) {
          setRefreshWarningRecoverable(recoverable);
          setRefreshWarning(
            err instanceof ApiError && err.status === 429
              ? "Rate limited — retrying shortly while showing the latest available score."
              : recoverable
                ? "Connection interrupted — showing latest available score while reconnecting."
                : "Unable to refresh right now — showing the latest available score.",
          );
        } else {
          setErrorRecoverable(recoverable);
          setError(
            err instanceof ApiError && err.status === 404
              ? "Match not found."
              : err instanceof ApiError && err.status === 429
                ? "Rate limited — retrying shortly..."
                : recoverable
                  ? "Reconnecting to server — loading match details..."
                  : "Unable to load match details right now.",
          );
        }
      } finally {
        if (loadEpochRef.current === myEpoch) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    [matchId, loadScorecardSafe, loadUpdatesSafe],
  );

  useEffect(() => {
    loadEpochRef.current += 1;
    latestMatchRef.current = null;
    lastMatchSignatureRef.current = null;
    scorecardRef.current = null;
    scorecardStateRef.current = "loading";
    scorecardSyncStatusRef.current = "idle";
    scorecardInFlightRef.current = false;
    scorecardAdminSeqRef.current += 1;
    aheadMismatchSinceRef.current = null;
    lastScorecardRefreshAtRef.current = 0;
    lastReconnectRefreshAtRef.current = 0;
    setMatch(null);
    setScorecard(null);
    setScorecardState("loading");
    setScorecardSyncStatus("idle");
    setScorecardRetryMinDelayMs(0);
    setFetchingScorecard(false);
    setScorecardFetchFeedback(null);
    setUpdatesData(null);
    setAnalytics(null);
    setError(null);
    setErrorRecoverable(false);
    setRefreshWarning(null);
    setRefreshWarningRecoverable(false);
    setRetryMinDelayMs(0);
    setUserPickedTab(false);
    const controller = new AbortController();
    void loadMatch(controller.signal, false, false);
    return () => controller.abort();
  }, [loadMatch]);

  // Poll backend cache only (never triggers provider fetches): 15s live, 60s upcoming/postponed, off once finished.
  const shouldPollMatch =
    match?.match_status === "live" ||
    match?.match_status === "upcoming" ||
    match?.match_status === "postponed";
  useAutoRefresh({
    enabled: Boolean(shouldPollMatch && !refreshWarning && scorecardSyncStatus !== "error"),
    intervalMs: match?.match_status === "live" ? 15_000 : 60_000,
    onRefresh: () => loadMatch(undefined, true),
  });

  const recovery = useRecoveryPoll({
    active: Boolean(
      (error && errorRecoverable && !match) ||
        (refreshWarning && refreshWarningRecoverable) ||
        scorecardSyncStatus === "error",
    ),
    minDelayMs: Math.max(retryMinDelayMs, scorecardRetryMinDelayMs),
    onRetry: () => loadMatch(undefined, Boolean(match), Boolean(match)),
  });

  const handleSocketMatchUpdate = useCallback(
    (incoming: ExternalMatchUpdateItem) => {
      if (incoming.match_id !== activeMatchIdRef.current) return;
      setUpdatesData((prev) => {
        if (!prev || prev.match_id !== incoming.match_id) {
          return {
            match_id: incoming.match_id,
            source: "persisted_snapshots",
            persistence_ready: true,
            is_ball_by_ball: false,
            updates: [incoming],
            note: "Score and status updates from provider snapshots (not ball-by-ball commentary).",
          };
        }
        const exists = prev.updates.some(
          (u) => u.id === incoming.id || u.fingerprint === incoming.fingerprint,
        );
        if (exists) return prev;
        return {
          ...prev,
          source: "persisted_snapshots",
          persistence_ready: true,
          updates: [incoming, ...prev.updates].slice(0, 50),
        };
      });
      void loadMatch(undefined, true, false);
    },
    [loadMatch],
  );

  const handleSocketReconnect = useCallback(() => {
    const currentStatus = latestMatchRef.current?.match_status;
    if (currentStatus === "completed" || currentStatus === "abandoned") {
      return;
    }
    const nowMs = Date.now();
    if (nowMs - lastReconnectRefreshAtRef.current < 2_000) {
      return;
    }
    lastReconnectRefreshAtRef.current = nowMs;
    void loadMatch(undefined, true, true);
  }, [loadMatch]);

  const handleAdminFetchScorecard = useCallback(async () => {
    if (!token || !isAdmin || !matchId || fetchingScorecard) return;
    const myEpoch = loadEpochRef.current;
    const targetMatchId = matchId;
    scorecardAdminSeqRef.current += 1;
    setFetchingScorecard(true);
    setScorecardFetchFeedback(null);
    try {
      const sc = await fetchAdminProviderScorecard(token, targetMatchId);
      if (loadEpochRef.current !== myEpoch || activeMatchIdRef.current !== targetMatchId) {
        return;
      }
      scorecardRef.current = sc;
      setScorecard(sc);
      aheadMismatchSinceRef.current = null;
      const populated = isScorecardPopulated(sc);
      const nextState: ScorecardState = populated ? "ready" : "empty";
      scorecardStateRef.current = nextState;
      setScorecardState(nextState);
      scorecardSyncStatusRef.current = "idle";
      setScorecardSyncStatus("idle");
      setScorecardRetryMinDelayMs(0);
      // Best-effort header sync in case the admin fetch also promoted match summary on the backend.
      if (isScorecardAheadOfMatch(sc, latestMatchRef.current)) {
        try {
          const refreshed = await fetchGlobalMatchDetail(targetMatchId);
          if (
            loadEpochRef.current === myEpoch &&
            activeMatchIdRef.current === targetMatchId &&
            refreshed.id === targetMatchId
          ) {
            const merged =
              latestMatchRef.current && latestMatchRef.current.id === refreshed.id
                ? mergeMatchSnapshot(latestMatchRef.current, refreshed)
                : refreshed;
            latestMatchRef.current = merged;
            lastMatchSignatureRef.current = buildMatchSignature(merged);
            setMatch(merged);
          }
        } catch {
          // Keep existing header if follow-up read fails transiently.
        }
      }
      if (!populated) {
        setScorecardFetchFeedback(
          "Provider responded without individual batting or bowling rows yet.",
        );
      }
    } catch (err: unknown) {
      if (loadEpochRef.current !== myEpoch || activeMatchIdRef.current !== targetMatchId) {
        return;
      }
      setScorecardFetchFeedback(
        err instanceof ApiError
          ? err.message
          : "Unable to fetch scorecard from provider right now.",
      );
    } finally {
      if (loadEpochRef.current === myEpoch && activeMatchIdRef.current === targetMatchId) {
        setFetchingScorecard(false);
      }
    }
  }, [token, isAdmin, matchId, fetchingScorecard]);

  const populatedInnings = useMemo(
    () => getPopulatedInnings(scorecard),
    [scorecard],
  );
  const hasScorecardData = populatedInnings.length > 0;
  const scorecardUpdatedLocal = formatLocalTimestamp(scorecard?.fetched_at);
  const hasCommentaryData = Boolean(
    scorecard?.ball_by_ball_available && scorecard.ball_by_ball.length > 0,
  );
  const hasGraphsData = Boolean(
    (match && match.scores.length >= 1) || hasScorecardData || analytics?.has_over_by_over,
  );

  // Scorecard, Updates, and Commentary stay accessible with honest status states
  // even before /match_scorecard player rows or genuine ball-by-ball feeds arrive.
  const availableTabs = useMemo<MatchTab[]>(() => {
    if (!match) return ["Info"];
    const tabs: MatchTab[] = ["Info"];
    if (match.scores.length > 0) tabs.push("Live Score");
    tabs.push("Scorecard");
    if (hasScorecardData) {
      tabs.push("Batting");
      tabs.push("Bowling");
    }
    tabs.push("Commentary");
    tabs.push("Updates");
    if (hasScorecardData) tabs.push("Match Statistics");
    if (hasGraphsData) tabs.push("Graphs");
    return tabs;
  }, [match, hasScorecardData, hasGraphsData]);

  useEffect(() => {
    if (!userPickedTab && hasScorecardData && activeTab !== "Scorecard") {
      setActiveTab("Scorecard");
      return;
    }
    if (!availableTabs.includes(activeTab)) {
      if (availableTabs.includes("Scorecard")) setActiveTab("Scorecard");
      else if (availableTabs.includes("Live Score")) setActiveTab("Live Score");
      else setActiveTab("Info");
    }
  }, [availableTabs, activeTab, hasScorecardData, userPickedTab]);

  if (loading) {
    return (
      <main className="mx-auto max-w-6xl px-4 py-12 sm:px-6">
        <div className="glass-panel rounded-3xl p-8 text-sm text-kb-blue-soft">
          Loading match details...
        </div>
      </main>
    );
  }

  if (error || !match) {
    const isRecovering = errorRecoverable && !recovery.exhausted;
    return (
      <main className="mx-auto max-w-3xl space-y-4 px-4 py-12 sm:px-6">
        <div
          className={`glass-panel flex flex-wrap items-center justify-between gap-3 rounded-3xl border p-8 text-sm ${
            isRecovering
              ? "border-amber-400/35 bg-amber-500/10 text-amber-100"
              : "border-kb-blue-soft/20 text-slate-200"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            {isRecovering && <RefreshCw className="h-4 w-4 animate-spin" aria-hidden="true" />}
            {isRecovering
              ? `Reconnecting to server${recovery.attempt > 0 ? ` (attempt ${recovery.attempt}/${recovery.maxAttempts})` : "..."}`
              : error ?? "Match not found."}
          </span>
          {errorRecoverable && (
            <button
              type="button"
              onClick={recovery.retryNow}
              className="inline-flex items-center gap-1.5 rounded-xl border border-current/35 px-3 py-1.5 text-xs font-semibold hover:bg-white/10 cursor-pointer"
            >
              <RefreshCw className="h-3 w-3" aria-hidden="true" /> Retry now
            </button>
          )}
        </div>
        <Link to="/explore" className="inline-flex items-center gap-1.5 text-xs text-kb-blue-soft hover:text-white">
          <ArrowLeft className="h-3.5 w-3.5" /> Back to Explore
        </Link>
      </main>
    );
  }

  const seriesSlug = (match.tournament_name ?? match.name)
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
  const isLiveNow = isVerifiedLive(match);
  const hasScoreData = hasValidScoreData(match);
  const isFreshLive = isLiveNow && match.freshness_status === "FRESH" && !match.is_stale;
  const updatedLabel = formatAgeLabel(match.data_age_seconds);
  const backendFetchedTime = formatMatchTimeIst(match.last_provider_fetch_at);
  const providerAgeLabel = formatProviderAgeLabel(match.provider_updated_at);
  const seriesMatchLabel = getSeriesMatchLabel(match);
  const scheduledDisplay = formatMatchDateTimeIst(match.scheduled_at, {
    hasTime: match.scheduled_has_time !== false,
  });
  const { homeScores, awayScores } = resolveTeamScores(
    match.home_team,
    match.away_team,
    match.scores,
  );

  // Preserve distinct Test/multi-innings labels so 1st/2nd/3rd/4th innings never collide.
  const resolveInningDisplay = (rawInning: string) => {
    const key = rawInning.trim().toLowerCase();
    const homeScore = homeScores.find((s) => s.inning.trim().toLowerCase() === key);
    const awayScore = awayScores.find((s) => s.inning.trim().toLowerCase() === key);
    const team = homeScore ? match.home_team : awayScore ? match.away_team : null;
    const score = homeScore ?? awayScore ?? null;
    const teamScores = homeScore ? homeScores : awayScore ? awayScores : [];
    const innNumMatch = rawInning.match(/(?:(\d+)(?:st|nd|rd|th)\s+inning(?:s)?|inning(?:s)?\s*(\d+))/i);
    const innNum = innNumMatch ? innNumMatch[1] ?? innNumMatch[2] : null;
    let label = rawInning;
    if (team && !team.is_placeholder) {
      if (innNum && (match.match_format === "TEST" || teamScores.length > 1)) {
        label = `${team.name} Innings ${innNum}`;
      } else if (teamScores.length > 1) {
        label = rawInning;
      } else {
        label = team.name;
      }
    }
    const summary =
      score && score.runs !== null
        ? formatScoreValue(score.runs, score.wickets, score.overs)
        : null;
    return { team, label, summary };
  };

  const renderBattingTable = (inn: UnifiedScorecardResponse["innings"][number]) =>
    inn.batting.length > 0 ? (
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs tabular-nums">
          <thead className="border-b border-kb-blue-soft/15 text-slate-400">
            <tr>
              <th className="py-2 pr-3">Batter</th>
              <th className="py-2 pr-3">Dismissal</th>
              <th className="py-2 pr-2 text-right">R</th>
              <th className="py-2 pr-2 text-right">B</th>
              <th className="py-2 pr-2 text-right">4s</th>
              <th className="py-2 pr-2 text-right">6s</th>
              <th className="py-2 text-right">SR</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-kb-blue-soft/10">
            {inn.batting.map((b, bIdx) => {
              const pSlug = b.player_name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
              const isNotOut = Boolean(b.dismissal && /not\s*out/i.test(b.dismissal));
              return (
                <tr key={`${b.provider_player_id ?? b.player_name}-${bIdx}`}>
                  <td className="py-2 pr-3 font-medium text-white">
                    <Link
                      to={`/players/${encodeURIComponent(pSlug)}`}
                      className="inline-flex items-center gap-2 hover:text-kb-blue-soft"
                    >
                      <PlayerAvatar name={b.player_name} photo={playerPhotos[pSlug]} size="sm" />
                      <span>{b.player_name}{isNotOut ? "*" : ""}</span>
                    </Link>
                  </td>
                  <td className={`py-2 pr-3 ${isNotOut ? "text-emerald-300" : "text-slate-400"}`}>
                    {b.dismissal ?? "–"}
                  </td>
                  <td className="py-2 pr-2 text-right font-bold text-white">{b.runs ?? "–"}</td>
                  <td className="py-2 pr-2 text-right text-slate-300">{b.balls ?? "–"}</td>
                  <td className="py-2 pr-2 text-right text-slate-300">{b.fours ?? "–"}</td>
                  <td className="py-2 pr-2 text-right text-slate-300">{b.sixes ?? "–"}</td>
                  <td className="py-2 text-right text-slate-300">
                    {b.strike_rate !== null ? b.strike_rate.toFixed(1) : "–"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    ) : (
      <p className="rounded-xl border border-kb-blue-soft/15 bg-kb-bg/40 px-3 py-2 text-xs text-slate-400">
        Batting figures not yet supplied by provider for this innings.
      </p>
    );

  const renderBowlingTable = (inn: UnifiedScorecardResponse["innings"][number]) => {
    const hasBowlExtras = inn.bowling.some(
      (bw) =>
        (bw.wides !== null && bw.wides !== undefined) ||
        (bw.no_balls !== null && bw.no_balls !== undefined),
    );
    return inn.bowling.length > 0 ? (
      <div className="overflow-x-auto pt-2">
        <table className="w-full text-left text-xs tabular-nums">
          <thead className="border-b border-kb-blue-soft/15 text-slate-400">
            <tr>
              <th className="py-2 pr-3">Bowler</th>
              <th className="py-2 pr-2 text-right">O</th>
              <th className="py-2 pr-2 text-right">M</th>
              <th className="py-2 pr-2 text-right">R</th>
              <th className="py-2 pr-2 text-right">W</th>
              <th className="py-2 pr-2 text-right">Econ</th>
              {hasBowlExtras && (
                <>
                  <th className="py-2 pr-2 text-right">WD</th>
                  <th className="py-2 text-right">NB</th>
                </>
              )}
            </tr>
          </thead>
          <tbody className="divide-y divide-kb-blue-soft/10">
            {inn.bowling.map((bw, bwIdx) => {
              const bwSlug = bw.player_name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
              return (
                <tr key={`${bw.provider_player_id ?? bw.player_name}-${bwIdx}`}>
                  <td className="py-2 pr-3 font-medium text-white">
                    <Link
                      to={`/players/${encodeURIComponent(bwSlug)}`}
                      className="inline-flex items-center gap-2 hover:text-kb-blue-soft"
                    >
                      <PlayerAvatar name={bw.player_name} photo={playerPhotos[bwSlug]} size="sm" />
                      <span>{bw.player_name}</span>
                    </Link>
                  </td>
                  <td className="py-2 pr-2 text-right text-slate-300">{bw.overs ?? "–"}</td>
                  <td className="py-2 pr-2 text-right text-slate-300">{bw.maidens ?? "–"}</td>
                  <td className="py-2 pr-2 text-right text-slate-300">{bw.runs ?? "–"}</td>
                  <td className="py-2 pr-2 text-right font-bold text-white">{bw.wickets ?? "–"}</td>
                  <td className="py-2 pr-2 text-right text-slate-300">
                    {bw.economy !== null ? bw.economy.toFixed(2) : "–"}
                  </td>
                  {hasBowlExtras && (
                    <>
                      <td className="py-2 pr-2 text-right text-slate-300">{bw.wides ?? "–"}</td>
                      <td className="py-2 text-right text-slate-300">{bw.no_balls ?? "–"}</td>
                    </>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    ) : (
      <p className="rounded-xl border border-kb-blue-soft/15 bg-kb-bg/40 px-3 py-2 text-xs text-slate-400">
        Bowling figures not yet supplied by provider for this innings.
      </p>
    );
  };

  return (
    <main className="mx-auto w-full max-w-7xl space-y-6 overflow-x-hidden px-4 py-8 sm:px-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Link
          to="/explore"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft hover:text-white"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to Explore
        </Link>
        <div className="flex flex-wrap items-center gap-2">
          {isFreshLive && (
            <span
              className={`inline-flex shrink-0 items-center gap-1.5 rounded-full px-3 py-1 text-[11px] font-semibold uppercase ${
                hasScoreData
                  ? "border border-emerald-400/35 bg-emerald-500/15 text-emerald-300"
                  : "border border-dashed border-kb-blue-soft/40 bg-kb-surface/80 text-kb-blue-soft"
              }`}
            >
              {hasScoreData && (
                <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-emerald-400" aria-hidden="true" />
              )}
              {hasScoreData ? "LIVE" : "LIVE · NO SCORE"}
            </span>
          )}
          {(updatedLabel || backendFetchedTime || providerAgeLabel || match.match_status === "live") && (
            <span
              title={
                updatedLabel || backendFetchedTime
                  ? `${hasScoreData ? "Backend fetch" : "Feed checked"} ${backendFetchedTime ?? updatedLabel}${
                      updatedLabel && backendFetchedTime ? ` (fetch age ${updatedLabel})` : ""
                    }${hasScoreData ? " — does not prove a new score" : " — provider did not supply score data"}${
                      providerAgeLabel
                        ? `; provider reported update ${providerAgeLabel}`
                        : "; provider update timestamp unavailable"
                    }`
                  : providerAgeLabel
                    ? `Backend fetch time unavailable; provider reported update ${providerAgeLabel}`
                    : "Backend fetch time and provider update timestamp unavailable"
              }
              className="inline-flex max-w-full flex-wrap items-center gap-1.5 rounded-2xl border border-kb-blue-soft/20 bg-kb-surface/80 px-3 py-1 text-[11px] leading-snug text-slate-300 sm:rounded-full"
            >
              <Clock className="h-3 w-3 shrink-0 text-kb-blue-soft" aria-hidden="true" />
              <span className="min-w-0 break-words">
                {updatedLabel
                  ? `${hasScoreData ? "Fetched" : "Feed checked"} ${updatedLabel}`
                  : backendFetchedTime
                    ? `${hasScoreData ? "Fetched" : "Feed checked"} ${backendFetchedTime}`
                    : "Fetch time unavailable"}
                {match.match_status === "live" && !hasScoreData ? " · Score data pending" : null}
                {providerAgeLabel ? ` · Provider ${providerAgeLabel}` : null}
              </span>
            </span>
          )}
          <button
            type="button"
            onClick={() => void loadMatch(undefined, true, true)}
            className="inline-flex shrink-0 items-center gap-1 rounded-full border border-kb-blue-soft/25 bg-kb-surface/80 px-2.5 py-1 text-[11px] text-kb-blue-soft hover:text-white cursor-pointer"
          >
            <RefreshCw className={`h-3 w-3 ${refreshing ? "animate-spin" : ""}`} aria-hidden="true" /> Refresh
          </button>
        </div>
      </div>

      <section className="glass-panel space-y-5 rounded-3xl p-6 sm:p-8">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 space-y-3">
            <div className="flex flex-wrap gap-2">
              <span className="rounded-full border border-kb-blue-soft/25 bg-kb-surface px-2.5 py-0.5 text-[11px] font-semibold text-kb-blue-soft">
                {displayFormatLabel(match.match_format)}
              </span>
              {match.category !== "other" && (
                <span className="rounded-full border border-kb-blue-soft/20 bg-kb-bg/60 px-2.5 py-0.5 text-[11px] capitalize text-slate-300">
                  {match.category}
                </span>
              )}
              <span className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold uppercase ${getTrustBadge(match).classes}`}>
                {getTrustBadge(match).label}
              </span>
              {(match.match_status === "live" || match.match_status === "upcoming") &&
                isMatchTodayIst(match.scheduled_at) && (
                  <span className="rounded-full border border-kb-blue-soft/45 bg-kb-blue/20 px-2.5 py-0.5 text-[11px] font-bold uppercase text-kb-blue-soft">
                    TODAY
                  </span>
                )}
              {match.is_womens && (
                <span className="rounded-full border border-pink-400/30 bg-pink-500/10 px-2.5 py-0.5 text-[11px] text-pink-200">
                  Women
                </span>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <TeamIdentityBadge
                team={match.home_team}
                category={match.category}
                sourceAttribution={match.provider === "sportscore" ? "SportScore" : "CricketData.org"}
                size="lg"
              />
              <span className="text-xs font-semibold uppercase text-slate-400">vs</span>
              <TeamIdentityBadge
                team={match.away_team}
                category={match.category}
                sourceAttribution={match.provider === "sportscore" ? "SportScore" : "CricketData.org"}
                size="lg"
              />
            </div>

            <h1 className="text-2xl font-bold text-white sm:text-3xl">{match.name}</h1>

            <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-300">
              {match.tournament_name && (
                <Link to={`/series/${encodeURIComponent(seriesSlug)}`} className="text-kb-blue-soft hover:underline">
                  {match.tournament_name}
                </Link>
              )}
              {seriesMatchLabel && (
                <span className="rounded-md border border-kb-purple/40 bg-kb-purple/15 px-2 py-0.5 text-[11px] font-semibold text-kb-blue-soft">
                  {seriesMatchLabel}
                </span>
              )}
              <span className="inline-flex items-center gap-1 text-slate-300">
                <Calendar className="h-3.5 w-3.5 text-kb-blue-soft" aria-hidden="true" />
                {scheduledDisplay ?? "Time unavailable"}
              </span>
              {match.venue && (
                <span className="inline-flex items-center gap-1">
                  <MapPin className="h-3.5 w-3.5 text-kb-purple" aria-hidden="true" />
                  {match.venue}
                </span>
              )}
            </p>
            {(match.toss_info || scorecard?.toss_info) && (
              <p className="text-xs text-kb-blue-soft">
                Toss: {formatTossText(scorecard?.toss_info ?? match.toss_info)}
              </p>
            )}
            {(match.result_summary || scorecard?.result_summary || match.status_text) &&
              !(
                match.match_status === "upcoming" &&
                !match.result_summary &&
                !scorecard?.result_summary &&
                match.status_text &&
                /\b(?:gmt|utc)\b/i.test(match.status_text)
              ) && (
                <p className="text-sm font-medium text-emerald-300">
                  {scorecard?.result_summary ?? match.result_summary ?? match.status_text}
                </p>
              )}
            {scorecard?.player_of_the_match && (
              <p className="text-xs font-medium text-amber-200">
                Player of the Match:{" "}
                <strong className="text-white">{scorecard.player_of_the_match}</strong>
              </p>
            )}
            {(match.is_stale || match.freshness_status === "STALE") && (
              <p className="rounded-xl border border-amber-400/35 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-100">
                {scorecard?.refresh_scheduled === false
                  ? "Score may be outdated — automatic refresh is currently paused; showing the last known cached score."
                  : scorecard?.refresh_scheduled === true
                    ? "Score may be outdated — next automatic provider sync is scheduled."
                    : "Score may be outdated — showing the last known cached score."}
              </p>
            )}
            {match.freshness_status === "DELAYED" && !match.is_stale && (
              <p className="rounded-xl border border-amber-400/35 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-100">
                Score update is slightly delayed and may lag live play.
              </p>
            )}
            {match.match_status === "live" && match.freshness_status === "UNKNOWN" && !match.is_stale && (
              <p className="rounded-xl border border-kb-blue-soft/25 bg-kb-surface/70 px-3 py-1.5 text-xs text-slate-300">
                Feed freshness unknown — update timestamp unavailable from provider.
              </p>
            )}
            {refreshWarning && (
              <div
                className={`flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3 py-2 text-xs ${
                  refreshWarningRecoverable
                    ? "border-amber-400/35 bg-amber-500/10 text-amber-100"
                    : "border-rose-400/35 bg-rose-500/10 text-rose-100"
                }`}
              >
                <span className="inline-flex min-w-0 items-center gap-2">
                  {refreshWarningRecoverable && !recovery.exhausted && (
                    <RefreshCw className="h-3 w-3 shrink-0 animate-spin" aria-hidden="true" />
                  )}
                  <span className="min-w-0 break-words">
                    {refreshWarningRecoverable && !recovery.exhausted
                      ? `${refreshWarning}${recovery.attempt > 0 ? ` (attempt ${recovery.attempt}/${recovery.maxAttempts})` : ""}`
                      : refreshWarningRecoverable && recovery.exhausted
                        ? "Rapid retries complete — slow background retry active while showing the latest available score."
                        : refreshWarning}
                  </span>
                </span>
                <button
                  type="button"
                  disabled={refreshing}
                  onClick={
                    refreshWarningRecoverable
                      ? recovery.retryNow
                      : () => void loadMatch(undefined, true, true)
                  }
                  className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-current/35 px-2.5 py-1 text-[11px] font-semibold hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-60 cursor-pointer"
                >
                  <RefreshCw className={`h-3 w-3 ${refreshing ? "animate-spin" : ""}`} aria-hidden="true" />
                  {recovery.exhausted || !refreshWarningRecoverable ? "Retry now" : "Retry"}
                </button>
              </div>
            )}
          </div>

          <div className="space-y-1.5 text-left tabular-nums md:text-right">
            {hasScoreData ? (
              match.scores.map((s, idx) => {
                const resolved = resolveInningDisplay(s.inning);
                const isLiveMatch = match.match_status === "live";
                const completed = isInningsCompleted(s, match.match_format);
                const crr =
                  isLiveMatch && !completed
                    ? computeCurrentRunRate(s.runs, s.overs)
                    : null;
                return (
                  <div key={`${s.inning}-${idx}`} className="text-sm">
                    <span className="text-slate-400">{resolved.label}: </span>
                    <strong className="text-white">
                      {s.runs ?? "–"}{s.wickets !== null ? `/${s.wickets}` : ""}
                    </strong>
                    {s.overs ? <span className="ml-1 text-kb-blue-soft">({s.overs} ov)</span> : null}
                    {crr !== null && (
                      <span className="ml-2 text-[11px] font-medium text-slate-400">
                        CRR {crr.toFixed(2)}
                      </span>
                    )}
                  </div>
                );
              })
            ) : match.match_status === "live" ? (
              <div className="space-y-1 rounded-2xl border border-kb-blue-soft/25 bg-kb-surface/65 px-4 py-3 text-left md:text-right">
                <p className="text-xs font-bold uppercase tracking-wide text-kb-blue-soft">
                  LIVE · SCORE NOT AVAILABLE
                </p>
                <p className="text-[11px] text-slate-400">
                  Provider reports this match in progress, but has not supplied score or innings data yet.
                </p>
                {scheduledDisplay && (
                  <p className="text-[11px] text-slate-500">Scheduled: {scheduledDisplay}</p>
                )}
              </div>
            ) : scheduledDisplay ? (
              <p className="text-xs text-slate-400">Scheduled: {scheduledDisplay}</p>
            ) : (
              <p className="text-xs text-slate-500">Time unavailable</p>
            )}
          </div>
        </div>

        <div
          role="tablist"
          aria-label="Match centre sections"
          className="flex flex-wrap gap-1.5 border-t border-kb-blue-soft/10 pt-4"
        >
          {availableTabs.map((tab) => (
            <button
              key={tab}
              type="button"
              role="tab"
              aria-selected={activeTab === tab}
              onClick={() => {
                setUserPickedTab(true);
                setActiveTab(tab);
              }}
              className={`rounded-xl px-3 py-1.5 text-xs font-semibold cursor-pointer ${
                activeTab === tab
                  ? "bg-gradient-to-r from-kb-purple to-kb-blue text-white"
                  : "border border-kb-blue-soft/15 bg-kb-bg/60 text-slate-300 hover:text-white"
              }`}
            >
              {MATCH_TAB_LABELS[tab]}
            </button>
          ))}
        </div>
      </section>

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_360px]">
        <div className="min-w-0 space-y-5">
          {activeTab === "Info" && (
            <section className="space-y-4">
              <div className="glass-panel grid gap-4 rounded-3xl p-6 text-xs sm:grid-cols-2">
                {match.tournament_name && (
                  <div>
                    <p className="text-slate-400">Competition / Series</p>
                    <p className="mt-1 font-medium text-white">{match.tournament_name}</p>
                  </div>
                )}
                {seriesMatchLabel && (
                  <div>
                    <p className="text-slate-400">Match Number</p>
                    <p className="mt-1 font-medium text-white">{seriesMatchLabel}</p>
                  </div>
                )}
                {match.venue && (
                  <div>
                    <p className="text-slate-400">Venue</p>
                    <p className="mt-1 font-medium text-white">{match.venue}</p>
                  </div>
                )}
                <div>
                  <p className="text-slate-400">
                    {match.scheduled_has_time === false
                      ? "Match Date (Start Time Unavailable)"
                      : "Scheduled Start (IST)"}
                  </p>
                  <p className="mt-1 font-medium text-white">
                    {scheduledDisplay ?? "Time unavailable"}
                  </p>
                </div>
                <div>
                  <p className="text-slate-400">Fixture Reference</p>
                  <p className="mt-1 break-all font-mono text-[11px] text-slate-300">{match.provider_match_id}</p>
                </div>
                {(scorecard?.toss_info || match.toss_info) && (
                  <div>
                    <p className="text-slate-400">Toss</p>
                    <p className="mt-1 font-medium text-white">
                      {formatTossText(scorecard?.toss_info ?? match.toss_info)}
                    </p>
                  </div>
                )}
                <div>
                  <p className="text-slate-400">Format Classification</p>
                  <p className="mt-1 font-medium text-white">
                    {displayFormatLabel(match.match_format)}
                    {match.match_format === "OTHER" && (
                      <span className="ml-1.5 text-[11px] font-normal text-slate-400">
                        (provider format not specified)
                      </span>
                    )}
                  </p>
                </div>
                <div>
                  <p className="text-slate-400">Data Source</p>
                  <p className="mt-1 font-medium text-white">
                    <ProviderAttribution
                      provider={match.provider}
                      attribution={scorecard?.attribution}
                    />
                  </p>
                </div>
              </div>
              {!hasScorecardData && (
                <div className="glass-card rounded-2xl border border-kb-blue-soft/15 px-5 py-4 text-xs text-slate-300">
                  Detailed player batting and bowling scorecard is not cached yet for this match.
                  Open the <strong>Scorecard</strong> tab for details, or follow{" "}
                  <strong>Live Match Updates</strong> and <strong>Live Match Chat</strong>.
                </div>
              )}
            </section>
          )}

          {activeTab === "Live Score" && match.scores.length > 0 && (
            <section className="glass-panel space-y-3 rounded-3xl p-6 text-xs text-slate-300">
              <h2 className="text-sm font-semibold text-white">Innings Score Summary</h2>
              {match.scores.map((s, idx) => {
                const resolved = resolveInningDisplay(s.inning);
                return (
                  <div
                    key={`${s.inning}-${idx}`}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-kb-blue-soft/15 bg-kb-bg/60 p-4"
                  >
                    <span className="font-medium text-slate-200">{resolved.label}</span>
                    <span className="text-base font-bold text-white tabular-nums">
                      {formatScoreValue(s.runs, s.wickets, s.overs)}
                    </span>
                  </div>
                );
              })}
              {!hasScorecardData && (
                <p className="rounded-xl border border-kb-blue-soft/15 bg-kb-bg/40 px-4 py-3 text-xs text-slate-400">
                  Team totals come from the provider&apos;s live score feed (/cricScore). Detailed
                  player-by-player stats require a cached /match_scorecard snapshot.
                </p>
              )}
            </section>
          )}

          {activeTab === "Scorecard" && (
            <>
              {scorecardState === "loading" && (
                <section className="glass-panel rounded-3xl p-6 text-xs text-kb-blue-soft">
                  Checking cached player scorecard...
                </section>
              )}
              {scorecardState === "syncing" && !hasScorecardData && (
                <section className="glass-panel flex items-center gap-2 rounded-3xl border border-amber-400/25 bg-amber-500/5 p-6 text-xs text-amber-100">
                  <RefreshCw className="h-3.5 w-3.5 shrink-0 animate-spin" aria-hidden="true" />
                  <span>Syncing player scorecard with the latest live score...</span>
                </section>
              )}
              {scorecardState === "sync_stalled" && !hasScorecardData && (
                <section className="glass-panel space-y-2 rounded-3xl border border-amber-400/30 bg-amber-500/5 p-6 text-xs text-amber-100">
                  <p className="font-semibold text-white">Player Scorecard Temporarily Out of Sync</p>
                  <p>
                    The provider&apos;s scorecard and live team score currently disagree. Krikbuzz Live
                    is waiting for an aligned provider snapshot and continues checking automatically.
                  </p>
                </section>
              )}
              {scorecardState !== "loading" && scorecardState !== "syncing" && scorecardState !== "sync_stalled" && !hasScorecardData && (
                <section className="glass-panel space-y-3 rounded-3xl border border-kb-blue-soft/15 p-6 text-xs text-slate-300">
                  <h2 className="text-sm font-bold text-white">Detailed Player Scorecard Unavailable</h2>
                  {scorecardState === "empty" ? (
                    <p>
                      A cached scorecard response exists for this match, but the provider did not
                      supply player batting or bowling rows yet.
                    </p>
                  ) : scorecardState === "error" ? (
                    <p>
                      Unable to read the cached player scorecard right now. Innings totals above
                      remain unaffected — try refreshing shortly.
                    </p>
                  ) : (
                    <>
                      <p>
                        {match.provider === "sportscore" ? (
                          <>
                            The innings score shown above comes from the SportScore live feed,
                            which supplies team totals only. Individual player lines require a
                            cached SportScore match-detail response.
                          </>
                        ) : (
                          <>
                            The innings score shown above comes from the CricketData{" "}
                            <code className="rounded bg-kb-bg px-1 py-0.5 text-kb-blue-soft">/cricScore</code>{" "}
                            feed, which supplies team totals only — not individual batter or bowler lines.
                          </>
                        )}
                      </p>
                      <p className="text-slate-400">
                        {match.provider === "sportscore" ? (
                          <>
                            Detailed player-by-player stats require a{" "}
                            <code className="rounded bg-kb-bg px-1 py-0.5 text-slate-300">/api/v1/match/</code>{" "}
                            snapshot cached on the server. Public views read cached data only.
                          </>
                        ) : (
                          <>
                            Detailed player-by-player stats require a{" "}
                            <code className="rounded bg-kb-bg px-1 py-0.5 text-slate-300">/match_scorecard</code>{" "}
                            snapshot cached on the server. The backend scheduler acquires scorecards
                            automatically as updates become available; public views read cached data only.
                          </>
                        )}
                      </p>
                    </>
                  )}
                  {isAdmin && token && (
                    <div className="space-y-2 pt-2">
                      <button
                        type="button"
                        disabled={fetchingScorecard}
                        onClick={() => void handleAdminFetchScorecard()}
                        className="inline-flex items-center gap-1.5 rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue px-3.5 py-2 text-xs font-semibold text-white hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-50 cursor-pointer"
                      >
                        <RefreshCw className={`h-3.5 w-3.5 ${fetchingScorecard ? "animate-spin" : ""}`} aria-hidden="true" />
                        {fetchingScorecard ? "Fetching from provider..." : "Fetch Player Scorecard (Admin)"}
                      </button>
                      {scorecardFetchFeedback && (
                        <p className="rounded-xl border border-amber-400/30 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-100">
                          {scorecardFetchFeedback}
                        </p>
                      )}
                    </div>
                  )}
                </section>
              )}
              {hasScorecardData && scorecard && (
                <section className="space-y-5">
                  {scorecard.scorecard_behind_live === true ? (
                    <p
                      role="status"
                      className="rounded-xl border border-amber-400/35 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-100"
                    >
                      Player figures are currently behind the latest team total.
                      {scorecardUpdatedLocal ? (
                        <span className="ml-1 text-amber-200/90">(Scorecard updated {scorecardUpdatedLocal})</span>
                      ) : null}
                    </p>
                  ) : (scorecardUpdatedLocal || scorecardSyncStatus === "updating") ? (
                    <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                      <span>{scorecardUpdatedLocal ? `Updated ${scorecardUpdatedLocal}` : ""}</span>
                      {scorecardSyncStatus === "updating" && (
                        <span className="inline-flex items-center gap-1 text-kb-blue-soft">
                          <RefreshCw className="h-3 w-3 animate-spin" aria-hidden="true" />
                          Updating...
                        </span>
                      )}
                    </div>
                  ) : null}
                  {scorecardSyncStatus === "ahead_minor" && (
                    <p
                      role="status"
                      className="rounded-xl border border-amber-400/35 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-100"
                    >
                      Player figures are slightly ahead of the live score summary. Waiting for synchronization.
                      {scorecardUpdatedLocal ? (
                        <span className="ml-1 text-amber-200/90">(Scorecard updated {scorecardUpdatedLocal})</span>
                      ) : null}
                    </p>
                  )}
                  {scorecardSyncStatus === "syncing_ahead" && (
                    <p
                      role="status"
                      className="rounded-xl border border-amber-400/30 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-100"
                    >
                      Newer player figures are syncing with the latest team score automatically.
                    </p>
                  )}
                  {scorecardSyncStatus === "sync_stalled" && (
                    <p
                      role="status"
                      className="rounded-xl border border-amber-400/30 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-100"
                    >
                      Provider scorecard and team score are temporarily out of sync — retaining the last aligned figures while checking automatically.
                    </p>
                  )}
                  {scorecardSyncStatus === "error" && (
                    <p
                      role="status"
                      className="rounded-xl border border-amber-400/30 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-100"
                    >
                      Unable to refresh scorecard right now — showing the latest valid figures while retrying.
                    </p>
                  )}
                  {isAdmin && token && (
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <button
                        type="button"
                        disabled={fetchingScorecard}
                        onClick={() => void handleAdminFetchScorecard()}
                        className="inline-flex items-center gap-1.5 rounded-xl border border-kb-blue-soft/25 bg-kb-surface/80 px-3 py-1.5 text-xs font-semibold text-kb-blue-soft hover:text-white disabled:cursor-not-allowed disabled:opacity-50 cursor-pointer"
                      >
                        <RefreshCw className={`h-3 w-3 ${fetchingScorecard ? "animate-spin" : ""}`} aria-hidden="true" />
                        {fetchingScorecard ? "Refreshing scorecard..." : "Refresh Scorecard (Admin)"}
                      </button>
                      {scorecardFetchFeedback && (
                        <p className="text-[11px] text-amber-200">{scorecardFetchFeedback}</p>
                      )}
                    </div>
                  )}
                  {populatedInnings.map((inn, innIdx) => {
                    const resolved = resolveInningDisplay(inn.inning);
                    const headerTeam = resolved.team && !resolved.team.is_placeholder ? resolved.team : null;
                    const headerSummary = inn.total_summary ?? resolved.summary;
                    return (
                      <div key={`${inn.inning}-${innIdx}`} className="glass-panel space-y-4 rounded-3xl p-5 sm:p-6">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2.5">
                            {headerTeam && (
                              <TeamIdentityBadge
                                team={headerTeam}
                                category={match.category}
                                sourceAttribution={match.provider === "sportscore" ? "SportScore" : "CricketData.org"}
                                size="sm"
                              />
                            )}
                            <h2 className="text-base font-bold text-white">{resolved.label}</h2>
                          </div>
                          {headerSummary && (
                            <span className="text-sm font-semibold text-kb-blue-soft tabular-nums">
                              {headerSummary}
                            </span>
                          )}
                        </div>

                        {renderBattingTable(inn)}

                        {(inn.extras_total !== null || inn.extras_detail) && (
                          <p className="text-xs text-slate-400 tabular-nums">
                            Extras:{" "}
                            {inn.extras_total !== null ? (
                              <strong className="text-slate-200">{inn.extras_total}</strong>
                            ) : (
                              <span className="text-slate-300">–</span>
                            )}
                            {inn.extras_detail ? ` (${inn.extras_detail})` : ""}
                          </p>
                        )}

                        {renderBowlingTable(inn)}

                        {inn.fall_of_wickets.length > 0 && (
                          <p className="text-[11px] text-slate-400">
                            Fall of wickets: {inn.fall_of_wickets.map((f) => f.label).join(" · ")}
                          </p>
                        )}
                      </div>
                    );
                  })}
                  {scorecard.partnerships.length > 0 && (
                    <div className="glass-panel space-y-3 rounded-3xl p-6">
                      <h2 className="text-base font-bold text-white">Partnerships</h2>
                      <ul className="space-y-1.5 text-xs text-slate-300">
                        {scorecard.partnerships.map((p, idx) => (
                          <li
                            key={`${idx}-${p}`}
                            className="rounded-xl border border-kb-blue-soft/10 bg-kb-bg/60 px-3 py-2"
                          >
                            {p}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </section>
              )}
            </>
          )}

          {activeTab === "Updates" && (
            <section className="glass-panel space-y-4 rounded-3xl p-6 text-xs text-slate-300">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Radio className="h-4 w-4 text-kb-blue-soft" aria-hidden="true" />
                  <h2 className="text-sm font-bold text-white">Live Match Updates</h2>
                </div>
                <span className="rounded-full border border-kb-blue-soft/20 bg-kb-bg/70 px-2.5 py-0.5 text-[10px] font-medium uppercase text-slate-300">
                  Score snapshots · Not ball-by-ball
                </span>
              </div>

              {!hasCommentaryData && (
                <p className="rounded-xl border border-kb-blue-soft/15 bg-kb-bg/45 px-3.5 py-2.5 text-[11px] text-slate-400">
                  Delivery-by-delivery ball commentary is not supplied by the current external
                  provider feed. Genuine score and status changes appear here whenever a synced
                  provider snapshot advances.
                </p>
              )}

              {updatesData?.note && (
                <p
                  className={`rounded-xl border px-3.5 py-2 text-[11px] ${
                    updatesData.persistence_ready
                      ? "border-kb-blue-soft/15 bg-kb-surface/40 text-slate-300"
                      : "border-amber-400/30 bg-amber-500/10 text-amber-100"
                  }`}
                >
                  {updatesData.note}
                </p>
              )}

              {updatesLoading && !updatesData && (
                <p className="py-6 text-center text-xs text-slate-400">Loading match updates...</p>
              )}

              {updatesData && updatesData.updates.length > 0 ? (
                <ul className="space-y-2.5">
                  {updatesData.updates.map((upd) => {
                    const stamp = formatMatchTimeIst(upd.provider_fetch_at ?? upd.created_at);
                    return (
                      <li
                        key={upd.id}
                        className="rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/65 p-4"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="rounded-full border border-kb-blue-soft/25 bg-kb-surface px-2 py-0.5 text-[10px] font-semibold uppercase text-kb-blue-soft">
                            {upd.update_kind.replace(/_/g, " ")}
                          </span>
                          <span className="text-[11px] text-slate-400">
                            {stamp ?? "Time unavailable"}
                            {!upd.is_persisted ? " · Current state" : ""}
                          </span>
                        </div>
                        <p className="mt-2 font-medium text-white">{upd.headline_text}</p>
                        {upd.ai_commentary && (
                          <p className="mt-2 inline-flex items-start gap-1.5 rounded-xl border border-kb-purple/30 bg-kb-purple/10 px-3 py-1.5 text-[11px] text-kb-blue-soft">
                            <Sparkles className="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
                            <span>{upd.ai_commentary}</span>
                          </p>
                        )}
                      </li>
                    );
                  })}
                </ul>
              ) : (
                !updatesLoading && (
                  <p className="py-6 text-center text-xs text-slate-400">
                    No score or status updates recorded yet for this match.
                  </p>
                )
              )}
            </section>
          )}

          {activeTab === "Batting" && hasScorecardData && scorecard && (
            <section className="space-y-5">
              {scorecard.scorecard_behind_live === true && (
                <p
                  role="status"
                  className="rounded-xl border border-amber-400/35 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-100"
                >
                  Player figures are currently behind the latest team total.
                  {scorecardUpdatedLocal ? (
                    <span className="ml-1 text-amber-200/90">(Scorecard updated {scorecardUpdatedLocal})</span>
                  ) : null}
                </p>
              )}
              {populatedInnings.map((inn, innIdx) => {
                const resolved = resolveInningDisplay(inn.inning);
                const headerSummary = inn.total_summary ?? resolved.summary;
                return (
                  <div key={`${inn.inning}-bat-${innIdx}`} className="glass-panel space-y-3 rounded-3xl p-5 sm:p-6">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h2 className="text-base font-bold text-white">{resolved.label} — Batting</h2>
                      {headerSummary && (
                        <span className="text-sm font-semibold text-kb-blue-soft tabular-nums">
                          {headerSummary}
                        </span>
                      )}
                    </div>
                    {renderBattingTable(inn)}
                    {(inn.extras_total !== null || inn.extras_detail) && (
                      <p className="text-xs text-slate-400 tabular-nums">
                        Extras:{" "}
                        {inn.extras_total !== null ? (
                          <strong className="text-slate-200">{inn.extras_total}</strong>
                        ) : (
                          <span className="text-slate-300">–</span>
                        )}
                        {inn.extras_detail ? ` (${inn.extras_detail})` : ""}
                      </p>
                    )}
                    {inn.fall_of_wickets.length > 0 && (
                      <p className="text-[11px] text-slate-400">
                        Fall of wickets: {inn.fall_of_wickets.map((f) => f.label).join(" · ")}
                      </p>
                    )}
                  </div>
                );
              })}
            </section>
          )}

          {activeTab === "Bowling" && hasScorecardData && scorecard && (
            <section className="space-y-5">
              {scorecard.scorecard_behind_live === true && (
                <p
                  role="status"
                  className="rounded-xl border border-amber-400/35 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-100"
                >
                  Player figures are currently behind the latest team total.
                  {scorecardUpdatedLocal ? (
                    <span className="ml-1 text-amber-200/90">(Scorecard updated {scorecardUpdatedLocal})</span>
                  ) : null}
                </p>
              )}
              {populatedInnings.map((inn, innIdx) => {
                const resolved = resolveInningDisplay(inn.inning);
                const headerSummary = inn.total_summary ?? resolved.summary;
                return (
                  <div key={`${inn.inning}-bowl-${innIdx}`} className="glass-panel space-y-3 rounded-3xl p-5 sm:p-6">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h2 className="text-base font-bold text-white">{resolved.label} — Bowling</h2>
                      {headerSummary && (
                        <span className="text-sm font-semibold text-kb-blue-soft tabular-nums">
                          {headerSummary}
                        </span>
                      )}
                    </div>
                    {renderBowlingTable(inn)}
                  </div>
                );
              })}
            </section>
          )}

          {activeTab === "Commentary" && (
            <section className="glass-panel space-y-3 rounded-3xl p-6 text-xs text-slate-300">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-sm font-bold text-white">Ball-by-Ball Commentary</h2>
                <span className="rounded-full border border-kb-blue-soft/20 bg-kb-bg/70 px-2.5 py-0.5 text-[10px] font-medium uppercase text-slate-300">
                  {hasCommentaryData ? "Provider delivery feed" : "Unavailable from provider"}
                </span>
              </div>
              {hasCommentaryData && scorecard ? (
                <ul className="space-y-1.5">
                  {scorecard.ball_by_ball.map((line, i) => (
                    <li key={i} className="rounded-xl border border-kb-blue-soft/10 bg-kb-bg/60 px-3 py-2">
                      {line}
                    </li>
                  ))}
                </ul>
              ) : (
                <div className="space-y-3 rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/45 p-4">
                  <p className="text-slate-300">
                    Genuine ball-by-ball delivery commentary is not supplied by the current{" "}
                    {match.provider === "sportscore" ? "SportScore" : "CricketData"}{" "}
                    feed for this match. Krikbuzz Live does not fabricate delivery descriptions from
                    team score snapshots.
                  </p>
                  <button
                    type="button"
                    onClick={() => {
                      setUserPickedTab(true);
                      setActiveTab("Updates");
                    }}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-kb-blue-soft/25 bg-kb-surface/80 px-3 py-1.5 text-[11px] font-semibold text-kb-blue-soft hover:text-white cursor-pointer"
                  >
                    <Radio className="h-3.5 w-3.5" aria-hidden="true" />
                    View Match Updates (Verified Snapshots)
                  </button>
                </div>
              )}
            </section>
          )}

          {activeTab === "Match Statistics" && hasScorecardData && scorecard && (
            <section className="glass-card space-y-3 rounded-2xl p-6 text-xs text-slate-300">
              {populatedInnings.map((inn, innIdx) => {
                const resolved = resolveInningDisplay(inn.inning);
                const validBats = inn.batting.filter((b) => typeof b.runs === "number");
                const topBat = validBats.sort((a, b) => (b.runs as number) - (a.runs as number))[0];
                const validBowls = inn.bowling.filter((bw) => typeof bw.wickets === "number");
                const topBowl = validBowls.sort(
                  (a, b) => (b.wickets as number) - (a.wickets as number),
                )[0];
                return (
                  <div
                    key={`${inn.inning}-${innIdx}`}
                    className="rounded-xl border border-kb-blue-soft/15 bg-kb-bg/60 p-4"
                  >
                    <h3 className="font-semibold text-white">{resolved.label}</h3>
                    {topBat ? (
                      <p className="mt-1 tabular-nums">
                        Top batter: {topBat.player_name} ({topBat.runs}
                        {topBat.balls !== null ? ` off ${topBat.balls}` : ""})
                      </p>
                    ) : (
                      <p className="mt-1 text-slate-400">Top batter: unavailable</p>
                    )}
                    {topBowl ? (
                      <p className="tabular-nums">
                        Best bowler: {topBowl.player_name} ({topBowl.wickets}/
                        {topBowl.runs !== null ? topBowl.runs : "–"})
                      </p>
                    ) : (
                      <p className="text-slate-400">Best bowler: unavailable</p>
                    )}
                  </div>
                );
              })}
            </section>
          )}

          {activeTab === "Graphs" && hasGraphsData && (
            <section>
              <CricketAnalytics
                analytics={
                  analytics ?? {
                    match_id: match.id,
                    source: "provider",
                    match_format: match.match_format,
                    is_demo: false,
                    has_over_by_over: false,
                    has_wickets_timeline: Boolean(
                      scorecard?.innings.some((inn) => inn.fall_of_wickets.length > 0),
                    ),
                    has_partnerships: Boolean(scorecard?.partnerships.length),
                    has_boundaries: Boolean(
                      scorecard?.innings.some((inn) =>
                        inn.batting.some((b) => b.fours !== null || b.sixes !== null),
                      ),
                    ),
                    shot_zone_available: false,
                    attribution: scorecard?.attribution ?? "Data powered by CricketData.org",
                    unavailable_reason: "Over-by-over data is not available for this match.",
                    innings: match.scores.map((s, idx) => {
                      const scInn = scorecard?.innings[idx];
                      const ovStr = s.overs ?? "";
                      const parts = ovStr.split(".");
                      const balls =
                        parts[0] && /^\d+$/.test(parts[0])
                          ? Number(parts[0]) * 6 +
                            (parts[1] && /^\d/.test(parts[1]) ? Math.min(5, Number(parts[1][0])) : 0)
                          : 0;
                      const rr =
                        s.runs !== null && balls > 0 ? Math.round((s.runs / balls) * 600) / 100 : null;
                      const hasB = Boolean(scInn?.batting.some((b) => b.fours !== null || b.sixes !== null));
                      const fTot = scInn ? scInn.batting.reduce((acc, b) => acc + (b.fours ?? 0), 0) : 0;
                      const sTot = scInn ? scInn.batting.reduce((acc, b) => acc + (b.sixes ?? 0), 0) : 0;
                      return {
                        innings_number: idx + 1,
                        label: s.inning,
                        batting_team: s.inning.replace(/\s+inning(?:s)?\s*\d*.*$/i, "").trim() || s.inning,
                        total_runs: s.runs,
                        wickets: s.wickets,
                        overs: s.overs,
                        run_rate: rr,
                        target_runs: idx === 1 ? match.target_runs : null,
                        runs_remaining: null,
                        required_run_rate: null,
                        is_super_over:
                          /super over/i.test(s.inning) ||
                          (["T20", "T10", "ODI", "LIST_A"].includes(match.match_format) && idx >= 2),
                        overs_summary: [],
                        phase_breakdown: [],
                        wicket_timeline: (scInn?.fall_of_wickets ?? []).map((f, wIdx) => ({
                          wicket_number: wIdx + 1,
                          over_ball: null,
                          batter: null,
                          bowler: null,
                          team_score: null,
                          dismissal: f.label,
                        })),
                        partnerships:
                          idx === 0
                            ? (scorecard?.partnerships ?? []).map((p, pIdx) => ({
                                wicket_number: pIdx + 1,
                                label: p,
                                batter_one: null,
                                batter_two: null,
                                runs: null,
                                balls: null,
                                duration: null,
                              }))
                            : [],
                        boundary_distribution: hasB
                          ? {
                              dot_balls: null,
                              singles_twos_threes: null,
                              fours: fTot,
                              sixes: sTot,
                              extras_balls: null,
                              fours_runs: fTot * 4,
                              sixes_runs: sTot * 6,
                            }
                          : null,
                      };
                    }),
                  }
                }
                loading={analyticsLoading}
              />
            </section>
          )}
        </div>

        <ExternalMatchChatPanel
          matchId={match.id}
          onMatchUpdate={handleSocketMatchUpdate}
          onReconnect={handleSocketReconnect}
        />
      </div>

      <footer className="text-center text-[11px] text-slate-500">
        <ProviderAttribution
          provider={match.provider}
          attribution={scorecard?.attribution}
        />
        {!isLiveNow && (match.scheduled_at || match.last_provider_fetch_at || match.source_updated_at)
          ? ` · ${
              !match.scheduled_at && match.last_provider_fetch_at ? "Fetched " : ""
            }${
              match.match_status === "completed" || match.match_status === "abandoned"
                ? formatMatchDateIst(match.scheduled_at ?? match.last_provider_fetch_at ?? match.source_updated_at) ?? ""
                : formatMatchTimeIst(match.scheduled_at ?? match.last_provider_fetch_at ?? match.source_updated_at) ?? ""
            }`
          : ""}
      </footer>
    </main>
  );
}
