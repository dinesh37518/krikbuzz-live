import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { BarChart3 } from "lucide-react";
import { PlayerAvatar } from "../components/CricketEntityMedia";
import { ProviderAttribution } from "../components/ProviderAttribution";
import { fetchPlatformRankings, fetchPlatformStatistics } from "../services/api";
import type { HonestUnavailableResponse, PlatformStatisticsResponse } from "../types/api";

export function StatisticsPage() {
  const [format, setFormat] = useState("all");
  const [stats, setStats] = useState<PlatformStatisticsResponse | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    fetchPlatformStatistics(format, controller.signal)
      .then((res) => setStats(res))
      .catch(() => setStats(null))
      .finally(() => setLoading(false));
    return () => controller.abort();
  }, [format]);

  return (
    <main className="mx-auto w-full max-w-7xl space-y-6 overflow-x-hidden px-4 py-8 sm:px-6">
      <section className="glass-panel space-y-4 rounded-3xl p-6 sm:p-8">
        <div>
          <p className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft">
            <BarChart3 className="h-3.5 w-3.5 text-kb-purple" />
            Platform Statistics
          </p>
          <h1 className="mt-1 text-2xl font-bold text-white sm:text-3xl">Batting &amp; Bowling Leaders</h1>
          <p className="mt-1 text-xs text-amber-200/90">
            {stats?.disclaimer && !/quota|free[- ]tier|10-hit/i.test(stats.disclaimer)
              ? stats.disclaimer
              : "Match-derived figures from loaded match scorecards only — NOT official career or tournament-wide statistics."}
          </p>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {["all", "TEST", "ODI", "LIST_A", "T20", "T10", "OTHER"].map((fmt) => (
            <button
              key={fmt}
              type="button"
              onClick={() => setFormat(fmt)}
              className={`rounded-xl px-3 py-1.5 text-xs font-semibold cursor-pointer ${
                format === fmt
                  ? "bg-kb-purple/30 border border-kb-purple text-white"
                  : "border border-kb-blue-soft/15 bg-kb-bg/60 text-slate-300"
              }`}
            >
              {fmt === "all" ? "All Formats" : fmt === "LIST_A" ? "List A" : fmt === "OTHER" ? "Other" : fmt}
            </button>
          ))}
        </div>
      </section>

      {loading ? (
        <div className="glass-card h-44 animate-pulse rounded-3xl" />
      ) : !stats || stats.cached_scorecards_count === 0 ? (
        <div className="glass-card rounded-2xl p-8 text-center text-sm text-slate-300">
          Statistics appear here once match scorecards for this format have been loaded.
        </div>
      ) : (
        <div className="grid gap-5 lg:grid-cols-2">
          <div className="glass-panel rounded-3xl p-6">
            <h2 className="mb-3 text-sm font-semibold text-white">Top Run Scorers</h2>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs tabular-nums">
                <thead className="border-b border-kb-blue-soft/15 text-slate-400">
                  <tr>
                    <th className="py-2 pr-3">Player</th>
                    <th className="py-2 pr-2 text-right">R</th>
                    <th className="py-2 pr-2 text-right">B</th>
                    <th className="py-2 text-right">SR</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-kb-blue-soft/10">
                  {stats.top_run_scorers.map((p) => (
                    <tr key={p.player_id}>
                      <td className="py-2 pr-3">
                        <Link to={`/players/${p.player_id}`} className="inline-flex items-center gap-2 text-kb-blue-soft hover:text-white">
                          <PlayerAvatar name={p.player_name} photo={p.photo} size="sm" />
                          <span>{p.player_name}</span>
                        </Link>
                      </td>
                      <td className="py-2 pr-2 text-right font-bold text-white">{p.runs}</td>
                      <td className="py-2 pr-2 text-right text-slate-300">{p.balls}</td>
                      <td className="py-2 text-right text-slate-300">
                        {p.strike_rate !== null ? p.strike_rate.toFixed(1) : "–"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="glass-panel rounded-3xl p-6">
            <h2 className="mb-3 text-sm font-semibold text-white">Top Wicket Takers</h2>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs tabular-nums">
                <thead className="border-b border-kb-blue-soft/15 text-slate-400">
                  <tr>
                    <th className="py-2 pr-3">Player</th>
                    <th className="py-2 pr-2 text-right">W</th>
                    <th className="py-2 text-right">R</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-kb-blue-soft/10">
                  {stats.top_wicket_takers.map((p) => (
                    <tr key={p.player_id}>
                      <td className="py-2 pr-3">
                        <Link to={`/players/${p.player_id}`} className="inline-flex items-center gap-2 text-kb-blue-soft hover:text-white">
                          <PlayerAvatar name={p.player_name} photo={p.photo} size="sm" />
                          <span>{p.player_name}</span>
                        </Link>
                      </td>
                      <td className="py-2 pr-2 text-right font-bold text-white">{p.wickets}</td>
                      <td className="py-2 text-right text-slate-300">{p.runs}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="glass-panel rounded-3xl p-6">
            <h2 className="mb-3 text-sm font-semibold text-white">Highest Scores (Cached)</h2>
            <ul className="space-y-2 text-xs">
              {stats.highest_scores.map((row, idx) => (
                <li key={`${row.match_id}-${idx}`} className="flex justify-between gap-2">
                  <Link to={`/players/${row.player_id}`} className="text-kb-blue-soft hover:text-white">
                    {row.player_name}
                  </Link>
                  <span className="tabular-nums text-white">{row.runs} ({row.balls})</span>
                </li>
              ))}
            </ul>
          </div>

          <div className="glass-panel rounded-3xl p-6">
            <h2 className="mb-3 text-sm font-semibold text-white">Best Bowling Figures (Cached)</h2>
            <ul className="space-y-2 text-xs">
              {stats.best_bowling_figures.map((row, idx) => (
                <li key={`${row.match_id}-${idx}`} className="flex justify-between gap-2">
                  <Link to={`/players/${row.player_id}`} className="text-kb-blue-soft hover:text-white">
                    {row.player_name}
                  </Link>
                  <span className="tabular-nums text-white">
                    {row.wickets}/{row.runs} {row.overs ? `(${row.overs} ov)` : ""}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}

      <footer className="text-center text-[11px] text-slate-500">
        <ProviderAttribution attribution={stats?.attribution} /> · {stats?.cached_scorecards_count ?? 0} cached scorecards
      </footer>
    </main>
  );
}

export function RankingsPage() {
  const [data, setData] = useState<HonestUnavailableResponse | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    fetchPlatformRankings(controller.signal)
      .then((res) => setData(res))
      .catch(() => setData(null))
      .finally(() => setLoading(false));
    return () => controller.abort();
  }, []);

  return (
    <main className="mx-auto w-full max-w-4xl space-y-6 px-4 py-10 sm:px-6">
      <section className="glass-panel space-y-3 rounded-3xl p-6 sm:p-8">
        <p className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft">
          <BarChart3 className="h-3.5 w-3.5 text-kb-purple" />
          Team &amp; Player Rankings
        </p>
        <h1 className="text-2xl font-bold text-white sm:text-3xl">Official Rankings</h1>
        {loading ? (
          <p className="text-xs text-slate-400">Checking connected providers...</p>
        ) : (
          <div className="rounded-2xl border border-amber-400/25 bg-amber-500/5 p-5 text-sm text-amber-100">
            {data?.reason ?? "Official rankings are unavailable on the currently connected free provider."}
          </div>
        )}
      </section>
    </main>
  );
}
