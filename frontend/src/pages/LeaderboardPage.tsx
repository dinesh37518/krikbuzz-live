import { useCallback, useEffect, useState } from "react";
import { RefreshCw, Trophy } from "lucide-react";
import { useRecoveryPoll } from "../hooks/useRecoveryPoll";
import { fetchLeaderboard, isAbortError, isTransientError } from "../services/api";
import type { LeaderboardEntry } from "../types/api";

export function LeaderboardPage() {
  const [entries, setEntries] = useState<LeaderboardEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [errorRecoverable, setErrorRecoverable] = useState(false);

  const loadLeaderboard = useCallback((signal?: AbortSignal, silent = false) => {
    if (!silent) setLoading(true);
    return fetchLeaderboard(undefined, signal)
      .then((res) => {
        setEntries(res.entries);
        setError(null);
        setErrorRecoverable(false);
      })
      .catch((err: unknown) => {
        if (isAbortError(err)) {
          return;
        }
        const recoverable = isTransientError(err);
        setErrorRecoverable(recoverable);
        setError(
          recoverable
            ? "Reconnecting to leaderboard..."
            : "Unable to load leaderboard rankings.",
        );
      })
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadLeaderboard(controller.signal, false);
    return () => controller.abort();
  }, [loadLeaderboard]);

  const recovery = useRecoveryPoll({
    active: Boolean(error && errorRecoverable),
    onRetry: () => loadLeaderboard(undefined, entries.length > 0),
  });

  return (
    <main className="mx-auto w-full max-w-4xl space-y-6 px-4 py-10 sm:px-6">
      <section className="glass-panel rounded-3xl p-6 sm:p-8">
        <div className="flex items-center gap-3">
          <div className="flex h-11 w-11 items-center justify-center rounded-2xl border border-kb-purple/35 bg-kb-purple/15">
            <Trophy className="h-5 w-5 text-kb-blue-soft" aria-hidden="true" />
          </div>
          <div>
            <h1 className="text-2xl font-bold text-white">Global Leaderboard</h1>
            <p className="text-xs text-slate-400">
              Ranked strictly from server-scored run-bucket predictions (10 pts exact, 3 pts adjacent, 0 pts miss).
            </p>
          </div>
        </div>

        <div className="mt-6 overflow-x-auto">
          {loading ? (
            <p className="py-8 text-center text-sm text-slate-400">Loading rankings...</p>
          ) : error && entries.length === 0 ? (
            <div
              className={`flex flex-wrap items-center justify-between gap-2 rounded-xl border p-4 text-xs ${
                errorRecoverable && !recovery.exhausted
                  ? "border-amber-400/35 bg-amber-500/10 text-amber-100"
                  : "border-rose-500/30 bg-rose-500/10 text-rose-200"
              }`}
            >
              <span className="inline-flex items-center gap-2">
                {errorRecoverable && !recovery.exhausted && (
                  <RefreshCw className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                )}
                {errorRecoverable && !recovery.exhausted
                  ? `Reconnecting to server${recovery.attempt > 0 ? ` (${recovery.attempt}/${recovery.maxAttempts})` : "..."}`
                  : error}
              </span>
              <button
                type="button"
                onClick={errorRecoverable ? recovery.retryNow : () => void loadLeaderboard()}
                className="inline-flex items-center gap-1 font-semibold underline hover:text-white cursor-pointer"
              >
                <RefreshCw className="h-3 w-3" aria-hidden="true" /> Retry
              </button>
            </div>
          ) : entries.length === 0 ? (
            <p className="py-10 text-center text-sm text-slate-400">
              No scored predictions yet. Enter a live match centre to predict the next over!
            </p>
          ) : (
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-kb-blue-soft/15 text-[11px] uppercase tracking-wider text-slate-400">
                  <th className="py-3 pr-4">Rank</th>
                  <th className="py-3 pr-4">Fan</th>
                  <th className="py-3 pr-4 text-right">Exact (10)</th>
                  <th className="py-3 pr-4 text-right">Adjacent (3)</th>
                  <th className="py-3 pr-4 text-right">Scored</th>
                  <th className="py-3 text-right">Points</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-kb-blue-soft/10 tabular-nums">
                {entries.map((entry) => (
                  <tr key={entry.user_id} className="hover:bg-kb-surface/50">
                    <td className="py-3.5 pr-4 font-bold text-kb-blue-soft">#{entry.rank}</td>
                    <td className="py-3.5 pr-4 font-medium text-white">{entry.user_name}</td>
                    <td className="py-3.5 pr-4 text-right text-emerald-300">{entry.exact_hits}</td>
                    <td className="py-3.5 pr-4 text-right text-amber-200">{entry.adjacent_hits ?? 0}</td>
                    <td className="py-3.5 pr-4 text-right text-slate-300">
                      {entry.scored_predictions}
                    </td>
                    <td className="py-3.5 text-right font-bold text-white">{entry.total_points}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </main>
  );
}
