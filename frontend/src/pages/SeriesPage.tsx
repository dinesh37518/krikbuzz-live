import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, MapPin, RefreshCw, Search, Trophy } from "lucide-react";
import { PlayerAvatar, TournamentBadge } from "../components/CricketEntityMedia";
import { GlobalMatchCard } from "../components/GlobalMatchCard";
import { ProviderAttribution } from "../components/ProviderAttribution";
import { useRecoveryPoll } from "../hooks/useRecoveryPoll";
import {
  ApiError,
  fetchSeriesDetail,
  fetchSeriesList,
  isAbortError,
  isTransientError,
} from "../services/api";
import type { SeriesDetail, SeriesSummary } from "../types/api";

type SeriesTab = "Overview" | "Matches" | "Statistics" | "Venues";

export function SeriesPage() {
  const [series, setSeries] = useState<SeriesSummary[]>([]);
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [errorRecoverable, setErrorRecoverable] = useState(false);

  const loadSeries = useCallback(
    (signal?: AbortSignal, silent = false) => {
      if (!silent) setLoading(true);
      return fetchSeriesList({ category, q: query }, signal)
        .then((res) => {
          setSeries(res.series);
          setError(null);
          setErrorRecoverable(false);
        })
        .catch((err: unknown) => {
          if (isAbortError(err)) return;
          const recoverable = isTransientError(err);
          setErrorRecoverable(recoverable);
          setError(
            recoverable
              ? "Reconnecting to series feed..."
              : "Unable to load cricket series right now.",
          );
        })
        .finally(() => setLoading(false));
    },
    [category, query],
  );

  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void loadSeries(controller.signal, false);
    }, 200);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [loadSeries]);

  const recovery = useRecoveryPoll({
    active: Boolean(error && errorRecoverable),
    onRetry: () => loadSeries(undefined, series.length > 0),
  });

  return (
    <main className="mx-auto w-full max-w-7xl space-y-6 overflow-x-hidden px-4 py-8 sm:px-6">
      <section className="glass-panel space-y-4 rounded-3xl p-6 sm:p-8">
        <div>
          <p className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft">
            <Trophy className="h-3.5 w-3.5 text-kb-purple" aria-hidden="true" />
            Series Centre
          </p>
          <h1 className="mt-1 text-2xl font-bold text-white sm:text-3xl">
            Tournaments &amp; Bilateral Tours
          </h1>
          <p className="mt-1 text-xs text-slate-400">
            Browse active and recent tournaments built from verified match records.
          </p>
        </div>
        <div className="flex flex-col gap-3 sm:flex-row">
          <label htmlFor="series-search" className="relative flex-1">
            <span className="sr-only">Search series</span>
            <Search
              className="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-slate-400"
              aria-hidden="true"
            />
            <input
              id="series-search"
              name="q"
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search series or team..."
              className="glass-input w-full rounded-xl py-2 pr-3.5 pl-10 text-xs"
            />
          </label>
          <div className="flex flex-wrap gap-1.5">
            {["all", "international", "domestic", "franchise", "women"].map((c) => (
              <button
                key={c}
                type="button"
                onClick={() => setCategory(c)}
                className={`rounded-xl px-3 py-1.5 text-xs font-semibold capitalize cursor-pointer ${
                  category === c
                    ? "bg-kb-purple/30 border border-kb-purple text-white"
                    : "border border-kb-blue-soft/15 bg-kb-bg/60 text-slate-300"
                }`}
              >
                {c === "women" ? "Women's" : c}
              </button>
            ))}
          </div>
        </div>
      </section>

      {loading ? (
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <div key={i} className="glass-card h-36 animate-pulse rounded-3xl" />
          ))}
        </div>
      ) : error && series.length === 0 ? (
        <div
          className={`glass-card flex flex-wrap items-center justify-between gap-3 rounded-2xl border p-6 text-sm ${
            errorRecoverable && !recovery.exhausted
              ? "border-amber-400/35 bg-amber-500/10 text-amber-100"
              : "border-rose-500/30 text-rose-200"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            {errorRecoverable && !recovery.exhausted && (
              <RefreshCw className="h-4 w-4 animate-spin" aria-hidden="true" />
            )}
            {errorRecoverable && !recovery.exhausted
              ? `Reconnecting to server${recovery.attempt > 0 ? ` (${recovery.attempt}/${recovery.maxAttempts})` : "..."}`
              : error}
          </span>
          <button
            type="button"
            onClick={errorRecoverable ? recovery.retryNow : () => void loadSeries()}
            className="inline-flex items-center gap-1.5 rounded-xl border border-current/40 px-3 py-1.5 text-xs font-semibold hover:bg-white/10 cursor-pointer"
          >
            <RefreshCw className="h-3 w-3" aria-hidden="true" /> Retry now
          </button>
        </div>
      ) : series.length === 0 ? (
        <div className="glass-card rounded-2xl p-8 text-center text-sm text-slate-300">
          No series matched your filter.
        </div>
      ) : (
        <div className="grid min-w-0 gap-4 md:grid-cols-2 lg:grid-cols-3">
          {series.map((s) => (
            <Link
              key={s.id}
              to={`/series/${encodeURIComponent(s.id)}`}
              className="glass-card flex min-w-0 flex-col justify-between gap-3 rounded-3xl p-5 transition hover:-translate-y-0.5 hover:border-kb-purple/55"
            >
              <div className="flex items-start gap-3">
                <TournamentBadge name={s.name} sourceAttribution={s.attribution} size="md" />
                <div className="min-w-0 space-y-2">
                  <div className="flex flex-wrap gap-1.5">
                    {s.formats.map((f) => (
                      <span
                        key={f}
                        className="rounded-full border border-kb-blue-soft/20 bg-kb-surface/80 px-2 py-0.5 text-[10px] font-semibold text-kb-blue-soft"
                      >
                        {f === "LIST_A" ? "List A" : f}
                      </span>
                    ))}
                    {s.is_womens && (
                      <span className="rounded-full border border-pink-400/30 bg-pink-500/10 px-2 py-0.5 text-[10px] text-pink-200">
                        Women
                      </span>
                    )}
                  </div>
                  <h2 className="text-sm font-semibold text-white">{s.name}</h2>
                </div>
              </div>
              <div className="flex flex-wrap gap-x-3 gap-y-1 border-t border-kb-blue-soft/10 pt-3 text-[11px] text-slate-400 tabular-nums">
                <span>{s.match_count} matches</span>
                {s.live_count > 0 && <span className="text-emerald-300">{s.live_count} live</span>}
                <span>{s.upcoming_count} upcoming</span>
                <span>{s.completed_count} completed</span>
              </div>
            </Link>
          ))}
        </div>
      )}
    </main>
  );
}

export function SeriesDetailPage() {
  const { seriesId = "" } = useParams<{ seriesId: string }>();
  const [detail, setDetail] = useState<SeriesDetail | null>(null);
  const [activeTab, setActiveTab] = useState<SeriesTab>("Overview");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [errorRecoverable, setErrorRecoverable] = useState(false);

  const loadDetail = useCallback(
    (signal?: AbortSignal, silent = false) => {
      if (!silent) setLoading(true);
      return fetchSeriesDetail(seriesId, signal)
        .then((res) => {
          setDetail(res);
          setError(null);
          setErrorRecoverable(false);
        })
        .catch((err: unknown) => {
          if (isAbortError(err)) return;
          const recoverable = isTransientError(err);
          setErrorRecoverable(recoverable);
          setError(
            err instanceof ApiError && err.status === 404
              ? "Series not found."
              : recoverable
                ? "Reconnecting to series details..."
                : "Unable to load series details right now.",
          );
        })
        .finally(() => setLoading(false));
    },
    [seriesId],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadDetail(controller.signal, false);
    return () => controller.abort();
  }, [loadDetail]);

  const recovery = useRecoveryPoll({
    active: Boolean(error && errorRecoverable && !detail),
    onRetry: () => loadDetail(undefined, true),
  });

  const realVenues = useMemo(
    () =>
      (detail?.venues ?? []).filter((v) =>
        v
          .split(",")
          .map((p) => p.trim().toLowerCase())
          .some((p) => p && !["tbc", "tbd", "n/a", "na", "none", "unknown", "tba"].includes(p)),
      ),
    [detail?.venues],
  );

  // Only show tabs backed by genuine series data.
  // Points Table, Squads, and News remain hidden until authentic sources are connected.
  const availableTabs = useMemo<SeriesTab[]>(() => {
    if (!detail) return ["Overview"];
    const tabs: SeriesTab[] = ["Overview"];
    if (detail.matches.length > 0) tabs.push("Matches");
    if (detail.statistics.cached_scorecards_count > 0) tabs.push("Statistics");
    if (realVenues.length > 0) tabs.push("Venues");
    return tabs;
  }, [detail, realVenues.length]);

  useEffect(() => {
    if (!availableTabs.includes(activeTab)) {
      setActiveTab("Overview");
    }
  }, [availableTabs, activeTab]);

  if (loading) {
    return (
      <main className="mx-auto max-w-6xl px-4 py-12 text-sm text-kb-blue-soft">
        Loading series centre...
      </main>
    );
  }
  if (error || !detail) {
    const isRecovering = errorRecoverable && !recovery.exhausted;
    return (
      <main className="mx-auto max-w-3xl space-y-4 px-4 py-12">
        <div
          className={`glass-panel flex flex-wrap items-center justify-between gap-3 rounded-3xl border p-8 text-sm ${
            isRecovering
              ? "border-amber-400/35 bg-amber-500/10 text-amber-100"
              : "border-kb-blue-soft/20 text-slate-200"
          }`}
        >
          <span className="inline-flex items-center gap-2">
            {isRecovering && <RefreshCw className="h-4 w-4 animate-spin" aria-hidden="true" />}
            {isRecovering
              ? `Reconnecting to server${recovery.attempt > 0 ? ` (${recovery.attempt}/${recovery.maxAttempts})` : "..."}`
              : error ?? "Series not found."}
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
        <Link to="/series" className="inline-flex items-center gap-1.5 text-xs text-kb-blue-soft">
          <ArrowLeft className="h-3.5 w-3.5" /> Back to Series
        </Link>
      </main>
    );
  }

  return (
    <main className="mx-auto w-full max-w-7xl space-y-6 overflow-x-hidden px-4 py-8 sm:px-6">
      <Link to="/series" className="inline-flex items-center gap-1.5 text-xs text-kb-blue-soft hover:text-white">
        <ArrowLeft className="h-3.5 w-3.5" /> All Series
      </Link>
      <section className="glass-panel space-y-4 rounded-3xl p-6 sm:p-8">
        <div className="flex flex-wrap items-center gap-3">
          <TournamentBadge name={detail.name} sourceAttribution={detail.attribution} size="lg" />
          <div className="flex flex-wrap gap-2">
            {detail.formats.map((f) => (
              <span
                key={f}
                className="rounded-full border border-kb-blue-soft/25 bg-kb-surface px-2.5 py-0.5 text-[11px] font-semibold text-kb-blue-soft"
              >
                {f === "LIST_A" ? "List A" : f}
              </span>
            ))}
            {detail.categories.map((c) => (
              <span
                key={c}
                className="rounded-full border border-kb-blue-soft/15 bg-kb-bg/60 px-2.5 py-0.5 text-[11px] capitalize text-slate-300"
              >
                {c}
              </span>
            ))}
          </div>
        </div>
        <h1 className="text-2xl font-bold text-white sm:text-3xl">{detail.name}</h1>
        <p className="text-xs text-slate-400">
          {detail.match_count} matches · {detail.live_count} live · {detail.upcoming_count} upcoming ·{" "}
          {detail.completed_count} completed · {detail.attribution}
        </p>

        <div className="flex flex-wrap gap-1.5 border-t border-kb-blue-soft/10 pt-4">
          {availableTabs.map((tab) => (
            <button
              key={tab}
              type="button"
              onClick={() => setActiveTab(tab)}
              className={`rounded-xl px-3 py-1.5 text-xs font-semibold cursor-pointer ${
                activeTab === tab
                  ? "bg-gradient-to-r from-kb-purple to-kb-blue text-white"
                  : "border border-kb-blue-soft/15 bg-kb-bg/60 text-slate-300 hover:text-white"
              }`}
            >
              {tab}
            </button>
          ))}
        </div>
      </section>

      {activeTab === "Overview" && (
        <section className="grid gap-4 md:grid-cols-2">
          <div className="glass-card space-y-2 rounded-3xl p-6">
            <h2 className="text-sm font-semibold text-white">Participating Teams ({detail.teams.length})</h2>
            {detail.teams.length === 0 ? (
              <p className="text-xs text-slate-400">Teams will appear once fixtures are confirmed.</p>
            ) : (
              <div className="flex flex-wrap gap-2">
                {detail.teams.map((t) => (
                  <Link
                    key={t}
                    to={`/teams/${encodeURIComponent(t.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, ""))}`}
                    className="rounded-xl border border-kb-blue-soft/20 bg-kb-bg/60 px-3 py-1 text-xs text-kb-blue-soft hover:text-white"
                  >
                    {t}
                  </Link>
                ))}
              </div>
            )}
          </div>
          <div className="glass-card space-y-2 rounded-3xl p-6">
            <h2 className="text-sm font-semibold text-white">Series Snapshot</h2>
            <p className="text-xs text-slate-300 tabular-nums">
              {detail.match_count} verified fixtures and results available ({detail.live_count} live,{" "}
              {detail.upcoming_count} upcoming, {detail.completed_count} completed).
            </p>
            <p className="text-[11px] text-slate-400">
              <ProviderAttribution attribution={detail.attribution} />
            </p>
          </div>
        </section>
      )}

      {activeTab === "Matches" && (
        <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
          {detail.matches.map((m) => (
            <GlobalMatchCard key={m.id} match={m} />
          ))}
        </div>
      )}

      {activeTab === "Venues" && realVenues.length > 0 && (
        <div className="glass-card space-y-3 rounded-3xl p-6">
          <h2 className="text-sm font-semibold text-white">Venues ({realVenues.length})</h2>
          <ul className="space-y-2 text-xs text-slate-300">
            {realVenues.map((v) => (
              <li key={v} className="flex items-center gap-2">
                <MapPin className="h-3.5 w-3.5 text-kb-purple" />
                {v}
              </li>
            ))}
          </ul>
        </div>
      )}

      {activeTab === "Statistics" && detail.statistics.cached_scorecards_count > 0 && (
        <div className="glass-card space-y-3 rounded-3xl p-6 text-xs text-slate-300">
          <p className="text-amber-200/90">{detail.statistics.disclaimer}</p>
          <div className="grid gap-4 md:grid-cols-2">
            <div>
              <h3 className="mb-2 font-semibold text-white">Top Run Scorers (Match-Derived)</h3>
              <ul className="space-y-2">
                {detail.statistics.top_run_scorers.map((p) => (
                  <li key={p.player_id} className="flex items-center justify-between gap-2">
                    <Link
                      to={`/players/${p.player_id}`}
                      className="inline-flex items-center gap-2 text-kb-blue-soft hover:text-white"
                    >
                      <PlayerAvatar name={p.player_name} photo={p.photo} size="sm" />
                      <span>{p.player_name}</span>
                    </Link>
                    <span className="tabular-nums text-white">{p.runs} ({p.balls})</span>
                  </li>
                ))}
              </ul>
            </div>
            <div>
              <h3 className="mb-2 font-semibold text-white">Top Wicket Takers (Match-Derived)</h3>
              <ul className="space-y-2">
                {detail.statistics.top_wicket_takers.map((p) => (
                  <li key={p.player_id} className="flex items-center justify-between gap-2">
                    <Link
                      to={`/players/${p.player_id}`}
                      className="inline-flex items-center gap-2 text-kb-blue-soft hover:text-white"
                    >
                      <PlayerAvatar name={p.player_name} photo={p.photo} size="sm" />
                      <span>{p.player_name}</span>
                    </Link>
                    <span className="tabular-nums text-white">{p.wickets} wkts</span>
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </div>
      )}
    </main>
  );
}
