import { useCallback, useEffect, useRef, useState } from "react";

interface UseRecoveryPollOptions {
  /** True only when a transient/recoverable backend failure is active. */
  active: boolean;
  onRetry: () => Promise<void> | void;
  maxAttempts?: number;
  baseDelayMs?: number;
  maxDelayMs?: number;
  minDelayMs?: number;
  /** Controlled slow background probe interval after rapid retries exhaust (default 90s). */
  slowIntervalMs?: number;
}

export interface RecoveryPollState {
  attempt: number;
  maxAttempts: number;
  exhausted: boolean;
  retryNow: () => void;
}

/**
 * Bounded exponential-backoff recovery loop with slow background probing for transient API outages.
 * - Executes up to `maxAttempts` rapid exponential retries, then switches to a controlled slow
 *   probe (default 90s) instead of halting permanently.
 * - Resets recovery cleanly on browser 'online' or tab return once exhausted,
 *   while strictly honoring any active Retry-After / 429 cooldown.
 * - Stops immediately when recovered (`active === false`) or unmounted, preventing overlaps.
 */
export function useRecoveryPoll({
  active,
  onRetry,
  maxAttempts = 6,
  baseDelayMs = 3000,
  maxDelayMs = 30_000,
  minDelayMs = 0,
  slowIntervalMs = 90_000,
}: UseRecoveryPollOptions): RecoveryPollState {
  const [attempt, setAttempt] = useState(0);
  const [exhausted, setExhausted] = useState(false);
  const [manualTick, setManualTick] = useState(0);
  const onRetryRef = useRef(onRetry);
  const minDelayMsRef = useRef(Math.max(0, minDelayMs));
  const cooldownUntilRef = useRef(0);
  const rescheduleForCooldownRef = useRef<(() => void) | null>(null);
  const inFlightRef = useRef(false);
  const runImmediatelyRef = useRef(false);

  useEffect(() => {
    onRetryRef.current = onRetry;
  }, [onRetry]);

  useEffect(() => {
    const safeMinDelay = Math.max(0, minDelayMs);
    minDelayMsRef.current = safeMinDelay;
    if (safeMinDelay > 0) {
      const nextUntil = Date.now() + safeMinDelay;
      if (nextUntil > cooldownUntilRef.current) {
        cooldownUntilRef.current = nextUntil;
      }
      rescheduleForCooldownRef.current?.();
    }
    // Never clear an active cooldownUntilRef merely because minDelayMs changed back to 0.
  }, [minDelayMs]);

  useEffect(() => {
    if (!active) {
      cooldownUntilRef.current = 0;
      rescheduleForCooldownRef.current = null;
      setAttempt(0);
      setExhausted(false);
      inFlightRef.current = false;
      runImmediatelyRef.current = false;
      return;
    }

    let cancelled = false;
    let exhaustedLocal = false;
    let timer: number | null = null;
    let scheduledForMs = 0;
    let localAttempt = 0;
    const safeSlowIntervalMs = Math.max(60_000, Math.min(slowIntervalMs, 120_000));

    const clearTimer = () => {
      if (timer !== null) {
        window.clearTimeout(timer);
        timer = null;
        scheduledForMs = 0;
      }
    };

    const armTimer = (delayMs: number, isSlowProbe = false) => {
      clearTimer();
      const safeDelay = Math.max(0, delayMs);
      scheduledForMs = Date.now() + safeDelay;
      timer = window.setTimeout(() => {
        timer = null;
        scheduledForMs = 0;
        if (cancelled || inFlightRef.current) return;
        if (isSlowProbe) {
          void execute(true);
          return;
        }
        if (exhaustedLocal) return;
        localAttempt += 1;
        setAttempt(localAttempt);
        void execute(false);
      }, safeDelay);
    };

    const scheduleNext = () => {
      clearTimer();
      if (cancelled) return;
      const now = Date.now();
      const minDelay = minDelayMsRef.current;
      if (minDelay > 0 && cooldownUntilRef.current <= now) {
        cooldownUntilRef.current = now + minDelay;
      }
      const cooldownRemaining = Math.max(0, cooldownUntilRef.current - now);
      if (localAttempt >= maxAttempts) {
        if (!exhaustedLocal) {
          exhaustedLocal = true;
          setExhausted(true);
        }
        const slowDelay = Math.max(safeSlowIntervalMs, minDelay, cooldownRemaining);
        armTimer(slowDelay, true);
        return;
      }
      const exponential = Math.min(baseDelayMs * 2 ** localAttempt, maxDelayMs);
      const delay = Math.max(minDelay, cooldownRemaining, exponential);
      armTimer(delay, false);
    };

    const execute = async (isSlowProbe: boolean) => {
      if (cancelled || inFlightRef.current) return;
      inFlightRef.current = true;
      try {
        await onRetryRef.current();
      } catch {
        // Callers update error state; schedule next bounded/slow retry if still active.
      } finally {
        inFlightRef.current = false;
        if (!cancelled) {
          if (isSlowProbe && exhaustedLocal) {
            const now = Date.now();
            const minDelay = minDelayMsRef.current;
            if (minDelay > 0 && cooldownUntilRef.current <= now) {
              cooldownUntilRef.current = now + minDelay;
            }
            const cooldownRemaining = Math.max(0, cooldownUntilRef.current - now);
            armTimer(Math.max(safeSlowIntervalMs, minDelay, cooldownRemaining), true);
          } else {
            scheduleNext();
          }
        }
      }
    };

    rescheduleForCooldownRef.current = () => {
      if (cancelled || inFlightRef.current || timer === null) return;
      const now = Date.now();
      const remaining = cooldownUntilRef.current - now;
      if (remaining > 0 && cooldownUntilRef.current > scheduledForMs) {
        armTimer(remaining, exhaustedLocal);
      }
    };

    const triggerResumeRecovery = () => {
      if (cancelled || inFlightRef.current) return;
      const now = Date.now();
      const remainingCooldown = cooldownUntilRef.current - now;
      if (remainingCooldown > 0) {
        // Respect active Retry-After cooldown; do not bypass it on online/visibility events.
        if (timer === null || cooldownUntilRef.current > scheduledForMs) {
          armTimer(remainingCooldown, exhaustedLocal);
        }
        return;
      }
      if (exhaustedLocal) {
        exhaustedLocal = false;
        setExhausted(false);
        localAttempt = 1;
        setAttempt(1);
        clearTimer();
        void execute(false);
        return;
      }
      if (localAttempt >= maxAttempts) {
        exhaustedLocal = true;
        setExhausted(true);
        armTimer(safeSlowIntervalMs, true);
      }
    };

    const handleOnline = () => {
      triggerResumeRecovery();
    };

    const handleVisibility = () => {
      if (!document.hidden) {
        triggerResumeRecovery();
      }
    };

    window.addEventListener("online", handleOnline);
    document.addEventListener("visibilitychange", handleVisibility);
    setExhausted(false);
    if (runImmediatelyRef.current) {
      runImmediatelyRef.current = false;
      localAttempt = 1;
      setAttempt(1);
      void execute(false);
    } else {
      scheduleNext();
    }

    return () => {
      cancelled = true;
      rescheduleForCooldownRef.current = null;
      clearTimer();
      window.removeEventListener("online", handleOnline);
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, [active, maxAttempts, baseDelayMs, maxDelayMs, slowIntervalMs, manualTick]);

  const retryNow = useCallback(() => {
    if (inFlightRef.current) return;
    runImmediatelyRef.current = true;
    setExhausted(false);
    setAttempt(0);
    setManualTick((prev) => prev + 1);
  }, []);

  return { attempt, maxAttempts, exhausted, retryNow };
}
