import { useCallback, useEffect, useRef, useState } from "react";
import { WS_BASE_URL, issueWsTicket } from "../services/api";
import type { BallEvent, ChatMessageItem } from "../types/api";

export type SocketStatus = "connecting" | "live" | "reconnecting" | "offline";

interface UseMatchSocketOptions {
  matchId: string;
  token: string | null;
  initialLastSeq: number;
  onBall: (ball: BallEvent) => void;
  onCommentary: (seq: number, text: string) => void;
  onChat: (message: ChatMessageItem) => void;
  onChatRemoved: (messageId: string) => void;
  onPredictionScored: () => void;
}

export function useMatchSocket({
  matchId,
  token,
  initialLastSeq,
  onBall,
  onCommentary,
  onChat,
  onChatRemoved,
  onPredictionScored,
}: UseMatchSocketOptions) {
  const [status, setStatus] = useState<SocketStatus>("connecting");
  const [reconnectAttempt, setReconnectAttempt] = useState(0);
  const lastSeqRef = useRef(initialLastSeq);
  const callbacksRef = useRef({
    onBall,
    onCommentary,
    onChat,
    onChatRemoved,
    onPredictionScored,
  });

  useEffect(() => {
    if (initialLastSeq > lastSeqRef.current) {
      lastSeqRef.current = initialLastSeq;
    }
  }, [initialLastSeq]);

  useEffect(() => {
    callbacksRef.current = {
      onBall,
      onCommentary,
      onChat,
      onChatRemoved,
      onPredictionScored,
    };
  }, [onBall, onCommentary, onChat, onChatRemoved, onPredictionScored]);

  const reconnectNow = useCallback(() => {
    setReconnectAttempt((prev) => prev + 1);
  }, []);

  useEffect(() => {
    if (!token || !matchId) {
      setStatus("offline");
      return;
    }

    let cancelled = false;
    let socket: WebSocket | null = null;
    let retryTimer: number | null = null;
    let attempts = 0;

    async function connect() {
      if (cancelled || !token) {
        return;
      }
      setStatus(attempts === 0 ? "connecting" : "reconnecting");
      try {
        const { ticket } = await issueWsTicket(token, matchId);
        if (cancelled) {
          return;
        }
        const since = lastSeqRef.current;
        const url =
          `${WS_BASE_URL}/ws?matchId=${encodeURIComponent(matchId)}` +
          `&since=${since}&ticket=${encodeURIComponent(ticket)}`;

        socket = new WebSocket(url);

        socket.onopen = () => {
          if (cancelled) {
            socket?.close();
            return;
          }
          attempts = 0;
          setStatus("live");
        };

        socket.onmessage = (event) => {
          try {
            const payload = JSON.parse(String(event.data)) as Record<string, unknown>;
            const type = payload.type;

            if (type === "ball") {
              const ball = payload as unknown as BallEvent;
              const seq = typeof ball.seq === "number" ? ball.seq : ball.sequence_number;
              if (seq > lastSeqRef.current) {
                lastSeqRef.current = seq;
              }
              callbacksRef.current.onBall(ball);
            } else if (type === "commentary") {
              if (typeof payload.seq === "number" && typeof payload.commentary === "string") {
                callbacksRef.current.onCommentary(payload.seq, payload.commentary);
              }
            } else if (type === "chat" && payload.message && typeof payload.message === "object") {
              callbacksRef.current.onChat(payload.message as ChatMessageItem);
            } else if (type === "chat_removed" && typeof payload.message_id === "string") {
              callbacksRef.current.onChatRemoved(payload.message_id);
            } else if (type === "prediction_scored") {
              callbacksRef.current.onPredictionScored();
            }
          } catch {
            // Ignore malformed socket frames gracefully.
          }
        };

        socket.onclose = () => {
          if (cancelled) {
            return;
          }
          attempts += 1;
          setStatus("reconnecting");
          const delay = Math.min(1000 * 2 ** Math.min(attempts, 4), 10000);
          retryTimer = window.setTimeout(() => {
            void connect();
          }, delay);
        };

        socket.onerror = () => {
          socket?.close();
        };
      } catch {
        if (cancelled) {
          return;
        }
        attempts += 1;
        setStatus("reconnecting");
        const delay = Math.min(1500 * 2 ** Math.min(attempts, 4), 10000);
        retryTimer = window.setTimeout(() => {
          void connect();
        }, delay);
      }
    }

    void connect();

    return () => {
      cancelled = true;
      if (retryTimer !== null) {
        window.clearTimeout(retryTimer);
      }
      socket?.close();
    };
  }, [matchId, token, reconnectAttempt]);

  return { status, reconnectNow };
}
