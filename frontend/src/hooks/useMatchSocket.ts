import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, WS_BASE_URL, isAbortError, issueWsTicket } from "../services/api";
import type { BallEvent, ChatMessageItem, ExternalMatchUpdateItem } from "../types/api";

export type SocketStatus = "connecting" | "live" | "reconnecting" | "offline";

const MAX_RECONNECT_ATTEMPTS = 12;
const WS_BACKOFF_BASE_MS = 1000;
const WS_BACKOFF_MAX_MS = 30_000;

interface UseMatchSocketOptions {
  matchId: string;
  token: string | null;
  enabled: boolean;
  initialLastSeq: number;
  onBall: (ball: BallEvent) => void;
  onGap?: (expectedSeq: number, receivedSeq: number) => void;
  onCommentary: (seq: number, text: string, modelName?: string | null) => void;
  onCommentaryStatus?: (
    seq: number,
    status: "pending" | "completed" | "failed",
    errorCategory?: string | null,
  ) => void;
  onChat: (message: ChatMessageItem) => void;
  onChatRemoved: (messageId: string, moderationRev?: number) => void;
  onMatchUpdate?: (update: ExternalMatchUpdateItem) => void;
  onPredictionScored: () => void;
  onAuthExpired: () => void;
}

export function useMatchSocket({
  matchId,
  token,
  enabled,
  initialLastSeq,
  onBall,
  onGap,
  onCommentary,
  onCommentaryStatus,
  onChat,
  onChatRemoved,
  onMatchUpdate,
  onPredictionScored,
  onAuthExpired,
}: UseMatchSocketOptions) {
  const [status, setStatus] = useState<SocketStatus>("connecting");
  const [reconnectTrigger, setReconnectTrigger] = useState(0);
  const [reconnectAttemptCount, setReconnectAttemptCount] = useState(0);
  const [gapPending, setGapPending] = useState(false);
  const lastSeqRef = useRef(initialLastSeq);
  const seenEventIdsRef = useRef<Set<string>>(new Set());
  const callbacksRef = useRef({
    onBall,
    onGap,
    onCommentary,
    onCommentaryStatus,
    onChat,
    onChatRemoved,
    onMatchUpdate,
    onPredictionScored,
    onAuthExpired,
  });

  useEffect(() => {
    lastSeqRef.current = initialLastSeq;
    seenEventIdsRef.current = new Set();
    setReconnectAttemptCount(0);
    setGapPending(false);
  }, [matchId]);

  useEffect(() => {
    if (initialLastSeq > lastSeqRef.current) {
      lastSeqRef.current = initialLastSeq;
      setGapPending(false);
    }
  }, [initialLastSeq]);

  useEffect(() => {
    callbacksRef.current = {
      onBall,
      onGap,
      onCommentary,
      onCommentaryStatus,
      onChat,
      onChatRemoved,
      onMatchUpdate,
      onPredictionScored,
      onAuthExpired,
    };
  }, [onBall, onGap, onCommentary, onCommentaryStatus, onChat, onChatRemoved, onMatchUpdate, onPredictionScored, onAuthExpired]);

  const reconnectNow = useCallback(() => {
    setReconnectAttemptCount(0);
    setReconnectTrigger((prev) => prev + 1);
  }, []);

  useEffect(() => {
    if (!token || !matchId || !enabled) {
      setStatus(enabled ? "offline" : "connecting");
      return;
    }

    let cancelled = false;
    let socket: WebSocket | null = null;
    let retryTimer: number | null = null;
    let connecting = false;
    let attempts = 0;

    const clearTimer = () => {
      if (retryTimer !== null) {
        window.clearTimeout(retryTimer);
        retryTimer = null;
      }
    };

    const closeSocket = () => {
      const ws = socket;
      socket = null;
      if (
        ws &&
        (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)
      ) {
        ws.close();
      }
    };

    const scheduleReconnect = (baseMs: number) => {
      if (cancelled) return;
      clearTimer();
      attempts += 1;
      if (attempts > MAX_RECONNECT_ATTEMPTS) {
        setReconnectAttemptCount(MAX_RECONNECT_ATTEMPTS);
        setStatus("offline");
        return;
      }
      setReconnectAttemptCount(attempts);
      setStatus("reconnecting");
      const jitter = Math.floor(Math.random() * 300);
      const delay = Math.min(baseMs * 2 ** Math.min(attempts - 1, 5) + jitter, WS_BACKOFF_MAX_MS);
      retryTimer = window.setTimeout(() => {
        retryTimer = null;
        void connect();
      }, delay);
    };

    async function connect() {
      if (cancelled || !token || connecting) {
        return;
      }
      // Guard against duplicate live/pending WebSocket connections on this hook instance.
      if (
        socket &&
        (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)
      ) {
        return;
      }
      clearTimer();
      connecting = true;
      setStatus(attempts === 0 ? "connecting" : "reconnecting");
      try {
        const { ticket } = await issueWsTicket(token, matchId);
        if (cancelled) {
          return;
        }
        closeSocket();
        const since = lastSeqRef.current;
        const url =
          `${WS_BASE_URL}/ws?matchId=${encodeURIComponent(matchId)}` +
          `&since=${since}&ticket=${encodeURIComponent(ticket)}`;

        const ws = new WebSocket(url);
        socket = ws;

        ws.onopen = () => {
          if (cancelled || socket !== ws) {
            ws.close();
            return;
          }
          attempts = 0;
          setReconnectAttemptCount(0);
          setStatus("live");
        };

        ws.onmessage = (event) => {
          if (cancelled || socket !== ws) {
            return;
          }
          try {
            const payload = JSON.parse(String(event.data)) as Record<string, unknown>;
            const type = payload.type;

            if (type !== "ball" && typeof payload.event_id === "string" && payload.event_id) {
              if (seenEventIdsRef.current.has(payload.event_id)) {
                return;
              }
              seenEventIdsRef.current.add(payload.event_id);
              if (seenEventIdsRef.current.size > 512) {
                const oldest = seenEventIdsRef.current.values().next().value;
                if (typeof oldest === "string") {
                  seenEventIdsRef.current.delete(oldest);
                }
              }
            }

            if (type === "ball") {
              const ball = payload as unknown as BallEvent;
              const seq = typeof ball.seq === "number" ? ball.seq : ball.sequence_number;
              if (typeof seq === "number" && seq <= lastSeqRef.current) {
                return;
              }
              if (typeof seq === "number" && seq > lastSeqRef.current) {
                lastSeqRef.current = seq;
              }
              setGapPending(false);
              callbacksRef.current.onBall(ball);
            } else if (type === "gap") {
              const expectedSeq =
                typeof payload.expected_seq === "number" ? payload.expected_seq : lastSeqRef.current + 1;
              const receivedSeq =
                typeof payload.received_seq === "number" ? payload.received_seq : expectedSeq;
              setGapPending(true);
              callbacksRef.current.onGap?.(expectedSeq, receivedSeq);
            } else if (type === "commentary") {
              if (typeof payload.seq === "number" && typeof payload.commentary === "string") {
                const modelName =
                  typeof payload.model_name === "string" ? payload.model_name : null;
                callbacksRef.current.onCommentary(payload.seq, payload.commentary, modelName);
              }
            } else if (type === "commentary_status") {
              const st = payload.status;
              if (
                typeof payload.seq === "number" &&
                (st === "pending" || st === "completed" || st === "failed")
              ) {
                const errCat =
                  typeof payload.error_category === "string" ? payload.error_category : null;
                callbacksRef.current.onCommentaryStatus?.(payload.seq, st, errCat);
              }
            } else if (type === "chat" && payload.message && typeof payload.message === "object") {
              const msg = payload.message as ChatMessageItem;
              const envelopeMatchId =
                typeof payload.match_id === "string" ? payload.match_id : "";
              const messageMatchId = typeof msg.match_id === "string" ? msg.match_id : "";
              // Require explicit envelope match identity and reject cross-match chat events.
              if (!envelopeMatchId || envelopeMatchId !== matchId) {
                return;
              }
              if (messageMatchId && messageMatchId !== matchId) {
                return;
              }
              callbacksRef.current.onChat(
                messageMatchId ? msg : { ...msg, match_id: matchId },
              );
            } else if (type === "chat_removed" && typeof payload.message_id === "string") {
              if (typeof payload.match_id !== "string" || payload.match_id !== matchId) {
                return;
              }
              const modRev =
                typeof payload.moderation_rev === "number" ? payload.moderation_rev : undefined;
              callbacksRef.current.onChatRemoved(payload.message_id, modRev);
            } else if (type === "match_update" && payload.update && typeof payload.update === "object") {
              if (typeof payload.match_id !== "string" || payload.match_id !== matchId) {
                return;
              }
              callbacksRef.current.onMatchUpdate?.(
                payload.update as ExternalMatchUpdateItem,
              );
            } else if (type === "prediction_scored") {
              callbacksRef.current.onPredictionScored();
            }
          } catch {
            // Ignore malformed socket frames gracefully.
          }
        };

        ws.onclose = () => {
          if (cancelled || socket !== ws) {
            return;
          }
          socket = null;
          scheduleReconnect(WS_BACKOFF_BASE_MS);
        };

        ws.onerror = () => {
          if (socket !== ws) {
            return;
          }
          ws.close();
        };
      } catch (err: unknown) {
        if (cancelled || isAbortError(err)) {
          return;
        }
        // Stop retry loop immediately on expired/invalid JWT (HTTP 401) or permanent 4xx errors.
        if (err instanceof ApiError && err.status === 401) {
          cancelled = true;
          setStatus("offline");
          callbacksRef.current.onAuthExpired();
          return;
        }
        if (
          err instanceof ApiError &&
          err.status >= 400 &&
          err.status < 500 &&
          err.status !== 408 &&
          err.status !== 429
        ) {
          cancelled = true;
          setStatus("offline");
          return;
        }
        scheduleReconnect(1500);
      } finally {
        connecting = false;
      }
    }

    const handleResume = () => {
      if (cancelled || document.hidden) return;
      if (
        socket &&
        (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)
      ) {
        return;
      }
      clearTimer();
      attempts = 0;
      setReconnectAttemptCount(0);
      void connect();
    };

    window.addEventListener("online", handleResume);
    document.addEventListener("visibilitychange", handleResume);
    void connect();

    return () => {
      cancelled = true;
      clearTimer();
      window.removeEventListener("online", handleResume);
      document.removeEventListener("visibilitychange", handleResume);
      closeSocket();
    };
  }, [matchId, token, enabled, reconnectTrigger]);

  const isDelayed = status === "reconnecting" || status === "offline" || gapPending;
  return {
    status,
    reconnectNow,
    reconnectAttemptCount,
    maxReconnectAttempts: MAX_RECONNECT_ATTEMPTS,
    isDelayed,
  };
}
