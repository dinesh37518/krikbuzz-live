import { useEffect, useState } from "react";
import { Trophy } from "lucide-react";
import { fetchLeaderboard } from "../services/api";
import type { LeaderboardEntry } from "../types/api";

export function LeaderboardPage() {
  const [entries, setEntries] = useState<LeaderboardEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    fetchLeaderboard(undefined, controller.signal)
      .then((res) => {
        setEntries(res.entries);
        setError(null);
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setError("Unable to load leaderboard rankings.");
      })
      .finally(() => setLoading(false));
    return () => controller.abort();
  }, []);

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
              Ranked strictly from server-scored over-run predictions (100 pts exact hit).
            </p>
          </div>
        </div>

        <div className="mt-6 overflow-x-auto">
          {loading ? (
            <p className="py-8 text-center text-sm text-slate-400">Loading rankings...</p>
          ) : error ? (
            <p className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-xs text-rose-200">
              {error}
            </p>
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
                  <th className="py-3 pr-4 text-right">Exact Hits</th>
                  <th className="py-3 pr-4 text-right">Scored</th>
                  <th className="py-3 text-right">Points</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-kb-blue-soft/10 tabular-nums">
                {entries.map((entry) => (
                  <tr key={entry.user_id} className="hover:bg-kb-surface/50">
                    <td className="py-3.5 pr-4 font-bold text-kb-blue-soft">#{entry.rank}</td>
                    <td className="py-3.5 pr-4 font-medium text-white">{entry.user_name}</td>
                    <td className="py-3.5 pr-4 text-right text-slate-300">{entry.exact_hits}</td>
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
