import { useCallback, useEffect, useState } from "react";
import { RefreshCw, Sparkles } from "lucide-react";
import { useRecoveryPoll } from "../hooks/useRecoveryPoll";
import {
  ApiError,
  fetchInningsSummary,
  generateInningsSummary,
  isAbortError,
  isTransientError,
} from "../services/api";
import type { InningsSummaryResponse } from "../types/api";

export function InningsSummaryCard({
  matchId,
  inningsNumber,
  token,
}: {
  matchId: string;
  inningsNumber: number;
  token: string | null;
}) {
  const [summary, setSummary] = useState<InningsSummaryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorRecoverable, setErrorRecoverable] = useState(false);

  const loadSummary = useCallback(
    async (signal?: AbortSignal, silent = false) => {
      if (!silent) {
        setLoading(true);
        setError(null);
        setErrorRecoverable(false);
      }
      try {
        const res = await fetchInningsSummary(matchId, inningsNumber, signal);
        setSummary(res);
        setError(null);
        setErrorRecoverable(false);
      } catch (err: unknown) {
        if (isAbortError(err)) return;
        if (err instanceof ApiError && err.status === 404) {
          setSummary(null);
          setError(null);
          setErrorRecoverable(false);
        } else {
          const recoverable = isTransientError(err);
          setErrorRecoverable(recoverable);
          setError(
            recoverable
              ? "Reconnecting to innings summary..."
              : "Unable to load innings summary right now.",
          );
        }
      } finally {
        setLoading(false);
      }
    },
    [matchId, inningsNumber],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadSummary(controller.signal, false);
    return () => controller.abort();
  }, [loadSummary]);

  const recovery = useRecoveryPoll({
    active: Boolean(error && errorRecoverable),
    onRetry: () => loadSummary(undefined, Boolean(summary)),
  });

  const handleGenerate = async () => {
    if (!token) return;
    setGenerating(true);
    setError(null);
    try {
      const res = await generateInningsSummary(token, matchId, inningsNumber);
      setSummary(res);
    } catch {
      setError("Failed to generate innings summary. Please try again.");
    } finally {
      setGenerating(false);
    }
  };

  return (
    <section
      aria-label={`Innings ${inningsNumber} Summary`}
      className="glass-panel space-y-4 rounded-3xl p-5 sm:p-6"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="flex items-center gap-2 text-sm font-bold text-white sm:text-base">
          <Sparkles className="h-4 w-4 text-kb-blue-soft" aria-hidden="true" />
          Innings {inningsNumber} Summary
        </h3>
        {token && (
          <button
            type="button"
            disabled={generating}
            onClick={() => void handleGenerate()}
            className="inline-flex items-center gap-1.5 rounded-xl border border-kb-blue-soft/25 bg-kb-surface/70 px-3 py-1.5 text-[11px] font-semibold text-kb-blue-soft hover:text-white disabled:opacity-50 cursor-pointer"
          >
            <RefreshCw className={`h-3 w-3 ${generating ? "animate-spin" : ""}`} aria-hidden="true" />
            {summary ? "Refresh Summary" : "Generate Summary"}
          </button>
        )}
      </div>

      {loading ? (
        <p className="text-xs text-kb-blue-soft">Loading innings summary...</p>
      ) : error && !summary ? (
        <div
          className={`flex flex-wrap items-center justify-between gap-2 rounded-2xl border p-3 text-xs ${
            errorRecoverable && !recovery.exhausted
              ? "border-amber-400/35 bg-amber-500/10 text-amber-100"
              : "border-rose-500/30 bg-rose-500/10 text-rose-200"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            {errorRecoverable && !recovery.exhausted && (
              <RefreshCw className="h-3 w-3 animate-spin" aria-hidden="true" />
            )}
            {errorRecoverable && !recovery.exhausted
              ? `Reconnecting${recovery.attempt > 0 ? ` (${recovery.attempt}/${recovery.maxAttempts})` : "..."}`
              : error}
          </span>
          <button
            type="button"
            onClick={errorRecoverable ? recovery.retryNow : () => void loadSummary()}
            className="font-semibold underline hover:text-white cursor-pointer"
          >
            Retry
          </button>
        </div>
      ) : !summary ? (
        <p className="text-xs text-slate-400">
          Summary will appear once generated from persisted innings deliveries.
        </p>
      ) : summary.status !== "completed" || summary.highlights.length !== 3 ? (
        <div className="space-y-1.5 rounded-2xl border border-amber-400/25 bg-amber-500/10 p-4 text-xs text-amber-100">
          <p className="font-semibold">Summary unavailable</p>
          <p className="text-amber-100/85">
            {summary.overview_text ??
              "Not enough verified delivery data is stored to produce three supported highlights."}
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
            <p className="text-slate-200">{summary.overview_text}</p>
            <span className="font-bold text-kb-blue-soft tabular-nums">
              {summary.final_score}/{summary.final_wickets} ({summary.final_overs} ov)
            </span>
          </div>
          <ol className="grid gap-3 md:grid-cols-3">
            {summary.highlights.map((h, idx) => (
              <li
                key={`${h.category}-${idx}`}
                className="rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/65 p-3.5 text-xs"
              >
                <p className="text-[10px] font-bold uppercase tracking-wider text-kb-purple">
                  Highlight {idx + 1} · {h.category.replace("_", " ")}
                </p>
                <p className="mt-1 font-semibold text-white">{h.title}</p>
                <p className="mt-1 leading-relaxed text-slate-300">{h.detail}</p>
              </li>
            ))}
          </ol>
        </div>
      )}
    </section>
  );
}
