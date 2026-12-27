import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  ArrowLeft,
  MessageSquare,
  RefreshCw,
  Send,
  Sparkles,
  Target,
  Trash2,
  Trophy,
  Wifi,
  WifiOff,
} from "lucide-react";
import { BrandLogo } from "../components/BrandLogo";
import { ChatEventCard } from "../components/ChatEventCard";
import { CricketAnalytics } from "../components/CricketAnalytics";
import { InningsSummaryCard } from "../components/InningsSummaryCard";
import { useAuth } from "../context/AuthContext";
import { useMatchSocket } from "../hooks/useMatchSocket";
import { useRecoveryPoll } from "../hooks/useRecoveryPoll";
import { buildChatTimeline } from "../utils/chatTimeline";
import { formatMatchDateTimeIst, formatMatchTimeIst } from "../utils/dateTimeIst";
import {
  ApiError,
  askMatchQuestion,
  fetchChatHistoryPage,
  fetchLeaderboard,
  fetchMatchAnalytics,
  fetchMatchBalls,
  fetchMatchCommentary,
  fetchMatchDetail,
  fetchMyPredictions,
  isAbortError,
  isTransientError,
  moderateChatMessage,
  sendChatMessage,
  submitPrediction,
} from "../services/api";
import type {
  BallEvent,
  ChatMessageItem,
  LeaderboardEntry,
  MatchAnalyticsResponse,
  MatchDetail,
  PredictionBucket,
  PredictionListResponse,
} from "../types/api";

type TabId = "feed" | "scorecard" | "analytics" | "predictions" | "leaderboard";
const TAB_ORDER: TabId[] = ["feed", "scorecard", "analytics", "predictions", "leaderboard"];
const BUCKETS: PredictionBucket[] = ["0-5", "6-10", "11+"];

interface CommentaryState {
  status: "pending" | "completed" | "failed";
  text: string | null;
  modelName?: string | null;
  errorCategory?: string | null;
}

function formatExtraLabel(extraType: string | null): string | null {
  switch (extraType) {
    case "wide":
      return "Wide";
    case "no_ball":
      return "No ball";
    case "bye":
      return "Bye";
    case "leg_bye":
      return "Leg bye";
    case "penalty":
      return "Penalty";
    default:
      return null;
  }
}

function formatDeliverySummary(ball: BallEvent): string {
  const batter = ball.striker ?? ball.batter;
  const parts: string[] = [];
  if (ball.bowler && batter) {
    parts.push(`${ball.bowler} to ${batter}`);
  } else if (ball.bowler) {
    parts.push(`Bowled by ${ball.bowler}`);
  } else if (batter) {
    parts.push(`${batter} facing`);
  }

  const extraLabel = formatExtraLabel(ball.extra_type);
  if (ball.is_wicket) {
    parts.push(ball.wicket_type ? `WICKET (${ball.wicket_type})` : "WICKET");
    if (ball.total_runs > 0) {
      parts.push(`${ball.total_runs} run${ball.total_runs === 1 ? "" : "s"}`);
    }
  } else if (extraLabel) {
    parts.push(
      `${extraLabel} · ${ball.total_runs} run${ball.total_runs === 1 ? "" : "s"}`,
    );
  } else if (ball.batsman_runs === 6) {
    parts.push("SIX · 6 runs");
  } else if (ball.batsman_runs === 4) {
    parts.push("FOUR · 4 runs");
  } else if (ball.total_runs === 0) {
    parts.push("Dot ball · 0 runs");
  } else {
    parts.push(`${ball.total_runs} run${ball.total_runs === 1 ? "" : "s"}`);
  }
  return parts.join(" · ");
}

function outcomeChip(ball: BallEvent): { label: string; className: string } {
  if (ball.is_wicket) {
    return { label: "W", className: "bg-rose-500/25 border-rose-400/50 text-rose-200" };
  }
  if (ball.extra_type === "wide") {
    return { label: `WD+${ball.total_runs}`, className: "bg-amber-500/20 border-amber-400/40 text-amber-200" };
  }
  if (ball.extra_type === "no_ball") {
    return { label: `NB+${ball.total_runs}`, className: "bg-amber-500/20 border-amber-400/40 text-amber-200" };
  }
  if (ball.extra_type === "bye") {
    return { label: `B${ball.extras}`, className: "bg-slate-500/25 border-slate-400/40 text-slate-200" };
  }
  if (ball.extra_type === "leg_bye") {
    return { label: `LB${ball.extras}`, className: "bg-slate-500/25 border-slate-400/40 text-slate-200" };
  }
  if (ball.batsman_runs === 6) {
    return { label: "6", className: "bg-kb-purple/35 border-kb-purple text-white shadow-sm shadow-kb-purple/40" };
  }
  if (ball.batsman_runs === 4) {
    return { label: "4", className: "bg-kb-blue/35 border-kb-blue-soft/60 text-white" };
  }
  return {
    label: String(ball.total_runs),
    className: "bg-kb-surface/80 border-kb-blue-soft/20 text-slate-200",
  };
}

const MAX_CHAT_CATCHUP_BATCHES = 20;
const CHAT_INITIAL_LIMIT = 60;
const CHAT_CATCHUP_LIMIT = 100;
const CHAT_OLDER_LIMIT = 50;
const MAX_REMOVED_IDS_CACHE = 500;

function recordRemovedId(map: Map<string, number>, id: string, modRev: number): void {
  const existing = map.get(id);
  if (existing !== undefined && existing >= modRev) {
    return;
  }
  map.delete(id);
  map.set(id, modRev);
  if (map.size > MAX_REMOVED_IDS_CACHE) {
    const oldestKey = map.keys().next().value;
    if (typeof oldestKey === "string") {
      map.delete(oldestKey);
    }
  }
}

function pickPreferredChatMessage(
  existing: ChatMessageItem,
  candidate: ChatMessageItem,
): ChatMessageItem {
  const existingRev = existing.moderation_rev;
  const candidateRev = candidate.moderation_rev;
  if (typeof existingRev === "number" && typeof candidateRev === "number") {
    if (candidateRev > existingRev) return candidate;
    if (candidateRev < existingRev) return existing;
    if (
      existing.moderation_status === "approved" &&
      (candidate.moderation_status === "pending_review" ||
        candidate.moderation_status === "rejected")
    ) {
      return existing;
    }
    return candidate;
  }
  if (typeof candidateRev === "number") return candidate;
  if (typeof existingRev === "number") return existing;
  if (
    existing.moderation_status === "approved" &&
    (candidate.moderation_status === "pending_review" ||
      candidate.moderation_status === "rejected")
  ) {
    return existing;
  }
  return candidate;
}

function sortChatMessages(messages: ChatMessageItem[]): ChatMessageItem[] {
  const byId = new Map<string, ChatMessageItem>();
  for (const m of messages) {
    const existing = byId.get(m.id);
    byId.set(m.id, existing ? pickPreferredChatMessage(existing, m) : m);
  }
  return Array.from(byId.values()).sort((a, b) => {
    if (
      typeof a.seq === "number" &&
      typeof b.seq === "number" &&
      a.seq !== b.seq
    ) {
      return a.seq - b.seq;
    }
    const ta = Date.parse(a.created_at);
    const tb = Date.parse(b.created_at);
    const aValid = !Number.isNaN(ta);
    const bValid = !Number.isNaN(tb);
    if (aValid && bValid && ta !== tb) return ta - tb;
    if (a.created_at !== b.created_at) return a.created_at.localeCompare(b.created_at);
    return a.id.localeCompare(b.id);
  });
}

function summarizePlayers(balls: BallEvent[], inningsNumber: number) {
  const batters = new Map<string, { runs: number; balls: number; fours: number; sixes: number }>();
  const bowlers = new Map<string, { runs: number; legal: number; wickets: number }>();
  for (const ball of balls) {
    if (ball.innings_number !== inningsNumber) {
      continue;
    }
    const striker = ball.striker ?? ball.batter;
    if (striker) {
      const curr = batters.get(striker) ?? { runs: 0, balls: 0, fours: 0, sixes: 0 };
      curr.runs += ball.batsman_runs;
      if (ball.extra_type !== "wide") {
        curr.balls += 1;
      }
      if (ball.batsman_runs === 4) curr.fours += 1;
      if (ball.batsman_runs === 6) curr.sixes += 1;
      batters.set(striker, curr);
    }
    if (ball.bowler) {
      const curr = bowlers.get(ball.bowler) ?? { runs: 0, legal: 0, wickets: 0 };
      if (!["bye", "leg_bye", "penalty"].includes(ball.extra_type ?? "")) {
        curr.runs += ball.total_runs;
      }
      if (ball.is_legal_delivery) curr.legal += 1;
      if (ball.is_wicket && ball.wicket_type !== "run_out") curr.wickets += 1;
      bowlers.set(ball.bowler, curr);
    }
  }
  return {
    batters: Array.from(batters.entries()).sort((a, b) => b[1].runs - a[1].runs),
    bowlers: Array.from(bowlers.entries()).sort(
      (a, b) => b[1].wickets - a[1].wickets || a[1].runs - b[1].runs,
    ),
  };
}

