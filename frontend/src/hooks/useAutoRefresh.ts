import { useEffect, useRef } from "react";

interface UseAutoRefreshOptions {
  enabled: boolean;
  intervalMs: number;
  onRefresh: () => Promise<void> | void;
}

/**
 * Periodically polls the Krikbuzz backend cache (never the external provider).
 * - Pauses automatically while the browser tab is hidden.
 * - Triggers an immediate silent refresh on tab return or browser 'online' recovery.
 * - Prevents overlapping in-flight requests.
 * - Cleans up timers and listeners on unmount.
 */
export function useAutoRefresh({ enabled, intervalMs, onRefresh }: UseAutoRefreshOptions): void {
  const onRefreshRef = useRef(onRefresh);
  const inFlightRef = useRef(false);

  useEffect(() => {
    onRefreshRef.current = onRefresh;
  }, [onRefresh]);

  useEffect(() => {
    if (!enabled || intervalMs <= 0) return;

    let cancelled = false;
    let pendingTrailing = false;

    const runOnce = async (queueIfBusy = false) => {
      if (cancelled || document.hidden) return;
      if (inFlightRef.current) {
        if (queueIfBusy) {
          // Coalesce online/visibility bursts into at most one trailing refresh.
          pendingTrailing = true;
        }
        return;
      }
      inFlightRef.current = true;
      try {
        await onRefreshRef.current();
      } finally {
        inFlightRef.current = false;
        if (!cancelled && pendingTrailing) {
          pendingTrailing = false;
          if (!document.hidden) {
            void runOnce(false);
          }
        }
      }
    };

    const timer = window.setInterval(() => {
      void runOnce(false);
    }, intervalMs);

    const handleVisibility = () => {
      if (!document.hidden) {
        void runOnce(true);
      }
    };
    const handleOnline = () => {
      void runOnce(true);
    };
    document.addEventListener("visibilitychange", handleVisibility);
    window.addEventListener("online", handleOnline);

    return () => {
      cancelled = true;
      pendingTrailing = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", handleVisibility);
      window.removeEventListener("online", handleOnline);
    };
  }, [enabled, intervalMs]);
}
