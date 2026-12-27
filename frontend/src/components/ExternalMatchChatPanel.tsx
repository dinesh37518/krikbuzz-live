import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { Link } from "react-router-dom";
import { Check, MessageSquare, RefreshCw, Send, Trash2, Wifi, WifiOff } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { useMatchSocket } from "../hooks/useMatchSocket";
import {
  ApiError,
  fetchExternalChatHistoryPage,
  isAbortError,
  moderateExternalChatMessage,
  sendExternalChatMessage,
} from "../services/api";
import type { ChatMessageItem, ExternalMatchUpdateItem } from "../types/api";
import { formatMatchTimeIst } from "../utils/dateTimeIst";

const MAX_CHAT_CATCHUP_BATCHES = 20;
const CHAT_INITIAL_LIMIT = 60;
const CHAT_CATCHUP_LIMIT = 100;
const CHAT_OLDER_LIMIT = 50;
const MAX_REMOVED_CACHE = 500;
const CHAT_UNAVAILABLE_MESSAGE =
  "Live match chat is temporarily unavailable right now. Please check back shortly.";

function isChatServiceUnavailableError(err: unknown): boolean {
  return (
    err instanceof ApiError &&
    err.status === 503 &&
    (/migration\s+0012/i.test(err.message) ||
      /chat is temporarily unavailable|database is unavailable/i.test(err.message))
  );
}