export function MatchCentrePage() {
  const { matchId = "demo" } = useParams<{ matchId: string }>();
  const { token, user, logout } = useAuth();
  const navigate = useNavigate();

  const [match, setMatch] = useState<MatchDetail | null>(null);
  const [balls, setBalls] = useState<BallEvent[]>([]);
  const [commentaryBySeq, setCommentaryBySeq] = useState<Record<number, CommentaryState>>({});
  const [commentaryLoading, setCommentaryLoading] = useState(false);
  const [commentaryError, setCommentaryError] = useState<string | null>(null);
  const [commentaryOrder, setCommentaryOrder] = useState<"latest" | "chronological">("latest");
  const [predictionsData, setPredictionsData] = useState<PredictionListResponse | null>(null);
  const [leaderboard, setLeaderboard] = useState<LeaderboardEntry[]>([]);
  const [chat, setChat] = useState<ChatMessageItem[]>([]);
  const [chatLoading, setChatLoading] = useState(false);
  const [chatLoadingOlder, setChatLoadingOlder] = useState(false);
  const [chatHasMoreOlder, setChatHasMoreOlder] = useState(false);
  const [chatOldestSeq, setChatOldestSeq] = useState<number | null>(null);
  const [chatCatchupNotice, setChatCatchupNotice] = useState<string | null>(null);
  const [chatLoadError, setChatLoadError] = useState<string | null>(null);
  const [chatErrTone, setChatErrTone] = useState<"rate_limit" | "moderation" | "error">("error");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [errorRecoverable, setErrorRecoverable] = useState(false);

  const [activeTab, setActiveTab] = useState<TabId>("feed");
  const [analytics, setAnalytics] = useState<MatchAnalyticsResponse | null>(null);
  const [analyticsLoading, setAnalyticsLoading] = useState(false);
  const [railTab, setRailTab] = useState<"chat" | "ask">("chat");
  const [selectedInnings, setSelectedInnings] = useState<number>(1);

  const [selectedBucket, setSelectedBucket] = useState<PredictionBucket>("6-10");
  const [predMsg, setPredMsg] = useState<string | null>(null);
  const [predErr, setPredErr] = useState<string | null>(null);
  const [predBusy, setPredBusy] = useState(false);

  const [chatInput, setChatInput] = useState("");
  const [chatErr, setChatErr] = useState<string | null>(null);
  const [chatNotice, setChatNotice] = useState<string | null>(null);
  const [chatBusy, setChatBusy] = useState(false);

  const [question, setQuestion] = useState("");
  const [qaHistory, setQaHistory] = useState<Array<{ q: string; a: string; isError?: boolean }>>([]);
  const [askBusy, setAskBusy] = useState(false);

  const chatEndRef = useRef<HTMLDivElement | null>(null);
  const lastOverKeyRef = useRef<string | null>(null);
  const prevSocketStatusRef = useRef<string | null>(null);
  const chatCursorSupportedRef = useRef<boolean>(false);
  const lastChatSeqRef = useRef<number | null>(null);
  const lastChatModRevRef = useRef<number | null>(null);
  const activeMatchIdRef = useRef<string>(matchId);
  activeMatchIdRef.current = matchId;
  const matchEpochRef = useRef<number>(0);
  const auxSeqRef = useRef({
    detail: 0,
    engagement: 0,
    commentary: 0,
    analytics: 0,
    chatSend: 0,
    predSubmit: 0,
    ask: 0,
  });
  const chatRequestSeqRef = useRef<number>(0);
  const loadRequestSeqRef = useRef<number>(0);
  const chatRefreshOwnerRef = useRef<number>(0);
  const chatOlderRequestSeqRef = useRef<number>(0);
  const chatRemovedIdsRef = useRef<Map<string, number>>(new Map());
  const chatApprovedModRevRef = useRef<Map<string, number>>(new Map());
  const localChatArrivalMsRef = useRef<Map<string, number>>(new Map());
  const chatRefreshInFlightRef = useRef<boolean>(false);
  const chatGapCatchupTimerRef = useRef<number | null>(null);
  const chatGapCatchupPendingRef = useRef<boolean>(false);
  const skipNextAutoScrollRef = useRef<boolean>(false);
  const tabRefs = useRef<Record<TabId, HTMLButtonElement | null>>({
    feed: null,
    scorecard: null,
    analytics: null,
    predictions: null,
    leaderboard: null,
  });

  useEffect(() => {
    if (activeTab !== "analytics") return;
    const reqMatchId = matchId;
    const reqEpoch = matchEpochRef.current;
    const analyticsSeq = (auxSeqRef.current.analytics += 1);
    const isCurrent = () =>
      reqMatchId === activeMatchIdRef.current &&
      reqEpoch === matchEpochRef.current &&
      analyticsSeq === auxSeqRef.current.analytics;
    const controller = new AbortController();
    setAnalyticsLoading(true);
    fetchMatchAnalytics(reqMatchId, controller.signal)
      .then((res) => {
        if (!isCurrent()) return;
        setAnalytics(res);
      })
      .catch((err: unknown) => {
        if (isAbortError(err) || controller.signal.aborted || !isCurrent()) return;
        setAnalytics(null);
      })
      .finally(() => {
        if (isCurrent()) {
          setAnalyticsLoading(false);
        }
      });
    return () => controller.abort();
  }, [activeTab, matchId, balls.length]);

  const refreshDetail = useCallback(async () => {
    const reqMatchId = matchId;
    const reqEpoch = matchEpochRef.current;
    const detailSeq = (auxSeqRef.current.detail += 1);
    const isCurrent = () =>
      reqMatchId === activeMatchIdRef.current &&
      reqEpoch === matchEpochRef.current &&
      detailSeq === auxSeqRef.current.detail;
    try {
      const detail = await fetchMatchDetail(reqMatchId);
      if (!isCurrent()) return;
      setMatch(detail);
    } catch {
      // Keep current rendered match state on transient refresh failure.
    }
  }, [matchId]);

  const refreshEngagement = useCallback(async () => {
    if (!token) return;
    const reqMatchId = matchId;
    const reqEpoch = matchEpochRef.current;
    const engagementSeq = (auxSeqRef.current.engagement += 1);
    const isCurrent = () =>
      reqMatchId === activeMatchIdRef.current &&
      reqEpoch === matchEpochRef.current &&
      engagementSeq === auxSeqRef.current.engagement;
    try {
      const [preds, lb] = await Promise.all([
        fetchMyPredictions(token, reqMatchId),
        fetchLeaderboard(reqMatchId),
      ]);
      if (!isCurrent()) return;
      setPredictionsData(preds);
      setLeaderboard(lb.entries);
    } catch {
      // Non-fatal background refresh.
    }
  }, [matchId, token]);

  const refreshCommentary = useCallback(
    async (signal?: AbortSignal) => {
      const reqMatchId = matchId;
      const reqEpoch = matchEpochRef.current;
      const commentarySeq = (auxSeqRef.current.commentary += 1);
      const isCurrent = () =>
        reqMatchId === activeMatchIdRef.current &&
        reqEpoch === matchEpochRef.current &&
        commentarySeq === auxSeqRef.current.commentary;
      setCommentaryLoading(true);
      try {
        const commList = await fetchMatchCommentary(reqMatchId, 0, signal);
        if (!isCurrent()) return;
        setCommentaryBySeq((prev) => {
          const next: Record<number, CommentaryState> = { ...prev };
          for (const item of commList) {
            // Never downgrade an already-completed line with stale non-completed state.
            if (next[item.sequence_number]?.status === "completed" && item.status !== "completed") {
              continue;
            }
            next[item.sequence_number] = {
              status: item.status,
              text: item.commentary,
              modelName: item.model_name,
              errorCategory: item.error_category,
            };
          }
          return next;
        });
        setCommentaryError(null);
      } catch (err: unknown) {
        if (isAbortError(err) || !isCurrent()) return;
        setCommentaryError("Unable to load AI commentary history right now.");
      } finally {
        if (isCurrent()) {
          setCommentaryLoading(false);
        }
      }
    },
    [matchId],
  );

  const refreshChat = useCallback(
    async (signal?: AbortSignal) => {
      if (chatRefreshInFlightRef.current) return;
      const reqMatchId = matchId;
      const reqEpoch = matchEpochRef.current;
      // Independent ownership token ensures a same-match loadMatchCentre() never wedges the lock.
      const refreshOwnerId = (chatRefreshOwnerRef.current += 1);
      const requestId = (chatRequestSeqRef.current += 1);
      const isAdmin = Boolean(token) && user?.role === "admin";
      chatRefreshInFlightRef.current = true;
      setChatLoading(true);
      const isOwner = () =>
        reqMatchId === activeMatchIdRef.current &&
        reqEpoch === matchEpochRef.current &&
        refreshOwnerId === chatRefreshOwnerRef.current;
      const isActiveChatWriter = () => isOwner() && requestId === chatRequestSeqRef.current;
      try {
        if (chatCursorSupportedRef.current && lastChatSeqRef.current !== null) {
          let cursorSeq = lastChatSeqRef.current;
          let cursorModRev = lastChatModRevRef.current ?? 0;
          let stillHasMore = false;
          let batches = 0;

          do {
            const page = await fetchChatHistoryPage(
              token,
              reqMatchId,
              {
                limit: CHAT_CATCHUP_LIMIT,
                after_seq: cursorSeq,
                after_mod_rev: cursorModRev,
              },
              signal,
            );
            if (!isActiveChatWriter()) {
              return;
            }
            const nextModRev =
              typeof page.latest_mod_rev === "number" ? page.latest_mod_rev : cursorModRev;
            if (!isAdmin) {
              const tombstones = Array.isArray(page.removed_tombstones)
                ? page.removed_tombstones
                : (page.removed_message_ids ?? []).map((id) => ({
                    id,
                    moderation_rev: nextModRev,
                  }));
              for (const tombstone of tombstones) {
                if (typeof tombstone.moderation_rev !== "number") continue;
                const approvedRev = chatApprovedModRevRef.current.get(tombstone.id);
                if (approvedRev !== undefined && approvedRev >= tombstone.moderation_rev) {
                  continue;
                }
                if (approvedRev !== undefined) {
                  chatApprovedModRevRef.current.delete(tombstone.id);
                }
                recordRemovedId(
                  chatRemovedIdsRef.current,
                  tombstone.id,
                  tombstone.moderation_rev,
                );
              }
            }
            const incoming = page.messages.filter((m) => {
              if (m.match_id && m.match_id !== reqMatchId) return false;
              if (isAdmin) return true;
              const removedRev = chatRemovedIdsRef.current.get(m.id);
              if (removedRev !== undefined) {
                // Only allow an explicit newer re-approval to clear a tombstone.
                if (
                  m.moderation_status === "approved" &&
                  typeof m.moderation_rev === "number" &&
                  m.moderation_rev > removedRev
                ) {
                  chatRemovedIdsRef.current.delete(m.id);
                  recordRemovedId(chatApprovedModRevRef.current, m.id, m.moderation_rev);
                  return true;
                }
                return false;
              }
              if (
                m.moderation_status === "approved" &&
                typeof m.moderation_rev === "number"
              ) {
                recordRemovedId(chatApprovedModRevRef.current, m.id, m.moderation_rev);
              }
              return true;
            });
            setChat((prev) => {
              const filteredPrev = isAdmin
                ? prev
                : prev.filter((m) => !chatRemovedIdsRef.current.has(m.id));
              return sortChatMessages([...filteredPrev, ...incoming]);
            });
            // Advance each stream cursor independently only to what the server actually delivered.
            if (typeof page.latest_seq === "number" && page.latest_seq > cursorSeq) {
              cursorSeq = page.latest_seq;
              lastChatSeqRef.current = cursorSeq;
            }
            if (nextModRev > cursorModRev) {
              cursorModRev = nextModRev;
              lastChatModRevRef.current = cursorModRev;
            }
            const hasMoreMessages =
              typeof page.has_more_messages === "boolean"
                ? page.has_more_messages
                : Boolean(page.has_more);
            const hasMoreModChanges = Boolean(page.has_more_mod_changes);
            stillHasMore =
              typeof page.has_more_messages === "boolean" ||
              typeof page.has_more_mod_changes === "boolean"
                ? hasMoreMessages || hasMoreModChanges
                : Boolean(page.has_more);
            batches += 1;
          } while (stillHasMore && batches < MAX_CHAT_CATCHUP_BATCHES);

          if (!isActiveChatWriter()) {
            return;
          }
          setChatCatchupNotice(
            stillHasMore
              ? "More missed messages are available — click Refresh to continue catching up."
              : null,
          );
          setChatLoadError(null);
          return;
        }

        // Pre-migration-0011 fallback: authoritative window reconciliation removes moderated msgs
        // while preserving genuinely newer WS messages that arrived after this request started.
        const startedAtMs = Date.now();
        const fallbackLimit = 200;
        const page = await fetchChatHistoryPage(
          token,
          reqMatchId,
          { limit: fallbackLimit },
          signal,
        );
        if (!isActiveChatWriter()) {
          return;
        }
        if (page.cursor_supported) {
          chatCursorSupportedRef.current = true;
          lastChatSeqRef.current = page.latest_seq ?? 0;
          lastChatModRevRef.current = page.latest_mod_rev ?? 0;
          setChatHasMoreOlder(Boolean(page.has_more_messages ?? page.has_more));
          setChatOldestSeq(page.oldest_seq ?? null);
        }
        const serverMsgs = page.messages.filter(
          (m) => !m.match_id || m.match_id === reqMatchId,
        );
        if (!isAdmin) {
          for (const m of serverMsgs) {
            if (
              m.moderation_status === "approved" &&
              typeof m.moderation_rev === "number"
            ) {
              const removedRev = chatRemovedIdsRef.current.get(m.id);
              if (removedRev !== undefined) {
                if (m.moderation_rev > removedRev) {
                  chatRemovedIdsRef.current.delete(m.id);
                  recordRemovedId(chatApprovedModRevRef.current, m.id, m.moderation_rev);
                }
              } else {
                recordRemovedId(chatApprovedModRevRef.current, m.id, m.moderation_rev);
              }
            }
          }
        }
        const serverIds = new Set(serverMsgs.map((m) => m.id));
        const oldestServerMs =
          serverMsgs.length > 0 ? Date.parse(serverMsgs[0].created_at) : Number.POSITIVE_INFINITY;
        const returnedFullWindow = serverMsgs.length >= fallbackLimit;

        setChat((prev) => {
          const keptLocal = prev.filter((m) => {
            if (serverIds.has(m.id)) return false;
            if (!isAdmin && chatRemovedIdsRef.current.has(m.id)) return false;
            const arrivedAt = localChatArrivalMsRef.current.get(m.id);
            if (arrivedAt !== undefined && arrivedAt >= startedAtMs) {
              return true;
            }
            const msgMs = Date.parse(m.created_at);
            if (
              returnedFullWindow &&
              !Number.isNaN(oldestServerMs) &&
              !Number.isNaN(msgMs) &&
              msgMs < oldestServerMs
            ) {
              return true;
            }
            return false;
          });
          return sortChatMessages([...keptLocal, ...serverMsgs]);
        });
        setChatCatchupNotice(null);
        setChatLoadError(null);
      } catch (err: unknown) {
        if (isAbortError(err)) return;
        if (!isActiveChatWriter()) {
          return;
        }
        if (token && err instanceof ApiError && err.status === 401) {
          logout();
          navigate(`/login?redirect=${encodeURIComponent(`/matches/${reqMatchId}`)}`, {
            replace: true,
          });
          return;
        }
        setChatLoadError("Unable to load chat messages right now.");
      } finally {
        let shouldRunPendingCatchup = false;
        if (isOwner()) {
          chatRefreshInFlightRef.current = false;
          if (chatGapCatchupPendingRef.current) {
            chatGapCatchupPendingRef.current = false;
            shouldRunPendingCatchup = true;
          }
        }
        if (isActiveChatWriter()) {
          setChatLoading(false);
        }
        if (shouldRunPendingCatchup && chatGapCatchupTimerRef.current === null) {
          const scheduledMatchId = reqMatchId;
          const scheduledEpoch = reqEpoch;
          chatGapCatchupTimerRef.current = window.setTimeout(() => {
            chatGapCatchupTimerRef.current = null;
            if (
              scheduledMatchId === activeMatchIdRef.current &&
              scheduledEpoch === matchEpochRef.current
            ) {
              void refreshChat();
            }
          }, 250);
        }
      }
    },
    [matchId, token, user?.role, logout, navigate],
  );

  const scheduleChatCatchup = useCallback(() => {
    if (!token || !chatCursorSupportedRef.current || lastChatSeqRef.current === null) {
      return;
    }
    if (chatRefreshInFlightRef.current) {
      chatGapCatchupPendingRef.current = true;
      return;
    }
    if (chatGapCatchupTimerRef.current !== null) {
      return;
    }
    const scheduledMatchId = matchId;
    const scheduledEpoch = matchEpochRef.current;
    chatGapCatchupTimerRef.current = window.setTimeout(() => {
      chatGapCatchupTimerRef.current = null;
      if (
        scheduledMatchId === activeMatchIdRef.current &&
        scheduledEpoch === matchEpochRef.current
      ) {
        void refreshChat();
      }
    }, 250);
  }, [matchId, token, refreshChat]);

  const handleLoadOlderChat = useCallback(async () => {
    if (chatLoadingOlder || !chatHasMoreOlder || chatOldestSeq === null) {
      return;
    }
    const reqMatchId = matchId;
    const reqEpoch = matchEpochRef.current;
    const olderReqId = (chatOlderRequestSeqRef.current += 1);
    const isCurrentOlder = () =>
      reqMatchId === activeMatchIdRef.current &&
      reqEpoch === matchEpochRef.current &&
      olderReqId === chatOlderRequestSeqRef.current;
    const isAdmin = Boolean(token) && user?.role === "admin";
    setChatLoadingOlder(true);
    try {
      const page = await fetchChatHistoryPage(token, reqMatchId, {
        limit: CHAT_OLDER_LIMIT,
        before_seq: chatOldestSeq,
      });
      if (!isCurrentOlder()) {
        return;
      }
      const incoming = page.messages.filter((m) => {
        if (m.match_id && m.match_id !== reqMatchId) return false;
        if (isAdmin) return true;
        const removedRev = chatRemovedIdsRef.current.get(m.id);
        if (removedRev !== undefined) {
          if (
            m.moderation_status === "approved" &&
            typeof m.moderation_rev === "number" &&
            m.moderation_rev > removedRev
          ) {
            chatRemovedIdsRef.current.delete(m.id);
            recordRemovedId(chatApprovedModRevRef.current, m.id, m.moderation_rev);
            return true;
          }
          return false;
        }
        if (
          m.moderation_status === "approved" &&
          typeof m.moderation_rev === "number"
        ) {
          recordRemovedId(chatApprovedModRevRef.current, m.id, m.moderation_rev);
        }
        return true;
      });
      skipNextAutoScrollRef.current = true;
      setChat((prev) => sortChatMessages([...incoming, ...prev]));
      if (typeof page.oldest_seq === "number") {
        setChatOldestSeq((prev) =>
          prev === null ? page.oldest_seq ?? null : Math.min(prev, page.oldest_seq ?? prev),
        );
      }
      setChatHasMoreOlder(Boolean(page.has_more));
      setChatLoadError(null);
    } catch (err: unknown) {
      if (isAbortError(err) || !isCurrentOlder()) return;
      if (token && err instanceof ApiError && err.status === 401) {
        logout();
        navigate(`/login?redirect=${encodeURIComponent(`/matches/${reqMatchId}`)}`, {
          replace: true,
        });
        return;
      }
      setChatLoadError("Unable to load older chat messages right now.");
    } finally {
      if (isCurrentOlder()) {
        setChatLoadingOlder(false);
      }
    }
  }, [token, chatLoadingOlder, chatHasMoreOlder, chatOldestSeq, user?.role, matchId, logout, navigate]);

  const loadMatchCentre = useCallback(
    (signal?: AbortSignal, silent = false) => {
      const reqMatchId = matchId;
      const reqEpoch = matchEpochRef.current;
      const loadRequestId = (loadRequestSeqRef.current += 1);
      const chatRequestId = (chatRequestSeqRef.current += 1);
      chatOlderRequestSeqRef.current += 1;
      setChatLoadingOlder(false);
      auxSeqRef.current.detail += 1;
      auxSeqRef.current.engagement += 1;
      auxSeqRef.current.commentary += 1;
      const isCurrentLoad = () =>
        reqMatchId === activeMatchIdRef.current &&
        reqEpoch === matchEpochRef.current &&
        loadRequestId === loadRequestSeqRef.current;

      if (!silent) {
        setLoading(true);
        setError(null);
        setErrorRecoverable(false);
        setCommentaryLoading(true);
        setCommentaryError(null);
        setChatLoading(true);
        setChatLoadError(null);
      }

      return Promise.all([
        fetchMatchDetail(reqMatchId, signal),
        fetchMatchBalls(reqMatchId, 0, signal),
        fetchMatchCommentary(reqMatchId, 0, signal)
          .then((items) => ({ ok: true as const, items }))
          .catch((err: unknown) => {
            if (isAbortError(err)) throw err;
            return { ok: false as const, items: [] };
          }),
        token ? fetchMyPredictions(token, reqMatchId, signal) : Promise.resolve(null),
        fetchLeaderboard(reqMatchId, signal),
        fetchChatHistoryPage(token, reqMatchId, { limit: CHAT_INITIAL_LIMIT }, signal)
          .then((page) => ({ ok: true as const, page }))
          .catch((err: unknown) => {
            if (
              isAbortError(err) ||
              (err instanceof ApiError && (err.status === 401 || err.status === 403))
            ) {
              throw err;
            }
            return { ok: false as const, page: null };
          }),
      ])
        .then(([detail, ballList, commRes, preds, lb, chatRes]) => {
          if (!isCurrentLoad()) {
            return;
          }
          setMatch(detail);
          setSelectedInnings(detail.current_innings);
          setBalls(ballList);
          if (ballList.length > 0) {
            const latest = ballList[ballList.length - 1];
            lastOverKeyRef.current = `${latest.innings_number}:${latest.over_number}`;
          }
          if (commRes.ok) {
            const commMap: Record<number, CommentaryState> = {};
            for (const item of commRes.items) {
              commMap[item.sequence_number] = {
                status: item.status,
                text: item.commentary,
                modelName: item.model_name,
                errorCategory: item.error_category,
              };
            }
            setCommentaryBySeq(commMap);
            setCommentaryError(null);
          } else {
            setCommentaryError("Unable to load AI commentary history right now.");
          }
          setCommentaryLoading(false);
          setPredictionsData(preds);
          setLeaderboard(lb.entries);
          if (chatRequestId === chatRequestSeqRef.current) {
            if (chatRes.ok && chatRes.page) {
              const page = chatRes.page;
              const isAdmin = user?.role === "admin";
              const msgs = page.messages.filter((m) => {
                if (m.match_id && m.match_id !== reqMatchId) return false;
                if (isAdmin) return true;
                const removedRev = chatRemovedIdsRef.current.get(m.id);
                if (removedRev !== undefined) {
                  if (
                    m.moderation_status === "approved" &&
                    typeof m.moderation_rev === "number" &&
                    m.moderation_rev > removedRev
                  ) {
                    chatRemovedIdsRef.current.delete(m.id);
                    recordRemovedId(chatApprovedModRevRef.current, m.id, m.moderation_rev);
                    return true;
                  }
                  return false;
                }
                if (
                  m.moderation_status === "approved" &&
                  typeof m.moderation_rev === "number"
                ) {
                  recordRemovedId(chatApprovedModRevRef.current, m.id, m.moderation_rev);
                }
                return true;
              });
              chatCursorSupportedRef.current = Boolean(page.cursor_supported);
              lastChatSeqRef.current =
                typeof page.latest_seq === "number" ? page.latest_seq : null;
              lastChatModRevRef.current =
                typeof page.latest_mod_rev === "number" ? page.latest_mod_rev : null;
              setChatOldestSeq(typeof page.oldest_seq === "number" ? page.oldest_seq : null);
              setChatHasMoreOlder(
                Boolean(page.cursor_supported && (page.has_more_messages ?? page.has_more)),
              );
              setChatCatchupNotice(null);
              setChat(sortChatMessages(msgs));
              setChatLoadError(null);
            } else {
              setChatLoadError("Unable to load chat messages right now.");
            }
            setChatLoading(false);
          }
          setError(null);
          setErrorRecoverable(false);
        })
        .catch((err: unknown) => {
          if (isAbortError(err) || !isCurrentLoad()) return;
          if (err instanceof ApiError && err.status === 401) {
            logout();
            navigate(`/login?redirect=${encodeURIComponent(`/matches/${reqMatchId}`)}`, {
              replace: true,
            });
            return;
          }
          const recoverable = isTransientError(err);
          setErrorRecoverable(recoverable);
          setError(
            recoverable
              ? "Reconnecting to match centre — waiting for server response..."
              : err instanceof ApiError
                ? err.message
                : "Failed to load match centre.",
          );
          setCommentaryLoading(false);
          if (chatRequestId === chatRequestSeqRef.current) {
            setChatLoading(false);
          }
        })
        .finally(() => {
          if (isCurrentLoad()) {
            setLoading(false);
          }
        });
    },
    [matchId, token, user?.role, logout, navigate],
  );

  useEffect(() => {
    // Reset all match-specific state cleanly whenever matchId changes.
    matchEpochRef.current += 1;
    setMatch(null);
    setError(null);
    setErrorRecoverable(false);
    setBalls([]);
    setCommentaryBySeq({});
    setCommentaryLoading(false);
    setCommentaryError(null);
    setAnalytics(null);
    setAnalyticsLoading(false);
    setPredictionsData(null);
    setLeaderboard([]);
    setChat([]);
    setChatLoading(false);
    setChatLoadError(null);
    setChatHasMoreOlder(false);
    setChatOldestSeq(null);
    setChatLoadingOlder(false);
    setChatCatchupNotice(null);
    setQaHistory([]);
    setQuestion("");
    setAskBusy(false);
    setPredMsg(null);
    setPredErr(null);
    setPredBusy(false);
    setChatInput("");
    setChatErr(null);
    setChatNotice(null);
    setChatBusy(false);
    if (chatGapCatchupTimerRef.current !== null) {
      window.clearTimeout(chatGapCatchupTimerRef.current);
      chatGapCatchupTimerRef.current = null;
    }
    chatGapCatchupPendingRef.current = false;
    activeMatchIdRef.current = matchId;
    loadRequestSeqRef.current += 1;
    chatRefreshOwnerRef.current += 1;
    chatRequestSeqRef.current += 1;
    chatOlderRequestSeqRef.current += 1;
    auxSeqRef.current.detail += 1;
    auxSeqRef.current.engagement += 1;
    auxSeqRef.current.commentary += 1;
    auxSeqRef.current.analytics += 1;
    auxSeqRef.current.chatSend += 1;
    auxSeqRef.current.predSubmit += 1;
    auxSeqRef.current.ask += 1;
    lastOverKeyRef.current = null;
    prevSocketStatusRef.current = null;
    chatCursorSupportedRef.current = false;
    lastChatSeqRef.current = null;
    lastChatModRevRef.current = null;
    chatRemovedIdsRef.current = new Map();
    chatApprovedModRevRef.current = new Map();
    localChatArrivalMsRef.current = new Map();
    chatRefreshInFlightRef.current = false;
    skipNextAutoScrollRef.current = false;

    const controller = new AbortController();
    void loadMatchCentre(controller.signal, false);
    return () => {
      controller.abort();
      matchEpochRef.current += 1;
      loadRequestSeqRef.current += 1;
      if (chatGapCatchupTimerRef.current !== null) {
        window.clearTimeout(chatGapCatchupTimerRef.current);
        chatGapCatchupTimerRef.current = null;
      }
      chatGapCatchupPendingRef.current = false;
    };
  }, [matchId, token, loadMatchCentre]);

  const recovery = useRecoveryPoll({
    active: Boolean(error && errorRecoverable && !match),
    onRetry: () => loadMatchCentre(undefined, true),
  });

  const chatTimeline = useMemo(
    () => buildChatTimeline(chat, balls, matchId),
    [chat, balls, matchId],
  );

  useEffect(() => {
    if (railTab === "chat") {
      if (skipNextAutoScrollRef.current) {
        skipNextAutoScrollRef.current = false;
        return;
      }
      chatEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
    }
  }, [chatTimeline.length, railTab]);

  const maxSeq = useMemo(
    () => balls.reduce((max, b) => Math.max(max, b.sequence_number), 0),
    [balls],
  );

  const handleBall = useCallback(
    (incoming: BallEvent) => {
      if (incoming.match_id && incoming.match_id !== matchId) {
        return;
      }
      const seq = typeof incoming.seq === "number" ? incoming.seq : incoming.sequence_number;
      const normalized: BallEvent = { ...incoming, sequence_number: seq };
      setBalls((prev) => {
        if (
          prev.some(
            (b) =>
              b.sequence_number === seq || (Boolean(normalized.id) && b.id === normalized.id),
          )
        ) {
          return prev;
        }
        return [...prev, normalized].sort((a, b) => a.sequence_number - b.sequence_number);
      });
      setCommentaryBySeq((prev) => {
        if (prev[seq]) {
          return prev;
        }
        return {
          ...prev,
          [seq]: { status: "pending", text: null },
        };
      });
      void refreshDetail();

      // Refresh prediction availability whenever the first ball of a new over starts.
      const overKey = `${normalized.innings_number}:${normalized.over_number}`;
      if (lastOverKeyRef.current !== overKey) {
        lastOverKeyRef.current = overKey;
        void refreshEngagement();
      }
    },
    [matchId, refreshDetail, refreshEngagement],
  );

  const handleCommentary = useCallback((seq: number, text: string, modelName?: string | null) => {
    setCommentaryBySeq((prev) => ({
      ...prev,
      [seq]: {
        status: "completed",
        text,
        modelName: modelName ?? prev[seq]?.modelName ?? null,
        errorCategory: null,
      },
    }));
  }, []);

  const handleCommentaryStatus = useCallback(
    (seq: number, status: "pending" | "completed" | "failed", errorCategory?: string | null) => {
      setCommentaryBySeq((prev) => {
        if (prev[seq]?.status === "completed" && status !== "completed") {
          return prev;
        }
        return {
          ...prev,
          [seq]: {
            status,
            text: prev[seq]?.text ?? null,
            modelName: prev[seq]?.modelName ?? null,
            errorCategory: errorCategory ?? prev[seq]?.errorCategory ?? null,
          },
        };
      });
    },
    [],
  );

  const handleChat = useCallback(
    (message: ChatMessageItem) => {
      if (matchId !== activeMatchIdRef.current) {
        return;
      }
      if (message.match_id && message.match_id !== matchId) {
        return;
      }
      const isAdmin = user?.role === "admin";
      if (!isAdmin) {
        const removedRev = chatRemovedIdsRef.current.get(message.id);
        if (removedRev !== undefined) {
          if (
            message.moderation_status === "approved" &&
            typeof message.moderation_rev === "number" &&
            message.moderation_rev > removedRev
          ) {
            chatRemovedIdsRef.current.delete(message.id);
          } else {
            return;
          }
        }
        if (
          message.moderation_status === "approved" &&
          typeof message.moderation_rev === "number"
        ) {
          recordRemovedId(chatApprovedModRevRef.current, message.id, message.moderation_rev);
        }
      }
      localChatArrivalMsRef.current.set(message.id, Date.now());
      if (localChatArrivalMsRef.current.size > 500) {
        const oldestKey = localChatArrivalMsRef.current.keys().next().value;
        if (typeof oldestKey === "string") {
          localChatArrivalMsRef.current.delete(oldestKey);
        }
      }
      // Do not advance authoritative HTTP catch-up cursors from sparse WS events.
      // Schedule a bounded HTTP catch-up if seq or moderation_rev suggests a missed event.
      const seqGap =
        typeof message.seq === "number" &&
        lastChatSeqRef.current !== null &&
        message.seq > lastChatSeqRef.current + 1;
      const revGap =
        typeof message.moderation_rev === "number" &&
        lastChatModRevRef.current !== null &&
        message.moderation_rev > lastChatModRevRef.current + 1;
      if (seqGap || revGap) {
        scheduleChatCatchup();
      }
      setChat((prev) => sortChatMessages([...prev, message]));
    },
    [matchId, user?.role, scheduleChatCatchup],
  );

  const handleChatRemoved = useCallback(
    (messageId: string, modRev?: number) => {
      if (user?.role === "admin") {
        setChat((prev) =>
          prev.map((m) => {
            if (m.id !== messageId) return m;
            if (
              typeof modRev === "number" &&
              typeof m.moderation_rev === "number" &&
              modRev < m.moderation_rev
            ) {
              return m;
            }
            return {
              ...m,
              moderation_status: "removed",
              moderation_rev: typeof modRev === "number" ? modRev : m.moderation_rev,
            };
          }),
        );
      } else {
        if (typeof modRev === "number") {
          const approvedRev = chatApprovedModRevRef.current.get(messageId);
          if (approvedRev !== undefined && approvedRev >= modRev) {
            return;
          }
          if (approvedRev !== undefined) {
            chatApprovedModRevRef.current.delete(messageId);
          }
        }
        const effectiveRev =
          typeof modRev === "number" ? modRev : (lastChatModRevRef.current ?? 0) + 1;
        recordRemovedId(chatRemovedIdsRef.current, messageId, effectiveRev);
        setChat((prev) => prev.filter((m) => m.id !== messageId));
      }
      // Keep authoritative lastChatModRevRef strictly driven by HTTP catch-up responses.
      if (
        typeof modRev === "number" &&
        lastChatModRevRef.current !== null &&
        modRev > lastChatModRevRef.current + 1
      ) {
        scheduleChatCatchup();
      }
    },
    [user?.role, scheduleChatCatchup],
  );

  const handleAuthExpired = useCallback(() => {
    if (matchId !== activeMatchIdRef.current) return;
    logout();
    navigate(`/login?redirect=${encodeURIComponent(`/matches/${matchId}`)}`, { replace: true });
  }, [logout, navigate, matchId]);

  const handleGap = useCallback(
    (expectedSeq: number) => {
      const reqMatchId = matchId;
      const reqEpoch = matchEpochRef.current;
      const isSameSession = () =>
        reqMatchId === activeMatchIdRef.current && reqEpoch === matchEpochRef.current;
      const sinceSeq = Math.max(0, expectedSeq - 1);
      fetchMatchBalls(reqMatchId, sinceSeq)
        .then((missedBalls) => {
          if (!isSameSession() || missedBalls.length === 0) return;
          setBalls((prev) => {
            const bySeq = new Map<number, BallEvent>();
            for (const b of prev) {
              bySeq.set(b.sequence_number, b);
            }
            for (const b of missedBalls) {
              if (b.match_id && b.match_id !== reqMatchId) {
                continue;
              }
              const seq = typeof b.seq === "number" ? b.seq : b.sequence_number;
              if (!bySeq.has(seq)) {
                bySeq.set(seq, { ...b, sequence_number: seq });
              }
            }
            return Array.from(bySeq.values()).sort((a, b) => a.sequence_number - b.sequence_number);
          });
          void refreshDetail();
        })
        .catch(() => {
          // Next reconnect resumes from lastSeqRef and replays any remaining gap.
        });
    },
    [matchId, refreshDetail],
  );

  // Wait for REST hydration before connecting WebSocket so both don't replay since=0 concurrently.
  const {
    status: socketStatus,
    reconnectNow,
    reconnectAttemptCount,
    maxReconnectAttempts,
    isDelayed: socketDelayed,
  } = useMatchSocket({
    matchId,
    token,
    enabled: Boolean(token) && !loading && !error && Boolean(match),
    initialLastSeq: maxSeq,
    onBall: handleBall,
    onGap: handleGap,
    onCommentary: handleCommentary,
    onCommentaryStatus: handleCommentaryStatus,
    onChat: handleChat,
    onChatRemoved: handleChatRemoved,
    onPredictionScored: () => {
      void refreshEngagement();
    },
    onAuthExpired: handleAuthExpired,
  });

  // Recover commentary and chat messages persisted while the WebSocket was disconnected.
  useEffect(() => {
    const prev = prevSocketStatusRef.current;
    prevSocketStatusRef.current = socketStatus;
    if ((prev === "reconnecting" || prev === "offline") && socketStatus === "live") {
      void refreshCommentary();
      void refreshChat();
    }
  }, [socketStatus, refreshCommentary, refreshChat]);

  const handleTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>, currentIdx: number) => {
    let nextIdx: number | null = null;
    if (event.key === "ArrowRight") {
      nextIdx = (currentIdx + 1) % TAB_ORDER.length;
    } else if (event.key === "ArrowLeft") {
      nextIdx = (currentIdx - 1 + TAB_ORDER.length) % TAB_ORDER.length;
    } else if (event.key === "Home") {
      nextIdx = 0;
    } else if (event.key === "End") {
      nextIdx = TAB_ORDER.length - 1;
    }
    if (nextIdx !== null) {
      event.preventDefault();
      const nextTab = TAB_ORDER[nextIdx];
      setActiveTab(nextTab);
      tabRefs.current[nextTab]?.focus();
    }
  };

  const handleSubmitPrediction = async (event: FormEvent) => {
    event.preventDefault();
    if (
      !token ||
      !predictionsData ||
      predictionsData.current_innings === null ||
      predictionsData.open_over === null
    ) {
      return;
    }
    const reqMatchId = matchId;
    const reqEpoch = matchEpochRef.current;
    const predSeq = (auxSeqRef.current.predSubmit += 1);
    const isSameSession = () =>
      reqMatchId === activeMatchIdRef.current && reqEpoch === matchEpochRef.current;
    const isCurrentSubmit = () =>
      isSameSession() && predSeq === auxSeqRef.current.predSubmit;
    setPredErr(null);
    setPredMsg(null);
    setPredBusy(true);
    try {
      const created = await submitPrediction(
        token,
        reqMatchId,
        predictionsData.current_innings,
        predictionsData.open_over,
        selectedBucket,
      );
      if (!isSameSession()) return;
      setPredMsg(
        `Locked bucket ${created.bucket} for Innings ${created.innings}, Over ${created.over}!`,
      );
      await refreshEngagement();
    } catch (err: unknown) {
      if (!isSameSession()) return;
      setPredErr(err instanceof ApiError ? err.message : "Could not submit prediction.");
    } finally {
      if (isCurrentSubmit()) {
        setPredBusy(false);
      }
    }
  };

  const handleSendChat = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = chatInput.trim();
    if (!token || !trimmed) return;
    const reqMatchId = matchId;
    const reqEpoch = matchEpochRef.current;
    const sendSeq = (auxSeqRef.current.chatSend += 1);
    const isSameSession = () =>
      reqMatchId === activeMatchIdRef.current && reqEpoch === matchEpochRef.current;
    const isCurrentSend = () =>
      isSameSession() && sendSeq === auxSeqRef.current.chatSend;
    setChatErr(null);
    setChatNotice(null);
    setChatBusy(true);
    try {
      const sent = await sendChatMessage(token, reqMatchId, trimmed);
      // Server-side persistence succeeded even if the user switched matches; skip UI updates only.
      if (!isSameSession()) return;
      setChatInput("");
      setChatErr(null);
      setChatNotice(null);
      handleChat(sent);
    } catch (err: unknown) {
      if (!isSameSession()) return;
      if (err instanceof ApiError && err.status === 401) {
        logout();
        navigate(`/login?redirect=${encodeURIComponent(`/matches/${reqMatchId}`)}`, {
          replace: true,
        });
        return;
      }
      if (err instanceof ApiError && err.status === 429) {
        setChatErrTone("rate_limit");
        setChatErr(err.message);
      } else if (err instanceof ApiError && err.status === 422) {
        setChatErrTone("moderation");
        setChatErr(err.message);
      } else if (err instanceof ApiError && err.status === 503) {
        if (/held for review/i.test(err.message)) {
          setChatInput("");
        }
        setChatNotice(err.message);
      } else {
        setChatErrTone("error");
        setChatErr(err instanceof ApiError ? err.message : "Could not send message.");
      }
    } finally {
      if (isCurrentSend()) {
        setChatBusy(false);
      }
    }
  };

  const handleModerate = async (messageId: string, nextStatus: "approved" | "removed") => {
    if (!token) return;
    const reqMatchId = matchId;
    const reqEpoch = matchEpochRef.current;
    const isSameSession = () =>
      reqMatchId === activeMatchIdRef.current && reqEpoch === matchEpochRef.current;
    try {
      const updated = await moderateChatMessage(token, reqMatchId, messageId, nextStatus);
      // Server-side moderation remains committed even if the admin navigated away.
      if (!isSameSession()) return;
      handleChat(updated);
    } catch {
      if (!isSameSession()) return;
      setChatErr("Could not update moderation status.");
    }
  };

  const handleAsk = async (promptText?: string) => {
    const q = (promptText ?? question).trim();
    if (!token || q.length < 3 || askBusy) return;
    const reqMatchId = matchId;
    const reqEpoch = matchEpochRef.current;
    const askSeq = (auxSeqRef.current.ask += 1);
    const isSameSession = () =>
      reqMatchId === activeMatchIdRef.current && reqEpoch === matchEpochRef.current;
    const isCurrentAsk = () =>
      isSameSession() && askSeq === auxSeqRef.current.ask;
    setAskBusy(true);
    setQuestion("");
    try {
      const res = await askMatchQuestion(token, reqMatchId, q);
      if (!isSameSession()) return;
      setQaHistory((prev) => [...prev, { q, a: res.answer }]);
    } catch (err: unknown) {
      if (!isSameSession()) return;
      const msg = err instanceof ApiError ? err.message : "AI assistant unavailable.";
      setQaHistory((prev) => [...prev, { q, a: msg, isError: true }]);
    } finally {
      if (isCurrentAsk()) {
        setAskBusy(false);
      }
    }
  };

  if (loading) {
    return (
      <main className="mx-auto max-w-7xl px-4 py-12 sm:px-6">
        <div className="glass-panel rounded-3xl p-8 text-sm text-kb-blue-soft">
          Loading match centre &amp; persisted ball history...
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
              : "border-rose-500/30 text-rose-200"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            {isRecovering && <RefreshCw className="h-4 w-4 animate-spin" aria-hidden="true" />}
            {isRecovering
              ? `Reconnecting to match centre${recovery.attempt > 0 ? ` (attempt ${recovery.attempt}/${recovery.maxAttempts})` : "..."}`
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
        <Link to="/" className="inline-flex items-center gap-1.5 text-xs text-kb-blue-soft hover:text-white">
          <ArrowLeft className="h-3.5 w-3.5" /> Back to matches
        </Link>
      </main>
    );
  }

  const activeInningsObj = match.innings.find((i) => i.innings_number === match.current_innings);
  const viewedInningsObj =
    match.innings.find((i) => i.innings_number === selectedInnings) ?? activeInningsObj;
  const { batters, bowlers } = summarizePlayers(balls, viewedInningsObj?.innings_number ?? 1);
  const orderedBalls =
    commentaryOrder === "chronological" ? balls : [...balls].reverse();
  const commentaryCounts = balls.reduce(
    (acc, ball) => {
      const st = commentaryBySeq[ball.sequence_number]?.status;
      if (st === "completed") acc.completed += 1;
      else if (st === "pending") acc.pending += 1;
      else if (st === "failed") acc.failed += 1;
      return acc;
    },
    { completed: 0, pending: 0, failed: 0 },
  );
  const tabLabels: Record<TabId, string> = {
    feed: "Live Feed",
    scorecard: "Scorecard",
    analytics: "Analytics",
    predictions: "Predictions",
    leaderboard: "Leaderboard",
  };

  return (
    <main className="mx-auto w-full max-w-7xl space-y-6 px-4 py-6 sm:px-6 sm:py-8">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Link
          to="/"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft hover:text-white"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          All Matches
        </Link>
        <div className="flex items-center gap-2">
          {token ? (
            <>
              <span
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11px] font-semibold ${
                  socketStatus === "live"
                    ? "border-emerald-400/35 bg-emerald-500/15 text-emerald-300"
                    : socketStatus === "offline"
                      ? "border-rose-400/35 bg-rose-500/15 text-rose-200"
                      : "border-amber-400/35 bg-amber-500/15 text-amber-200"
                }`}
              >
                {socketStatus === "live" ? (
                  <Wifi className="h-3.5 w-3.5" aria-hidden="true" />
                ) : (
                  <WifiOff className="h-3.5 w-3.5" aria-hidden="true" />
                )}
                {socketStatus === "live"
                  ? `Live · seq #${maxSeq}`
                  : socketStatus === "reconnecting"
                    ? `Reconnecting${reconnectAttemptCount > 0 ? ` (${reconnectAttemptCount}/${maxReconnectAttempts})` : "..."}`
                    : socketStatus === "connecting"
                      ? "Connecting..."
                      : "Offline"}
              </span>
              {socketStatus !== "live" && (
                <button
                  type="button"
                  onClick={reconnectNow}
                  className="inline-flex items-center gap-1 rounded-full border border-kb-blue-soft/25 bg-kb-surface/80 px-2.5 py-1 text-[11px] text-kb-blue-soft hover:text-white cursor-pointer"
                >
                  <RefreshCw className="h-3 w-3" aria-hidden="true" /> Retry
                </button>
              )}
            </>
          ) : (
            <>
              <span className="inline-flex items-center gap-1.5 rounded-full border border-kb-blue-soft/25 bg-kb-surface/80 px-3 py-1 text-[11px] font-semibold text-slate-300">
                Read-only
              </span>
              <button
                type="button"
                onClick={() => void loadMatchCentre(undefined, true)}
                className="inline-flex items-center gap-1 rounded-full border border-kb-blue-soft/25 bg-kb-surface/80 px-2.5 py-1 text-[11px] text-kb-blue-soft hover:text-white cursor-pointer"
              >
                <RefreshCw className="h-3 w-3" aria-hidden="true" /> Refresh
              </button>
            </>
          )}
        </div>
      </div>

      {socketDelayed && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber-400/30 bg-amber-500/10 px-4 py-2 text-xs text-amber-100">
          <span>
            {socketStatus === "offline"
              ? "Live updates are delayed — WebSocket disconnected. Click Retry to resume from the latest ball."
              : "Reconnecting to live stream — updates may be slightly delayed. Missed balls will sync automatically."}
          </span>
          <button
            type="button"
            onClick={reconnectNow}
            className="font-semibold underline hover:text-white cursor-pointer"
          >
            Reconnect now
          </button>
        </div>
      )}

      {/* Hero Scoreboard */}
      <section className="glass-panel relative overflow-hidden rounded-3xl p-6 sm:p-8">
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -top-24 right-0 h-56 w-56 rounded-full bg-kb-purple/20 blur-3xl"
        />
        <div className="relative z-10 flex flex-col gap-5 md:flex-row md:items-center md:justify-between">
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <BrandLogo variant="mark" size="sm" showWordmark={false} />
              <p className="text-xs font-medium text-kb-blue-soft">
                {match.competition_name} &middot; {match.venue}
              </p>
              {formatMatchDateTimeIst(match.scheduled_at) && (
                <span className="text-xs text-slate-400">
                  &middot; {formatMatchDateTimeIst(match.scheduled_at)}
                </span>
              )}
            </div>
            <h1 className="text-2xl font-bold tracking-tight text-white sm:text-3xl">
              {match.home_team.name}{" "}
              <span className="font-normal text-slate-400">vs</span> {match.away_team.name}
            </h1>
            {activeInningsObj && (
              <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-300">
                <span>
                  Striker:{" "}
                  <strong className="text-white">{activeInningsObj.striker ?? "N/A"}</strong>
                </span>
                <span>
                  Non-striker:{" "}
                  <strong className="text-white">{activeInningsObj.non_striker ?? "N/A"}</strong>
                </span>
                <span>
                  Bowler:{" "}
                  <strong className="text-white">{activeInningsObj.bowler ?? "N/A"}</strong>
                </span>
              </div>
            )}
          </div>

          <div className="text-left tabular-nums md:text-right">
            <div className="text-4xl font-extrabold tracking-tight text-white sm:text-5xl">
              {match.score}/{match.wickets}
            </div>
            <div className="mt-1 text-sm font-medium text-kb-blue-soft">
              {match.overs} / {match.overs_limit} ov &middot; CRR {match.run_rate.toFixed(2)} &middot;
              Extras {match.extras}
            </div>
            {activeInningsObj?.target_runs && (
              <div className="mt-1 text-xs font-semibold text-emerald-300">
                Target: {activeInningsObj.target_runs} runs
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Main Layout */}
      <div className="grid gap-6 lg:grid-cols-12">
        <section className="space-y-4 lg:col-span-8">
          <div className="flex flex-wrap gap-2" role="tablist" aria-label="Match views">
            {TAB_ORDER.map((id, idx) => (
              <button
                key={id}
                ref={(el) => {
                  tabRefs.current[id] = el;
                }}
                id={`tab-${id}`}
                type="button"
                role="tab"
                tabIndex={activeTab === id ? 0 : -1}
                aria-selected={activeTab === id}
                aria-controls={`panel-${id}`}
                onClick={() => setActiveTab(id)}
                onKeyDown={(e) => handleTabKeyDown(e, idx)}
                className={`rounded-xl px-4 py-2 text-xs font-semibold transition cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-kb-purple ${
                  activeTab === id
                    ? "bg-gradient-to-r from-kb-purple to-kb-blue text-white shadow-lg shadow-kb-purple/20"
                    : "border border-kb-blue-soft/15 bg-kb-surface/65 text-slate-300 hover:text-white"
                }`}
              >
                {tabLabels[id]}
              </button>
            ))}
          </div>

          {activeTab === "feed" && (
            <div
              id="panel-feed"
              role="tabpanel"
              aria-labelledby="tab-feed"
              className="glass-panel space-y-4 rounded-3xl p-5 sm:p-6"
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="space-y-0.5">
                  <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
                    <Sparkles className="h-4 w-4 text-kb-purple" aria-hidden="true" />
                    Live AI Commentary
                  </h2>
                  <p className="text-[11px] text-slate-400 tabular-nums">
                    {balls.length} deliver{balls.length === 1 ? "y" : "ies"}
                    {commentaryCounts.completed > 0
                      ? ` · ${commentaryCounts.completed} AI ready`
                      : ""}
                    {commentaryCounts.pending > 0
                      ? ` · ${commentaryCounts.pending} generating`
                      : ""}
                    {commentaryCounts.failed > 0
                      ? ` · ${commentaryCounts.failed} unavailable`
                      : ""}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setCommentaryOrder("latest")}
                    className={`rounded-lg px-2.5 py-1 text-[11px] font-semibold cursor-pointer ${
                      commentaryOrder === "latest"
                        ? "border border-kb-purple/60 bg-kb-purple/25 text-white"
                        : "border border-kb-blue-soft/15 bg-kb-bg/60 text-slate-400 hover:text-white"
                    }`}
                  >
                    Latest first
                  </button>
                  <button
                    type="button"
                    onClick={() => setCommentaryOrder("chronological")}
                    className={`rounded-lg px-2.5 py-1 text-[11px] font-semibold cursor-pointer ${
                      commentaryOrder === "chronological"
                        ? "border border-kb-purple/60 bg-kb-purple/25 text-white"
                        : "border border-kb-blue-soft/15 bg-kb-bg/60 text-slate-400 hover:text-white"
                    }`}
                  >
                    Chronological
                  </button>
                  <button
                    type="button"
                    onClick={() => void refreshCommentary()}
                    disabled={commentaryLoading}
                    className="inline-flex items-center gap-1 rounded-lg border border-kb-blue-soft/20 bg-kb-bg/60 px-2.5 py-1 text-[11px] text-kb-blue-soft hover:text-white disabled:opacity-50 cursor-pointer"
                  >
                    <RefreshCw
                      className={`h-3 w-3 ${commentaryLoading ? "animate-spin" : ""}`}
                      aria-hidden="true"
                    />
                    Refresh
                  </button>
                </div>
              </div>

              {commentaryError && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber-400/30 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-100">
                  <span>{commentaryError}</span>
                  <button
                    type="button"
                    onClick={() => void refreshCommentary()}
                    className="font-semibold underline hover:text-white cursor-pointer"
                  >
                    Retry commentary
                  </button>
                </div>
              )}

              {commentaryLoading && balls.length === 0 ? (
                <p className="py-8 text-center text-sm text-kb-blue-soft">
                  Loading commentary history...
                </p>
              ) : orderedBalls.length === 0 ? (
                <p className="py-8 text-center text-sm text-slate-400">
                  No persisted deliveries yet. AI commentary appears automatically after each
                  verified delivery.
                </p>
              ) : (
                <ul className="max-h-[34rem] space-y-2.5 overflow-y-auto pr-1">
                  {orderedBalls.map((ball) => {
                    const chip = outcomeChip(ball);
                    const comm = commentaryBySeq[ball.sequence_number];
                    return (
                      <li
                        key={ball.id}
                        className="rounded-2xl border border-kb-blue-soft/12 bg-kb-bg/65 p-3.5"
                      >
                        <div className="flex items-start justify-between gap-3">
                          <div className="flex items-start gap-3">
                            <span
                              className={`inline-flex min-w-10 shrink-0 items-center justify-center rounded-xl border px-2 py-1.5 text-xs font-bold tabular-nums ${chip.className}`}
                            >
                              {chip.label}
                            </span>
                            <div className="space-y-1">
                              <p className="text-xs font-semibold text-white">
                                Over {ball.over_number}.{ball.ball_in_over}{" "}
                                <span className="font-normal text-slate-400">
                                  · Inn {ball.innings_number} · seq #{ball.sequence_number}
                                </span>
                              </p>
                              <p className="text-xs text-slate-300">
                                {formatDeliverySummary(ball)}
                              </p>
                              {comm?.status === "completed" && comm.text && (
                                <p className="flex flex-wrap items-center gap-1.5 pt-0.5 text-xs text-kb-blue-soft">
                                  <span className="inline-flex items-center gap-1 rounded-full border border-kb-purple/40 bg-kb-purple/15 px-1.5 py-0.5 text-[10px] font-semibold text-kb-blue-soft">
                                    <Sparkles
                                      className="h-2.5 w-2.5 text-kb-purple"
                                      aria-hidden="true"
                                    />
                                    AI
                                  </span>
                                  <span>{comm.text}</span>
                                </p>
                              )}
                              {comm?.status === "pending" && (
                                <p className="pt-0.5 text-[11px] italic text-slate-400">
                                  Generating AI commentary...
                                </p>
                              )}
                              {comm?.status === "failed" && (
                                <p className="pt-0.5 text-[11px] text-amber-300/90">
                                  {comm.errorCategory === "unavailable"
                                    ? "AI commentary unavailable (provider not configured or unreachable)."
                                    : "AI commentary unavailable for this delivery."}
                                </p>
                              )}
                              {!comm && !commentaryLoading && (
                                <p className="pt-0.5 text-[11px] text-slate-500">
                                  AI commentary not generated for this delivery yet.
                                </p>
                              )}
                            </div>
                          </div>
                          {ball.is_simulated && (
                            <span className="shrink-0 rounded-full border border-kb-purple/30 bg-kb-purple/10 px-2 py-0.5 text-[10px] font-medium text-kb-blue-soft">
                              DEMO
                            </span>
                          )}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          )}

          {activeTab === "scorecard" && (
            <div
              id="panel-scorecard"
              role="tabpanel"
              aria-labelledby="tab-scorecard"
              className="glass-panel space-y-5 rounded-3xl p-5 sm:p-6"
            >
              <div className="flex flex-wrap gap-2">
                {match.innings.map((inn) => (
                  <button
                    key={inn.id}
                    type="button"
                    onClick={() => setSelectedInnings(inn.innings_number)}
                    className={`rounded-lg px-3 py-1.5 text-xs font-medium cursor-pointer ${
                      selectedInnings === inn.innings_number
                        ? "border border-kb-purple/50 bg-kb-purple/20 text-white"
                        : "border border-kb-blue-soft/15 bg-kb-bg/60 text-slate-400"
                    }`}
                  >
                    Innings {inn.innings_number}: {inn.batting_team.short_name}
                  </button>
                ))}
              </div>

              {viewedInningsObj && (
                <>
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 tabular-nums">
                    <div className="rounded-2xl border border-kb-blue-soft/12 bg-kb-bg/60 p-3">
                      <p className="text-[10px] uppercase tracking-wider text-slate-400">Score</p>
                      <p className="mt-1 text-lg font-bold text-white">
                        {viewedInningsObj.scorecard.total_runs}/{viewedInningsObj.scorecard.wickets}
                      </p>
                    </div>
                    <div className="rounded-2xl border border-kb-blue-soft/12 bg-kb-bg/60 p-3">
                      <p className="text-[10px] uppercase tracking-wider text-slate-400">Overs</p>
                      <p className="mt-1 text-lg font-bold text-white">
                        {viewedInningsObj.scorecard.overs}
                      </p>
                    </div>
                    <div className="rounded-2xl border border-kb-blue-soft/12 bg-kb-bg/60 p-3">
                      <p className="text-[10px] uppercase tracking-wider text-slate-400">Run Rate</p>
                      <p className="mt-1 text-lg font-bold text-white">
                        {viewedInningsObj.scorecard.run_rate.toFixed(2)}
                      </p>
                    </div>
                    <div className="rounded-2xl border border-kb-blue-soft/12 bg-kb-bg/60 p-3">
                      <p className="text-[10px] uppercase tracking-wider text-slate-400">Extras</p>
                      <p className="mt-1 text-lg font-bold text-white">
                        {viewedInningsObj.scorecard.extras}
                      </p>
                    </div>
                  </div>

                  <p className="text-[11px] text-slate-400 tabular-nums">
                    Extras breakdown: WD {viewedInningsObj.scorecard.extras_breakdown.wide}, NB{" "}
                    {viewedInningsObj.scorecard.extras_breakdown.no_ball}, B{" "}
                    {viewedInningsObj.scorecard.extras_breakdown.bye}, LB{" "}
                    {viewedInningsObj.scorecard.extras_breakdown.leg_bye}, P{" "}
                    {viewedInningsObj.scorecard.extras_breakdown.penalty}
                  </p>

                  <div className="grid gap-5 md:grid-cols-2">
                    <div>
                      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-kb-blue-soft">
                        Batting
                      </h3>
                      {batters.length === 0 ? (
                        <p className="text-xs text-slate-400">No player batting data yet.</p>
                      ) : (
                        <table className="w-full text-xs tabular-nums">
                          <thead className="border-b border-kb-blue-soft/15 text-slate-400">
                            <tr>
                              <th className="py-1.5 text-left">Batter</th>
                              <th className="py-1.5 text-right">R</th>
                              <th className="py-1.5 text-right">B</th>
                              <th className="py-1.5 text-right">4s/6s</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-kb-blue-soft/10 text-slate-200">
                            {batters.map(([name, st]) => (
                              <tr key={name}>
                                <td className="py-2 font-medium text-white">{name}</td>
                                <td className="py-2 text-right font-bold">{st.runs}</td>
                                <td className="py-2 text-right">{st.balls}</td>
                                <td className="py-2 text-right">
                                  {st.fours}/{st.sixes}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      )}
                    </div>

                    <div>
                      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-kb-blue-soft">
                        Bowling
                      </h3>
                      {bowlers.length === 0 ? (
                        <p className="text-xs text-slate-400">No player bowling data yet.</p>
                      ) : (
                        <table className="w-full text-xs tabular-nums">
                          <thead className="border-b border-kb-blue-soft/15 text-slate-400">
                            <tr>
                              <th className="py-1.5 text-left">Bowler</th>
                              <th className="py-1.5 text-right">O</th>
                              <th className="py-1.5 text-right">R</th>
                              <th className="py-1.5 text-right">W</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-kb-blue-soft/10 text-slate-200">
                            {bowlers.map(([name, st]) => (
                              <tr key={name}>
                                <td className="py-2 font-medium text-white">{name}</td>
                                <td className="py-2 text-right">
                                  {Math.floor(st.legal / 6)}.{st.legal % 6}
                                </td>
                                <td className="py-2 text-right">{st.runs}</td>
                                <td className="py-2 text-right font-bold">{st.wickets}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      )}
                    </div>
                  </div>
                  <InningsSummaryCard
                    matchId={match.id}
                    inningsNumber={viewedInningsObj.innings_number}
                    token={token}
                  />
                </>
              )}
            </div>
          )}

          {activeTab === "analytics" && (
            <div
              id="panel-analytics"
              role="tabpanel"
              aria-labelledby="tab-analytics"
            >
              <CricketAnalytics analytics={analytics} loading={analyticsLoading} />
            </div>
          )}

          {activeTab === "predictions" && (
            <div
              id="panel-predictions"
              role="tabpanel"
              aria-labelledby="tab-predictions"
              className="glass-panel space-y-5 rounded-3xl p-5 sm:p-6"
            >
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
                    <Target className="h-4 w-4 text-kb-purple" aria-hidden="true" />
                    Predict Next Over Bucket
                  </h2>
                  <p className="mt-1 text-xs text-slate-400">
                    Exact bucket = 10 pts &middot; Adjacent bucket = 3 pts &middot; Non-adjacent = 0 pts.
                    Incomplete innings-ending overs are voided.
                  </p>
                </div>
                {predictionsData?.open_over !== null && predictionsData?.open_over !== undefined && (
                  <span className="shrink-0 rounded-full border border-kb-purple/40 bg-kb-purple/15 px-3 py-1 text-xs font-semibold text-kb-blue-soft">
                    Open: Inn {predictionsData.current_innings}, Over {predictionsData.open_over}
                  </span>
                )}
              </div>

              {token ? (
                <form onSubmit={handleSubmitPrediction} className="space-y-3">
                  <fieldset className="flex flex-wrap gap-2">
                    <legend className="sr-only">Choose run bucket</legend>
                    {BUCKETS.map((bucket) => (
                      <button
                        key={bucket}
                        type="button"
                        disabled={predictionsData?.open_over === null}
                        onClick={() => setSelectedBucket(bucket)}
                        aria-pressed={selectedBucket === bucket}
                        className={`rounded-xl border px-4 py-2 text-xs font-semibold transition cursor-pointer disabled:opacity-50 ${
                          selectedBucket === bucket
                            ? "border-kb-purple bg-kb-purple/30 text-white shadow-sm shadow-kb-purple/30"
                            : "border-kb-blue-soft/20 bg-kb-bg/65 text-slate-300 hover:border-kb-blue-soft/45"
                        }`}
                      >
                        {bucket} runs
                      </button>
                    ))}
                  </fieldset>
                  <button
                    type="submit"
                    disabled={predBusy || predictionsData?.open_over === null}
                    className="rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue px-4 py-2 text-xs font-semibold text-white shadow-lg shadow-kb-purple/25 disabled:opacity-50 cursor-pointer"
                  >
                    {predBusy ? "Locking..." : `Lock ${selectedBucket} Prediction`}
                  </button>
                </form>
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-kb-blue-soft/20 bg-kb-bg/55 px-4 py-3 text-xs text-slate-300">
                  <span>Sign in to lock over predictions and climb the leaderboard.</span>
                  <Link
                    to={`/login?redirect=${encodeURIComponent(`/matches/${matchId}`)}`}
                    className="rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue px-3 py-1.5 font-semibold text-white hover:opacity-95"
                  >
                    Sign In
                  </Link>
                </div>
              )}

              {predMsg && (
                <p className="rounded-xl border border-emerald-500/35 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
                  {predMsg}
                </p>
              )}
              {predErr && (
                <p
                  role="alert"
                  className="rounded-xl border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
                >
                  {predErr}
                </p>
              )}

              <div className="space-y-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Your Predictions
                </h3>
                {!token ? (
                  <p className="text-xs text-slate-400">Sign in to view your predictions.</p>
                ) : !predictionsData || predictionsData.predictions.length === 0 ? (
                  <p className="text-xs text-slate-400">No predictions submitted yet.</p>
                ) : (
                  <ul className="space-y-2 tabular-nums">
                    {predictionsData.predictions.map((p) => (
                      <li
                        key={p.id}
                        className="flex items-center justify-between rounded-xl border border-kb-blue-soft/12 bg-kb-bg/60 px-3.5 py-2.5 text-xs"
                      >
                        <span className="text-slate-200">
                          Inn {p.innings} &middot; Over {p.over} — Picked{" "}
                          <strong className="text-white">{p.bucket}</strong>
                        </span>
                        <span className="flex items-center gap-2">
                          {p.status === "scored" ? (
                            <span className="rounded-full border border-emerald-400/35 bg-emerald-500/15 px-2.5 py-0.5 font-semibold text-emerald-300">
                              {p.actual_runs} runs ({p.actual_bucket}) &middot; +{p.points_awarded}{" "}
                              pts
                            </span>
                          ) : (
                            <span className="rounded-full border border-kb-blue-soft/25 bg-kb-surface px-2.5 py-0.5 text-kb-blue-soft">
                              {p.status}
                            </span>
                          )}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          )}

          {activeTab === "leaderboard" && (
            <div
              id="panel-leaderboard"
              role="tabpanel"
              aria-labelledby="tab-leaderboard"
              className="glass-panel space-y-4 rounded-3xl p-5 sm:p-6"
            >
              <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
                <Trophy className="h-4 w-4 text-kb-blue-soft" aria-hidden="true" />
                Match Leaderboard
              </h2>
              {leaderboard.length === 0 ? (
                <p className="py-6 text-center text-xs text-slate-400">
                  No scored predictions for this match yet.
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[460px] text-left text-xs tabular-nums">
                    <thead className="border-b border-kb-blue-soft/15 text-[11px] uppercase tracking-wider text-slate-400">
                      <tr>
                        <th className="py-2 pr-3">Rank</th>
                        <th className="py-2 pr-3">Fan</th>
                        <th className="py-2 pr-3 text-right">Exact (10)</th>
                        <th className="py-2 pr-3 text-right">Adjacent (3)</th>
                        <th className="py-2 pr-3 text-right">Scored</th>
                        <th className="py-2 text-right">Points</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-kb-blue-soft/10">
                      {leaderboard.map((entry) => (
                        <tr key={entry.user_id} className="hover:bg-kb-surface/40">
                          <td className="py-2.5 pr-3 font-bold text-kb-blue-soft">#{entry.rank}</td>
                          <td className="py-2.5 pr-3 font-medium text-white">{entry.user_name}</td>
                          <td className="py-2.5 pr-3 text-right text-emerald-300">
                            {entry.exact_hits}
                          </td>
                          <td className="py-2.5 pr-3 text-right text-amber-200">
                            {entry.adjacent_hits ?? 0}
                          </td>
                          <td className="py-2.5 pr-3 text-right text-slate-300">
                            {entry.scored_predictions}
                          </td>
                          <td className="py-2.5 text-right font-bold text-white">
                            {entry.total_points}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </section>

        {/* Right rail: Fan Chat & Ask the Match AI */}
        <aside className="flex flex-col lg:col-span-4">
          <div className="glass-panel flex h-[38rem] flex-col overflow-hidden rounded-3xl">
            <div className="flex border-b border-kb-blue-soft/15">
              <button
                type="button"
                onClick={() => setRailTab("chat")}
                className={`flex flex-1 items-center justify-center gap-1.5 py-3 text-xs font-semibold transition cursor-pointer ${
                  railTab === "chat"
                    ? "border-b-2 border-kb-purple bg-kb-purple/10 text-white"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                <MessageSquare className="h-3.5 w-3.5" aria-hidden="true" />
                Fan Chat
              </button>
              <button
                type="button"
                onClick={() => setRailTab("ask")}
                className={`flex flex-1 items-center justify-center gap-1.5 py-3 text-xs font-semibold transition cursor-pointer ${
                  railTab === "ask"
                    ? "border-b-2 border-kb-blue bg-kb-blue/10 text-white"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                Ask the Match AI
              </button>
            </div>

            {railTab === "chat" ? (
              <div className="flex min-h-0 flex-1 flex-col">
                <div className="flex items-center justify-between gap-2 border-b border-kb-blue-soft/10 px-4 py-2 text-[11px]">
                  <span className="font-semibold text-slate-200">Live Match Chat</span>
                  <div className="flex items-center gap-2">
                    {token ? (
                      <span
                        className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                          socketStatus === "live"
                            ? "border-emerald-400/35 bg-emerald-500/15 text-emerald-300"
                            : socketStatus === "offline"
                              ? "border-rose-400/35 bg-rose-500/15 text-rose-200"
                              : "border-amber-400/35 bg-amber-500/15 text-amber-200"
                        }`}
                      >
                        {socketStatus === "live"
                          ? "Live"
                          : socketStatus === "reconnecting"
                            ? "Reconnecting..."
                            : socketStatus === "connecting"
                              ? "Connecting..."
                              : "Offline"}
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 rounded-full border border-kb-blue-soft/20 bg-kb-surface/70 px-2 py-0.5 text-[10px] font-semibold text-slate-300">
                        Read-only
                      </span>
                    )}
                    <button
                      type="button"
                      onClick={() => void refreshChat()}
                      disabled={chatLoading}
                      aria-label="Refresh chat messages"
                      className="rounded-lg border border-kb-blue-soft/20 p-1 text-kb-blue-soft hover:text-white disabled:opacity-50 cursor-pointer"
                    >
                      <RefreshCw
                        className={`h-3 w-3 ${chatLoading ? "animate-spin" : ""}`}
                        aria-hidden="true"
                      />
                    </button>
                  </div>
                </div>
                <div className="flex-1 space-y-2.5 overflow-y-auto p-4">
                  {chatCatchupNotice && (
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-kb-blue-soft/25 bg-kb-surface/70 px-3 py-2 text-[11px] text-kb-blue-soft">
                      <span>{chatCatchupNotice}</span>
                      <button
                        type="button"
                        onClick={() => void refreshChat()}
                        className="font-semibold underline hover:text-white cursor-pointer"
                      >
                        Refresh
                      </button>
                    </div>
                  )}
                  {chatHasMoreOlder && chatOldestSeq !== null && (
                    <div className="flex justify-center pb-1">
                      <button
                        type="button"
                        disabled={chatLoadingOlder}
                        onClick={() => void handleLoadOlderChat()}
                        className="inline-flex items-center gap-1.5 rounded-full border border-kb-blue-soft/25 bg-kb-surface/70 px-3 py-1 text-[11px] font-medium text-kb-blue-soft hover:text-white disabled:opacity-50 cursor-pointer"
                      >
                        {chatLoadingOlder && (
                          <RefreshCw className="h-3 w-3 animate-spin" aria-hidden="true" />
                        )}
                        {chatLoadingOlder ? "Loading older messages..." : "Load older messages"}
                      </button>
                    </div>
                  )}
                  {chatLoadError && (
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-400/30 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-100">
                      <span>{chatLoadError}</span>
                      <button
                        type="button"
                        onClick={() => void refreshChat()}
                        className="font-semibold underline hover:text-white cursor-pointer"
                      >
                        Retry
                      </button>
                    </div>
                  )}
                  {chatLoading && chatTimeline.length === 0 ? (
                    <p className="py-10 text-center text-xs text-kb-blue-soft">
                      Loading live match chat...
                    </p>
                  ) : chatTimeline.length === 0 ? (
                    <p className="py-10 text-center text-xs text-slate-400">
                      No chat messages yet. Say hello to start the live match conversation!
                    </p>
                  ) : (
                    chatTimeline.map((entry) => {
                      if (entry.entryType === "ball_event") {
                        return (
                          <ChatEventCard
                            key={entry.key}
                            ball={entry.ball}
                            event={entry.event}
                            scoreAfterBall={entry.scoreAfterBall}
                          />
                        );
                      }
                      const msg = entry.message;
                      const sentTime = formatMatchTimeIst(msg.created_at);
                      return (
                        <div
                          key={entry.key}
                          className={`rounded-2xl border p-3 text-xs ${
                            msg.moderation_status !== "approved"
                              ? "border-rose-500/30 bg-rose-500/10 opacity-80"
                              : "border-kb-blue-soft/12 bg-kb-bg/65"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="min-w-0 truncate font-semibold text-kb-blue-soft">
                              {msg.user_name}
                              {msg.user_role === "admin" && (
                                <span className="ml-1.5 rounded bg-kb-purple/30 px-1.5 py-0.5 text-[9px] text-white">
                                  ADMIN
                                </span>
                              )}
                            </span>
                            <div className="flex shrink-0 items-center gap-2">
                              {sentTime && (
                                <time
                                  dateTime={msg.created_at}
                                  className="text-[10px] text-slate-500 tabular-nums"
                                >
                                  {sentTime}
                                </time>
                              )}
                              {user?.role === "admin" && msg.moderation_status === "approved" && (
                                <button
                                  type="button"
                                  aria-label="Remove message"
                                  onClick={() => void handleModerate(msg.id, "removed")}
                                  className="text-slate-400 hover:text-rose-300 cursor-pointer"
                                >
                                  <Trash2 className="h-3.5 w-3.5" />
                                </button>
                              )}
                            </div>
                          </div>
                          <p className="mt-1 break-words text-slate-100">{msg.body}</p>
                          {msg.moderation_status !== "approved" && (
                            <p className="mt-1 text-[10px] text-rose-300">
                              {msg.moderation_status}: {msg.moderation_reason ?? "Moderation"}
                            </p>
                          )}
                        </div>
                      );
                    })
                  )}
                  <div ref={chatEndRef} />
                </div>
                {token ? (
                  <form
                    onSubmit={handleSendChat}
                    aria-busy={chatBusy}
                    className="space-y-2 border-t border-kb-blue-soft/15 p-3.5"
                  >
                    {chatNotice && (
                      <p
                        role="status"
                        className="rounded-xl border border-amber-400/30 bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-200"
                      >
                        {chatNotice}
                      </p>
                    )}
                    {chatErr && (
                      <p
                        role="alert"
                        className={`rounded-xl border px-2.5 py-1.5 text-[11px] ${
                          chatErrTone === "rate_limit"
                            ? "border-amber-400/35 bg-amber-500/10 text-amber-200"
                            : "border-rose-500/35 bg-rose-500/10 text-rose-200"
                        }`}
                      >
                        {chatErr}
                      </p>
                    )}
                    <div className="flex gap-2">
                      <label htmlFor="live-chat-input" className="sr-only">
                        Send a live match chat message
                      </label>
                      <input
                        id="live-chat-input"
                        type="text"
                        maxLength={400}
                        disabled={chatBusy}
                        value={chatInput}
                        onChange={(e) => setChatInput(e.target.value)}
                        placeholder="Cheer your team..."
                        className="glass-input min-w-0 flex-1 rounded-xl px-3 py-2 text-xs disabled:opacity-60"
                      />
                      <button
                        type="submit"
                        disabled={chatBusy || !chatInput.trim()}
                        aria-label={chatBusy ? "Sending message" : "Send message"}
                        className="inline-flex items-center justify-center gap-1 rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue px-3 py-2 text-xs font-semibold text-white disabled:opacity-50 cursor-pointer"
                      >
                        {chatBusy ? (
                          <RefreshCw className="h-4 w-4 animate-spin" aria-hidden="true" />
                        ) : (
                          <Send className="h-4 w-4" aria-hidden="true" />
                        )}
                      </button>
                    </div>
                    <div className="flex items-center justify-between text-[10px] text-slate-500 tabular-nums">
                      <span>Max 5 messages / 10s · AI moderated</span>
                      <span>{chatInput.length}/400</span>
                    </div>
                  </form>
                ) : (
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-kb-blue-soft/15 p-3.5 text-[11px] text-slate-300">
                    <span>Sign in to send chat messages.</span>
                    <div className="flex shrink-0 items-center gap-1.5">
                      <Link
                        to={`/login?redirect=${encodeURIComponent(`/matches/${matchId}`)}`}
                        className="rounded-lg bg-gradient-to-r from-kb-purple to-kb-blue px-2.5 py-1 font-semibold text-white hover:opacity-95"
                      >
                        Sign In
                      </Link>
                      <Link
                        to={`/signup?redirect=${encodeURIComponent(`/matches/${matchId}`)}`}
                        className="rounded-lg border border-kb-blue-soft/25 px-2.5 py-1 font-semibold text-kb-blue-soft hover:text-white"
                      >
                        Sign Up
                      </Link>
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <div className="flex min-h-0 flex-1 flex-col">
                <div className="flex-1 space-y-3 overflow-y-auto p-4">
                  <div className="flex flex-wrap gap-1.5">
                    {[
                      "What is the current score?",
                      "Who scored the most runs?",
                      "How many extras so far?",
                    ].map((prompt) => (
                      <button
                        key={prompt}
                        type="button"
                        onClick={() => void handleAsk(prompt)}
                        className="rounded-full border border-kb-blue-soft/20 bg-kb-surface/70 px-2.5 py-1 text-[10px] text-kb-blue-soft hover:border-kb-purple hover:text-white cursor-pointer"
                      >
                        {prompt}
                      </button>
                    ))}
                  </div>
                  {qaHistory.length === 0 ? (
                    <p className="py-8 text-center text-xs text-slate-400">
                      Answers are grounded exclusively in verified PostgreSQL match data.
                    </p>
                  ) : (
                    qaHistory.map((item, idx) => (
                      <div key={idx} className="space-y-1.5 text-xs">
                        <div className="ml-6 rounded-2xl bg-kb-purple/25 px-3 py-2 text-white">
                          {item.q}
                        </div>
                        <div
                          className={`mr-6 rounded-2xl border px-3 py-2 ${
                            item.isError
                              ? "border-amber-500/35 bg-amber-500/10 text-amber-200"
                              : "border-kb-blue-soft/15 bg-kb-bg/75 text-slate-200"
                          }`}
                        >
                          {item.a}
                        </div>
                      </div>
                    ))
                  )}
                </div>
                {token ? (
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      void handleAsk();
                    }}
                    className="flex gap-2 border-t border-kb-blue-soft/15 p-3.5"
                  >
                    <input
                      type="text"
                      maxLength={500}
                      value={question}
                      onChange={(e) => setQuestion(e.target.value)}
                      placeholder="Ask about this match..."
                      className="glass-input min-w-0 flex-1 rounded-xl px-3 py-2 text-xs"
                    />
                    <button
                      type="submit"
                      disabled={askBusy || question.trim().length < 3}
                      aria-label="Ask AI"
                      className="inline-flex items-center justify-center rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue px-3 py-2 text-white disabled:opacity-50 cursor-pointer"
                    >
                      <Sparkles className="h-4 w-4" aria-hidden="true" />
                    </button>
                  </form>
                ) : (
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-kb-blue-soft/15 p-3.5 text-[11px] text-slate-300">
                    <span>Sign in to ask grounded Match AI questions.</span>
                    <Link
                      to={`/login?redirect=${encodeURIComponent(`/matches/${matchId}`)}`}
                      className="rounded-lg bg-gradient-to-r from-kb-purple to-kb-blue px-2.5 py-1 font-semibold text-white hover:opacity-95"
                    >
                      Sign In
                    </Link>
                  </div>
                )}
              </div>
            )}
          </div>
        </aside>
      </div>
    </main>
  );
}