function recordRemovedId(map: Map<string, number>, id: string, modRev: number): void {
  const existing = map.get(id);
  if (existing !== undefined && existing >= modRev) {
    return;
  }
  map.delete(id);
  map.set(id, modRev);
  if (map.size > MAX_REMOVED_CACHE) {
    const oldest = map.keys().next().value;
    if (typeof oldest === "string") {
      map.delete(oldest);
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
  return candidate;
}

function sortMessages(items: ChatMessageItem[]): ChatMessageItem[] {
  return [...items].sort((a, b) => {
    if (typeof a.seq === "number" && typeof b.seq === "number" && a.seq !== b.seq) {
      return a.seq - b.seq;
    }
    const ta = Date.parse(a.created_at) || 0;
    const tb = Date.parse(b.created_at) || 0;
    if (ta !== tb) return ta - tb;
    return a.id.localeCompare(b.id);
  });
}

interface ExternalMatchChatPanelProps {
  matchId: string;
  onMatchUpdate?: (update: ExternalMatchUpdateItem) => void;
  onReconnect?: () => void;
}

export function ExternalMatchChatPanel({
  matchId,
  onMatchUpdate,
  onReconnect,
}: ExternalMatchChatPanelProps) {
  const { token, user, logout } = useAuth();
  const isAdmin = user?.role === "admin";

  const [messages, setMessages] = useState<ChatMessageItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [hasOlder, setHasOlder] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);
  const [chatUnavailable, setChatUnavailable] = useState(false);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [sendFeedback, setSendFeedback] = useState<{
    kind: "error" | "warn" | "ok";
    text: string;
  } | null>(null);

  const activeMatchIdRef = useRef(matchId);
  activeMatchIdRef.current = matchId;
  const matchEpochRef = useRef(0);
  const refreshOwnerRef = useRef(0);
  const olderReqSeqRef = useRef(0);
  const sendingRef = useRef(false);
  const latestSeqRef = useRef<number | null>(null);
  const latestModRevRef = useRef<number | null>(null);
  const oldestSeqRef = useRef<number | null>(null);
  const cursorSupportedRef = useRef(false);
  const approvedModRevRef = useRef<Map<string, number>>(new Map());
  const removedMapRef = useRef<Map<string, number>>(new Map());
  const prevSocketStatusRef = useRef<string>("connecting");
  const lastReconnectNotifyMsRef = useRef<number>(0);
  const onReconnectRef = useRef(onReconnect);
  onReconnectRef.current = onReconnect;
  const catchUpInFlightRef = useRef(false);
  const catchUpPendingRef = useRef(false);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const applyChatDelta = useCallback(
    (
      incoming: ChatMessageItem[],
      removedTombstones: Array<{ id: string; moderation_rev: number }>,
      removedIds: string[],
      replaceAll: boolean,
    ) => {
      const targetMatchId = activeMatchIdRef.current;
      const incomingApproved = incoming.filter((m) => m.match_id === targetMatchId);

      for (const tomb of removedTombstones) {
        recordRemovedId(removedMapRef.current, tomb.id, tomb.moderation_rev);
      }
      for (const rid of removedIds) {
        if (!removedMapRef.current.has(rid)) {
          recordRemovedId(removedMapRef.current, rid, 0);
        }
      }

      if (!isAdmin) {
        for (const msg of incomingApproved) {
          if (msg.moderation_status !== "approved") continue;
          const rev = typeof msg.moderation_rev === "number" ? msg.moderation_rev : 0;
          const prevApproved = approvedModRevRef.current.get(msg.id);
          if (prevApproved === undefined || rev > prevApproved) {
            approvedModRevRef.current.set(msg.id, rev);
          }
          const removedRev = removedMapRef.current.get(msg.id);
          if (removedRev !== undefined && rev > removedRev) {
            removedMapRef.current.delete(msg.id);
          }
        }
      }

      setMessages((prev) => {
        const map = new Map<string, ChatMessageItem>();
        if (!replaceAll) {
          for (const existing of prev) {
            if (existing.match_id !== targetMatchId) continue;
            map.set(existing.id, existing);
          }
        }
        for (const msg of incomingApproved) {
          const existing = map.get(msg.id);
          if (existing) {
            map.set(msg.id, pickPreferredChatMessage(existing, msg));
          } else {
            map.set(msg.id, msg);
          }
        }
        if (!isAdmin) {
          for (const [id, msg] of map.entries()) {
            if (msg.moderation_status !== "approved") {
              map.delete(id);
              continue;
            }
            const removedRev = removedMapRef.current.get(id);
            if (removedRev !== undefined) {
              const msgRev = typeof msg.moderation_rev === "number" ? msg.moderation_rev : 0;
              if (removedRev >= msgRev) {
                map.delete(id);
              }
            }
          }
        }
        return sortMessages(Array.from(map.values()));
      });
    },
    [isAdmin],
  );

  const loadInitialChat = useCallback(
    async (signal?: AbortSignal) => {
      if (!matchId) return;
      const myEpoch = matchEpochRef.current;
      const myOwner = ++refreshOwnerRef.current;
      setLoading(true);
      setChatError(null);
      setChatUnavailable(false);
      try {
        const page = await fetchExternalChatHistoryPage(
          token,
          matchId,
          { limit: CHAT_INITIAL_LIMIT },
          signal,
        );
        if (signal?.aborted || matchEpochRef.current !== myEpoch || activeMatchIdRef.current !== matchId) {
          return;
        }
        cursorSupportedRef.current = Boolean(page.cursor_supported);
        latestSeqRef.current = typeof page.latest_seq === "number" ? page.latest_seq : null;
        latestModRevRef.current =
          typeof page.latest_mod_rev === "number" ? page.latest_mod_rev : null;
        oldestSeqRef.current = typeof page.oldest_seq === "number" ? page.oldest_seq : null;
        setHasOlder(Boolean(page.has_more_messages ?? page.has_more));
        applyChatDelta(page.messages, page.removed_tombstones ?? [], page.removed_message_ids ?? [], true);
        setChatUnavailable(false);
        setChatError(null);
      } catch (err: unknown) {
        if (isAbortError(err) || matchEpochRef.current !== myEpoch) return;
        if (isChatServiceUnavailableError(err) || (err instanceof ApiError && err.status === 503)) {
          setChatUnavailable(true);
          setChatError(CHAT_UNAVAILABLE_MESSAGE);
        } else if (err instanceof ApiError && err.status === 401) {
          setChatError("Your session has expired. Please sign in again to participate in live chat.");
        } else {
          setChatError(
            err instanceof ApiError ? err.message : "Unable to load match chat right now.",
          );
        }
      } finally {
        if (refreshOwnerRef.current === myOwner && matchEpochRef.current === myEpoch) {
          setLoading(false);
        }
      }
    },
    [token, matchId, applyChatDelta],
  );

  const catchUpChat = useCallback(async () => {
    if (!matchId || chatUnavailable) return;
    if (!cursorSupportedRef.current || latestSeqRef.current === null) {
      await loadInitialChat();
      return;
    }
    if (catchUpInFlightRef.current) {
      catchUpPendingRef.current = true;
      return;
    }
    const myEpoch = matchEpochRef.current;
    const myOwner = ++refreshOwnerRef.current;
    catchUpInFlightRef.current = true;
    try {
      do {
        catchUpPendingRef.current = false;
        let curSeq: number = latestSeqRef.current ?? 0;
        let curModRev: number | null = latestModRevRef.current;
        for (let i = 0; i < MAX_CHAT_CATCHUP_BATCHES; i += 1) {
          if (matchEpochRef.current !== myEpoch || activeMatchIdRef.current !== matchId) {
            return;
          }
          const page = await fetchExternalChatHistoryPage(token, matchId, {
            limit: CHAT_CATCHUP_LIMIT,
            after_seq: curSeq,
            after_mod_rev: curModRev,
          });
          if (matchEpochRef.current !== myEpoch || activeMatchIdRef.current !== matchId) {
            return;
          }
          applyChatDelta(
            page.messages,
            page.removed_tombstones ?? [],
            page.removed_message_ids ?? [],
            false,
          );
          const nextSeq = typeof page.latest_seq === "number" ? page.latest_seq : curSeq;
          const nextMod = typeof page.latest_mod_rev === "number" ? page.latest_mod_rev : curModRev;
          const advanced = nextSeq !== curSeq || nextMod !== curModRev;
          curSeq = nextSeq;
          curModRev = nextMod;
          latestSeqRef.current = curSeq;
          latestModRevRef.current = curModRev;
          if (!(page.has_more_messages || page.has_more_mod_changes) || !advanced) {
            break;
          }
        }
        if (matchEpochRef.current === myEpoch && refreshOwnerRef.current === myOwner) {
          setChatError(null);
        }
      } while (
        catchUpPendingRef.current &&
        matchEpochRef.current === myEpoch &&
        activeMatchIdRef.current === matchId
      );
    } catch (err: unknown) {
      if (matchEpochRef.current !== myEpoch || isAbortError(err)) return;
      if (isChatServiceUnavailableError(err)) {
        setChatUnavailable(true);
        setChatError(CHAT_UNAVAILABLE_MESSAGE);
      } else if (err instanceof ApiError && err.status === 401) {
        setChatError("Your session has expired. Please sign in again to participate in live chat.");
      } else if (err instanceof ApiError && err.status === 503) {
        setChatError(CHAT_UNAVAILABLE_MESSAGE);
      }
    } finally {
      if (matchEpochRef.current === myEpoch) {
        catchUpInFlightRef.current = false;
      }
    }
  }, [token, matchId, chatUnavailable, applyChatDelta, loadInitialChat]);

  const handleLoadOlder = useCallback(async () => {
    if (!matchId || oldestSeqRef.current === null || oldestSeqRef.current <= 1 || loadingOlder) {
      return;
    }
    const myEpoch = matchEpochRef.current;
    const reqSeq = ++olderReqSeqRef.current;
    setLoadingOlder(true);
    try {
      const page = await fetchExternalChatHistoryPage(token, matchId, {
        limit: CHAT_OLDER_LIMIT,
        before_seq: oldestSeqRef.current,
      });
      if (
        matchEpochRef.current !== myEpoch ||
        olderReqSeqRef.current !== reqSeq ||
        activeMatchIdRef.current !== matchId
      ) {
        return;
      }
      if (typeof page.oldest_seq === "number") {
        oldestSeqRef.current = page.oldest_seq;
      }
      setHasOlder(Boolean(page.has_more_messages ?? page.has_more));
      applyChatDelta(page.messages, [], [], false);
    } catch {
      // Preserve loaded messages when older history request fails.
    } finally {
      if (matchEpochRef.current === myEpoch && olderReqSeqRef.current === reqSeq) {
        setLoadingOlder(false);
      }
    }
  }, [token, matchId, loadingOlder, applyChatDelta]);

  useEffect(() => {
    matchEpochRef.current += 1;
    refreshOwnerRef.current += 1;
    olderReqSeqRef.current += 1;
    latestSeqRef.current = null;
    latestModRevRef.current = null;
    oldestSeqRef.current = null;
    cursorSupportedRef.current = false;
    approvedModRevRef.current = new Map();
    removedMapRef.current = new Map();
    prevSocketStatusRef.current = "connecting";
    catchUpInFlightRef.current = false;
    catchUpPendingRef.current = false;
    setMessages([]);
    sendingRef.current = false;
    setSending(false);
    setLoadingOlder(false);
    setHasOlder(false);
    setChatError(null);
    setChatUnavailable(false);
    setSendFeedback(null);
    setDraft("");

    if (!matchId) {
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    void loadInitialChat(controller.signal);
    return () => controller.abort();
  }, [matchId, token, loadInitialChat]);

  const handleSocketChat = useCallback(
    (msg: ChatMessageItem) => {
      if (msg.match_id !== activeMatchIdRef.current) return;
      applyChatDelta([msg], [], [], false);
      bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    },
    [applyChatDelta],
  );

  const handleSocketChatRemoved = useCallback(
    (messageId: string, moderationRev?: number) => {
      const rev = typeof moderationRev === "number" ? moderationRev : 0;
      const knownApprovedRev = approvedModRevRef.current.get(messageId);
      if (!isAdmin && knownApprovedRev !== undefined && rev > 0 && rev <= knownApprovedRev) {
        return;
      }
      recordRemovedId(removedMapRef.current, messageId, rev);
      if (isAdmin) {
        void catchUpChat();
        return;
      }
      setMessages((prev) =>
        prev.filter((m) => {
          if (m.id !== messageId) return true;
          const msgRev = typeof m.moderation_rev === "number" ? m.moderation_rev : 0;
          return rev < msgRev;
        }),
      );
    },
    [isAdmin, catchUpChat],
  );

  const handleSocketBallNoop = useCallback(() => {}, []);
  const handleSocketCommentaryNoop = useCallback(() => {}, []);
  const handleSocketPredictionNoop = useCallback(() => {}, []);
  const handleSocketAuthExpired = useCallback(() => {
    void logout();
  }, [logout]);

  const socket = useMatchSocket({
    matchId,
    token,
    enabled: Boolean(token && matchId),
    initialLastSeq: 0,
    onBall: handleSocketBallNoop,
    onCommentary: handleSocketCommentaryNoop,
    onChat: handleSocketChat,
    onChatRemoved: handleSocketChatRemoved,
    onMatchUpdate,
    onPredictionScored: handleSocketPredictionNoop,
    onAuthExpired: handleSocketAuthExpired,
  });

  useEffect(() => {
    const prev = prevSocketStatusRef.current;
    prevSocketStatusRef.current = socket.status;
    if (
      token &&
      socket.status === "live" &&
      (prev === "reconnecting" || prev === "offline")
    ) {
      void catchUpChat();
      const nowMs = Date.now();
      if (nowMs - lastReconnectNotifyMsRef.current >= 2_000) {
        lastReconnectNotifyMsRef.current = nowMs;
        onReconnectRef.current?.();
      }
    }
  }, [socket.status, token, catchUpChat]);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const cleaned = draft.trim();
    if (!token || !cleaned || sending || sendingRef.current || chatUnavailable) return;
    const myEpoch = matchEpochRef.current;
    sendingRef.current = true;
    setSending(true);
    setSendFeedback(null);
    try {
      const saved = await sendExternalChatMessage(token, matchId, cleaned);
      if (matchEpochRef.current !== myEpoch || activeMatchIdRef.current !== matchId) {
        return;
      }
      setDraft("");
      applyChatDelta([saved], [], [], false);
      bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err: unknown) {
      if (matchEpochRef.current !== myEpoch) return;
      if (err instanceof ApiError) {
        if (isChatServiceUnavailableError(err)) {
          setChatUnavailable(true);
          setSendFeedback({ kind: "warn", text: CHAT_UNAVAILABLE_MESSAGE });
        } else if (err.status === 401) {
          setSendFeedback({
            kind: "error",
            text: "Please sign in again to send chat messages.",
          });
        } else if (err.status === 422) {
          setSendFeedback({ kind: "error", text: err.message });
        } else if (err.status === 429) {
          setSendFeedback({ kind: "warn", text: err.message });
        } else if (err.status === 503) {
          setSendFeedback({ kind: "warn", text: err.message });
        } else {
          setSendFeedback({ kind: "error", text: err.message });
        }
      } else {
        setSendFeedback({ kind: "error", text: "Unable to send message right now." });
      }
    } finally {
      if (matchEpochRef.current === myEpoch) {
        sendingRef.current = false;
        setSending(false);
      }
    }
  };

  const handleModerate = async (
    messageId: string,
    nextStatus: "approved" | "removed",
  ) => {
    if (!token || !isAdmin) return;
    const myEpoch = matchEpochRef.current;
    try {
      const updated = await moderateExternalChatMessage(token, matchId, messageId, nextStatus);
      if (matchEpochRef.current !== myEpoch || activeMatchIdRef.current !== matchId) return;
      applyChatDelta([updated], [], [], false);
    } catch (err: unknown) {
      if (matchEpochRef.current !== myEpoch) return;
      setSendFeedback({
        kind: "error",
        text: err instanceof ApiError ? err.message : "Failed to update moderation status.",
      });
    }
  };

  return (
    <aside
      aria-label="Live match chat"
      className="glass-panel flex min-w-0 flex-col rounded-3xl border border-kb-blue-soft/15 p-4 sm:p-5 lg:sticky lg:top-20"
    >
      <div className="flex items-center justify-between gap-2 border-b border-kb-blue-soft/10 pb-3">
        <div className="flex min-w-0 items-center gap-2">
          <MessageSquare className="h-4 w-4 shrink-0 text-kb-blue-soft" aria-hidden="true" />
          <h2 className="truncate text-sm font-bold text-white">Live Match Chat</h2>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {token && (
            <span
              className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase ${
                socket.status === "live"
                  ? "border-emerald-400/35 bg-emerald-500/15 text-emerald-300"
                  : socket.status === "offline"
                    ? "border-slate-500/30 bg-slate-500/15 text-slate-300"
                    : "border-amber-400/35 bg-amber-500/15 text-amber-200"
              }`}
            >
              {socket.status === "live" ? (
                <Wifi className="h-2.5 w-2.5" aria-hidden="true" />
              ) : (
                <WifiOff className="h-2.5 w-2.5" aria-hidden="true" />
              )}
              {socket.status}
            </span>
          )}
          <button
            type="button"
            onClick={() => void (chatUnavailable ? loadInitialChat() : catchUpChat())}
            title="Refresh chat"
            className="rounded-lg border border-kb-blue-soft/20 p-1 text-kb-blue-soft hover:bg-white/5 hover:text-white cursor-pointer"
          >
            <RefreshCw className={`h-3 w-3 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
          </button>
        </div>
      </div>

      <div className="mt-3 max-h-[380px] min-h-[220px] flex-1 space-y-2.5 overflow-y-auto pr-1 lg:max-h-[480px]">
            {loading && messages.length === 0 && (
              <p className="py-8 text-center text-xs text-slate-400">Loading match chat...</p>
            )}
            {chatUnavailable && (
              <div className="rounded-2xl border border-amber-400/30 bg-amber-500/10 p-3 text-xs text-amber-100">
                <p className="font-semibold">Live match chat unavailable</p>
                <p className="mt-1 text-[11px] text-amber-100/85">
                  {chatError ?? CHAT_UNAVAILABLE_MESSAGE}
                </p>
              </div>
            )}
            {!chatUnavailable && chatError && (
              <div className="rounded-2xl border border-rose-400/30 bg-rose-500/10 p-3 text-xs text-rose-100">
                {chatError}
              </div>
            )}
            {!loading && !chatUnavailable && !chatError && messages.length === 0 && (
              <p className="py-8 text-center text-xs text-slate-400">
                No messages yet. Start the conversation for this match.
              </p>
            )}
            {hasOlder && !chatUnavailable && (
              <button
                type="button"
                onClick={() => void handleLoadOlder()}
                disabled={loadingOlder}
                className="w-full rounded-xl border border-kb-blue-soft/20 bg-kb-bg/60 py-1.5 text-[11px] font-medium text-kb-blue-soft hover:text-white disabled:opacity-50 cursor-pointer"
              >
                {loadingOlder ? "Loading earlier messages..." : "Load earlier messages"}
              </button>
            )}
            {messages.map((msg) => {
              const timeLabel = formatMatchTimeIst(msg.created_at);
              const isRemovedOrHeld = msg.moderation_status !== "approved";
              return (
                <article
                  key={msg.id}
                  className={`rounded-2xl border px-3 py-2 text-xs ${
                    isRemovedOrHeld
                      ? "border-amber-400/30 bg-amber-500/10"
                      : "border-kb-blue-soft/15 bg-kb-bg/65"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-1">
                    <span className="inline-flex min-w-0 items-center gap-1.5">
                      <strong className="truncate text-[11px] text-white">{msg.user_name}</strong>
                      {msg.user_role === "admin" && (
                        <span className="rounded bg-kb-purple/30 px-1 py-0.5 text-[9px] font-bold uppercase text-kb-blue-soft">
                          Admin
                        </span>
                      )}
                      {isRemovedOrHeld && (
                        <span className="rounded bg-amber-500/20 px-1 py-0.5 text-[9px] font-semibold uppercase text-amber-200">
                          {msg.moderation_status}
                        </span>
                      )}
                    </span>
                    {timeLabel && (
                      <span className="shrink-0 text-[10px] text-slate-500">{timeLabel}</span>
                    )}
                  </div>
                  <p className="mt-1 break-words text-slate-200">{msg.body}</p>
                  {isAdmin && (
                    <div className="mt-2 flex items-center gap-1.5">
                      {msg.moderation_status !== "approved" && (
                        <button
                          type="button"
                          onClick={() => void handleModerate(msg.id, "approved")}
                          className="inline-flex items-center gap-1 rounded-lg border border-emerald-400/35 bg-emerald-500/15 px-2 py-0.5 text-[10px] font-semibold text-emerald-200 hover:bg-emerald-500/25 cursor-pointer"
                        >
                          <Check className="h-2.5 w-2.5" aria-hidden="true" /> Approve
                        </button>
                      )}
                      {msg.moderation_status !== "removed" && (
                        <button
                          type="button"
                          onClick={() => void handleModerate(msg.id, "removed")}
                          className="inline-flex items-center gap-1 rounded-lg border border-rose-400/35 bg-rose-500/15 px-2 py-0.5 text-[10px] font-semibold text-rose-200 hover:bg-rose-500/25 cursor-pointer"
                        >
                          <Trash2 className="h-2.5 w-2.5" aria-hidden="true" /> Remove
                        </button>
                      )}
                    </div>
                  )}
                </article>
              );
            })}
            <div ref={bottomRef} />
          </div>

      {token ? (
        <form onSubmit={(e) => void handleSubmit(e)} className="mt-3 space-y-2 border-t border-kb-blue-soft/10 pt-3">
          {sendFeedback && (
            <p
              className={`rounded-xl border px-2.5 py-1.5 text-[11px] ${
                sendFeedback.kind === "error"
                  ? "border-rose-400/35 bg-rose-500/10 text-rose-100"
                  : sendFeedback.kind === "warn"
                    ? "border-amber-400/35 bg-amber-500/10 text-amber-100"
                    : "border-emerald-400/35 bg-emerald-500/10 text-emerald-100"
              }`}
            >
              {sendFeedback.text}
            </p>
          )}
          <div className="flex items-center gap-2">
            <input
              type="text"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              maxLength={400}
              disabled={sending || chatUnavailable}
              placeholder={chatUnavailable ? "Chat temporarily unavailable" : "Share your thoughts..."}
              className="min-w-0 flex-1 rounded-xl border border-kb-blue-soft/20 bg-kb-bg/80 px-3 py-2 text-xs text-white placeholder-slate-500 focus:border-kb-blue-soft focus:outline-none disabled:opacity-50"
            />
            <button
              type="submit"
              disabled={sending || chatUnavailable || !draft.trim()}
              aria-label="Send chat message"
              className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue text-white hover:opacity-95 disabled:opacity-40 cursor-pointer"
            >
              <Send className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          </div>
          <p className="text-[10px] text-slate-500">
            AI-moderated · max 5 messages per 10s · scoped strictly to this match.
          </p>
        </form>
      ) : (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-kb-blue-soft/10 pt-3 text-[11px] text-slate-300">
          <span>Sign in to send chat messages.</span>
          <div className="flex shrink-0 items-center gap-1.5">
            <Link
              to="/login"
              className="rounded-lg bg-gradient-to-r from-kb-purple to-kb-blue px-2.5 py-1 text-[11px] font-semibold text-white hover:opacity-95"
            >
              Sign In
            </Link>
            <Link
              to="/signup"
              className="rounded-lg border border-kb-blue-soft/25 px-2.5 py-1 text-[11px] font-semibold text-kb-blue-soft hover:text-white"
            >
              Sign Up
            </Link>
          </div>
        </div>
      )}
    </aside>
  );
}
