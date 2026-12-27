import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Globe2, RefreshCw, Search } from "lucide-react";
import { PlayerAvatar, TeamIdentityBadge, TournamentBadge } from "../components/CricketEntityMedia";
import { GlobalMatchCard, isOverdueLive, isVerifiedLive } from "../components/GlobalMatchCard";
import { ProviderAttribution } from "../components/ProviderAttribution";
import { useAutoRefresh } from "../hooks/useAutoRefresh";
import { useRecoveryPoll } from "../hooks/useRecoveryPoll";
import { mergeMatchListPreservingNewer } from "../utils/liveMatchMerge";
import {
  ApiError,
  fetchGlobalMatches,
  fetchPlatformSearch,
  getRetryAfterDelayMs,
  isAbortError,
  isRecoverablePollingError,
} from "../services/api";
import { searchCanonicalFranchises } from "../services/cricketIdentity";
import type { GlobalMatchListResponse, PlatformSearchResponse, TeamListItem } from "../types/api";

const STATUS_OPTIONS = [
  ["all", "All Matches"],
  ["live", "Live"],
  ["upcoming", "Upcoming"],
  ["recent", "Recent"],
] as const;

const VALID_STATUSES = new Set(["all", "live", "upcoming", "recent"]);

function normalizeExplorerStatus(raw: string | null): string {
  const norm = (raw ?? "all").trim().toLowerCase();
  if (
    norm === "live" ||
    norm === "in_progress" ||
    norm === "in progress" ||
    norm === "in-progress" ||
    norm === "first_innings" ||
    norm === "second_innings"
  ) {
    return "live";
  }
  return VALID_STATUSES.has(norm) ? norm : "all";
}

const FORMAT_OPTIONS = [
  ["all", "All Formats"],
  ["TEST", "TEST"],
  ["ODI", "ODI"],
  ["LIST_A", "List A"],
  ["T20", "T20"],
  ["T10", "T10"],
  ["OTHER", "Other"],
] as const;
const CATEGORY_OPTIONS = [
  ["all", "All Categories"],
  ["international", "International"],
  ["domestic", "Domestic"],
  ["franchise", "Franchise / League"],
  ["women", "Women's"],
] as const;

export function MatchExplorerPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [statusFilter, setStatusFilter] = useState(() =>
    normalizeExplorerStatus(searchParams.get("status")),
  );
  const [formatFilter, setFormatFilter] = useState(searchParams.get("format") ?? "all");
  const [categoryFilter, setCategoryFilter] = useState(searchParams.get("category") ?? "all");
  const [dateFrom, setDateFrom] = useState(
    searchParams.get("date_from") ?? searchParams.get("date") ?? "",
  );
  const [dateTo, setDateTo] = useState(
    searchParams.get("date_to") ?? searchParams.get("date") ?? "",
  );
  const [tournamentFilter, setTournamentFilter] = useState(searchParams.get("tournament") ?? "");
  const [query, setQuery] = useState(searchParams.get("q") ?? "");
  const [debouncedQuery, setDebouncedQuery] = useState(searchParams.get("q") ?? "");
  const [page, setPage] = useState(() => {
    const raw = Number(searchParams.get("page"));
    return Number.isInteger(raw) && raw >= 1 ? raw : 1;
  });

  const [data, setData] = useState<GlobalMatchListResponse | null>(null);
  const [entityHits, setEntityHits] = useState<PlatformSearchResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [errorRecoverable, setErrorRecoverable] = useState(false);
  const [retryMinDelayMs, setRetryMinDelayMs] = useState(0);
  const requestEpochRef = useRef(0);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(query.trim());
    }, 250);
    return () => window.clearTimeout(timer);
  }, [query]);

  const loadMatches = useCallback(async (signal?: AbortSignal, silent = false) => {
    const myEpoch = silent ? requestEpochRef.current : ++requestEpochRef.current;
    if (!silent) {
      setLoading(true);
      setError(null);
      setErrorRecoverable(false);
    }
    try {
      const res = await fetchGlobalMatches(
        {
          status: statusFilter,
          include_stale_live: statusFilter === "live" ? true : undefined,
          format: formatFilter,
          category: categoryFilter,
          date_from: dateFrom || undefined,
          date_to: dateTo || undefined,
          tournament: tournamentFilter || undefined,
          q: debouncedQuery || undefined,
          page,
          page_size: 12,
        },
        signal,
      );
      if (signal?.aborted || requestEpochRef.current !== myEpoch) return;
      setData((prev) =>
        silent && prev
          ? {
              ...res,
              matches: mergeMatchListPreservingNewer(prev.matches, res.matches),
            }
          : res,
      );
      setError(null);
      setErrorRecoverable(false);
      setRetryMinDelayMs(0);
      if (debouncedQuery && !silent) {
        const extra = await fetchPlatformSearch(
          {
            q: debouncedQuery,
            format: formatFilter,
            category: categoryFilter,
            status: statusFilter,
          },
          signal,
        ).catch(() => null);
        if (!signal?.aborted && requestEpochRef.current === myEpoch) {
          setEntityHits(extra);
        }
      } else if (!debouncedQuery) {
        setEntityHits(null);
      }
    } catch (err: unknown) {
      if (isAbortError(err) || requestEpochRef.current !== myEpoch) return;
      const recoverable = isRecoverablePollingError(err);
      setErrorRecoverable(recoverable);
      setRetryMinDelayMs(getRetryAfterDelayMs(err) ?? 0);
      setError(
        err instanceof ApiError && err.status === 429
          ? "Rate limited — retrying shortly while showing cached scores."
          : recoverable
            ? "Reconnecting to Krikbuzz Live server..."
            : "Unable to load global cricket matches right now.",
      );
    } finally {
      if (requestEpochRef.current === myEpoch) {
        setLoading(false);
      }
    }
  }, [statusFilter, formatFilter, categoryFilter, dateFrom, dateTo, tournamentFilter, debouncedQuery, page]);

  const hasLiveInExplorer =
    statusFilter === "live" ||
    (data?.provider_status.live_match_count ?? 0) > 0 ||
    (data?.matches.some((m) => isVerifiedLive(m) || isOverdueLive(m)) ?? false);

  useAutoRefresh({
    enabled: data?.provider_status.status !== "not_configured" && !error,
    intervalMs: hasLiveInExplorer ? 15_000 : 300_000,
    onRefresh: () => loadMatches(undefined, true),
  });

  const recovery = useRecoveryPoll({
    active: Boolean(error && errorRecoverable),
    minDelayMs: retryMinDelayMs,
    onRetry: () => loadMatches(undefined, Boolean(data)),
  });

  useEffect(() => {
    const controller = new AbortController();
    void loadMatches(controller.signal);
    const next = new URLSearchParams();
    if (statusFilter !== "all") next.set("status", statusFilter);
    if (formatFilter !== "all") next.set("format", formatFilter);
    if (categoryFilter !== "all") next.set("category", categoryFilter);
    if (dateFrom) next.set("date_from", dateFrom);
    if (dateTo) next.set("date_to", dateTo);
    if (tournamentFilter) next.set("tournament", tournamentFilter);
    if (debouncedQuery) next.set("q", debouncedQuery);
    if (page > 1) next.set("page", String(page));
    setSearchParams(next, { replace: true });
    return () => controller.abort();
  }, [statusFilter, formatFilter, categoryFilter, dateFrom, dateTo, tournamentFilter, debouncedQuery, page, loadMatches, setSearchParams]);

  const totalPages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  const mergedTeams: TeamListItem[] = (() => {
    const out: TeamListItem[] = [];
    const seen = new Set<string>();
    for (const t of entityHits?.teams ?? []) {
      if (seen.has(t.id)) continue;
      seen.add(t.id);
      out.push(t);
    }
    if (debouncedQuery) {
      for (const f of searchCanonicalFranchises(debouncedQuery)) {
        if (seen.has(f.canonicalId)) continue;
        seen.add(f.canonicalId);
        out.push({
          id: f.canonicalId,
          name: f.canonicalName,
          short_name: f.shortCode,
          logo_url: null,
          entity_type: "franchise_team",
          country: f.country,
          competition: f.competition,
          directory_only: true,
          is_womens: false,
          categories: ["franchise"],
          formats: ["T20"],
          series: [f.competition],
          match_count: 0,
          live_count: 0,
          upcoming_count: 0,
          completed_count: 0,
          wins_in_synced: 0,
          provider: "canonical",
          attribution: "Canonical franchise profile",
        });
      }
    }
    return out;
  })();

  const hasEntityHits =
    (entityHits?.series.length ?? 0) > 0 ||
    mergedTeams.length > 0 ||
    (entityHits?.players.length ?? 0) > 0;

  return (
    <main className="mx-auto w-full max-w-7xl space-y-6 overflow-x-hidden px-4 py-8 sm:px-6">
      <section className="glass-panel rounded-3xl p-6 sm:p-8">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="space-y-1">
            <p className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft">
              <Globe2 className="h-4 w-4 text-kb-purple" aria-hidden="true" />
              Global Cricket Explorer
            </p>
            <h1 className="text-2xl font-bold text-white sm:text-3xl">Explore Cricket</h1>
            <p className="text-xs text-slate-400">
              Search matches, series, teams, and players across Krikbuzz Live · All times in IST.
            </p>
          </div>
        </div>

        <div className="mt-6 grid gap-3 md:grid-cols-12">
          <label htmlFor="explorer-search" className="relative md:col-span-4">
            <span className="sr-only">Search by team or tournament</span>
            <Search
              className="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-slate-400"
              aria-hidden="true"
            />
            <input
              id="explorer-search"
              name="q"
              type="search"
              value={query}
              onChange={(e) => {
                setPage(1);
                setQuery(e.target.value);
              }}
              placeholder="Search team, tournament, or venue..."
              className="glass-input w-full rounded-xl py-2 pr-3.5 pl-10 text-xs"
            />
          </label>
          <select
            id="explorer-category"
            name="category"
            aria-label="Category filter"
            value={categoryFilter}
            onChange={(e) => {
              setPage(1);
              setCategoryFilter(e.target.value);
            }}
            className="glass-input rounded-xl px-3 py-2 text-xs md:col-span-2"
          >
            {CATEGORY_OPTIONS.map(([val, label]) => (
              <option key={val} value={val}>
                {label}
              </option>
            ))}
          </select>
          <select
            id="explorer-format"
            name="format"
            aria-label="Format filter"
            value={formatFilter}
            onChange={(e) => {
              setPage(1);
              setFormatFilter(e.target.value);
            }}
            className="glass-input rounded-xl px-3 py-2 text-xs md:col-span-2"
          >
            {FORMAT_OPTIONS.map(([fmt, label]) => (
              <option key={fmt} value={fmt}>
                {label}
              </option>
            ))}
          </select>
          <input
            id="explorer-date-from"
            name="date_from"
            aria-label="From date"
            type="date"
            value={dateFrom}
            onChange={(e) => {
              setPage(1);
              setDateFrom(e.target.value);
            }}
            className="glass-input rounded-xl px-3 py-2 text-xs md:col-span-2"
          />
          <input
            id="explorer-date-to"
            name="date_to"
            aria-label="To date"
            type="date"
            value={dateTo}
            onChange={(e) => {
              setPage(1);
              setDateTo(e.target.value);
            }}
            className="glass-input rounded-xl px-3 py-2 text-xs md:col-span-2"
          />
        </div>

        <div className="mt-4 flex flex-wrap gap-2">
          {STATUS_OPTIONS.map(([val, label]) => (
            <button
              key={val}
              type="button"
              onClick={() => {
                setPage(1);
                setStatusFilter(val);
              }}
              className={`rounded-xl px-3.5 py-1.5 text-xs font-semibold transition cursor-pointer ${
                statusFilter === val
                  ? "bg-gradient-to-r from-kb-purple to-kb-blue text-white"
                  : "border border-kb-blue-soft/15 bg-kb-bg/60 text-slate-300 hover:text-white"
              }`}
            >
              {label}
            </button>
          ))}
          {(dateFrom || dateTo) && (
            <button
              type="button"
              onClick={() => {
                setPage(1);
                setDateFrom("");
                setDateTo("");
              }}
              className="rounded-xl border border-kb-blue-soft/25 bg-kb-bg/70 px-3 py-1.5 text-xs text-kb-blue-soft hover:text-white cursor-pointer"
            >
              Clear dates &times;
            </button>
          )}
          {tournamentFilter && (
            <button
              type="button"
              onClick={() => {
                setPage(1);
                setTournamentFilter("");
              }}
              className="rounded-xl border border-kb-purple/40 bg-kb-purple/15 px-3 py-1.5 text-xs text-kb-blue-soft cursor-pointer"
            >
              Tournament: {tournamentFilter} &times;
            </button>
          )}
        </div>
      </section>

      {data?.provider_status.status === "not_configured" && (
        <div className="glass-card rounded-2xl border border-amber-500/30 bg-amber-500/10 p-5 text-xs text-amber-100">
          Real cricket data feed is temporarily unavailable right now. Please check back shortly.
        </div>
      )}

      {hasEntityHits && (
          <section className="grid gap-4 md:grid-cols-3" aria-label="Matching series, teams, and players">
            {entityHits && entityHits.series.length > 0 && (
              <div className="glass-card space-y-2 rounded-2xl p-4">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-kb-blue-soft">
                  Series ({entityHits.series.length})
                </h2>
                <ul className="space-y-2 text-xs">
                  {entityHits.series.slice(0, 4).map((s) => (
                    <li key={s.id}>
                      <Link
                        to={`/series/${encodeURIComponent(s.id)}`}
                        className="flex items-center gap-2 text-slate-200 hover:text-white"
                      >
                        <TournamentBadge name={s.name} size="sm" />
                        <span className="truncate">{s.name}</span>
                      </Link>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {mergedTeams.length > 0 && (
              <div className="glass-card space-y-2 rounded-2xl p-4">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-kb-blue-soft">
                  Teams ({mergedTeams.length})
                </h2>
                <ul className="space-y-2 text-xs">
                  {mergedTeams.slice(0, 6).map((t) => (
                    <li key={t.id}>
                      <Link
                        to={`/teams/${encodeURIComponent(t.id)}`}
                        className="flex items-center justify-between gap-2 text-slate-200 hover:text-white"
                      >
                        <span className="flex min-w-0 items-center gap-2">
                          <TeamIdentityBadge team={t} size="sm" />
                          <span className="truncate">{t.name}</span>
                        </span>
                        {t.competition && (
                          <span className="shrink-0 rounded-full border border-kb-blue-soft/20 px-2 py-0.5 text-[10px] text-kb-blue-soft">
                            {t.competition}
                          </span>
                        )}
                      </Link>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {entityHits && entityHits.players.length > 0 && (
              <div className="glass-card space-y-2 rounded-2xl p-4">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-kb-blue-soft">
                  Players ({entityHits.players.length})
                </h2>
                <ul className="space-y-2 text-xs">
                  {entityHits.players.slice(0, 4).map((p) => (
                    <li key={p.id}>
                      <Link
                        to={`/players/${encodeURIComponent(p.id)}`}
                        className="flex items-center gap-2 text-slate-200 hover:text-white"
                      >
                        <PlayerAvatar name={p.name} photo={p.photo} size="sm" />
                        <span className="truncate">{p.name}</span>
                      </Link>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </section>
        )}

      {loading ? (
        <div className="grid gap-5 md:grid-cols-2 lg:grid-cols-3">
          {[0, 1, 2].map((idx) => (
            <div
              key={idx}
              className="glass-card h-56 animate-pulse rounded-3xl border border-kb-blue-soft/10"
            />
          ))}
        </div>
      ) : error && !data ? (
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
              ? `Reconnecting to Krikbuzz Live server${recovery.attempt > 0 ? ` (attempt ${recovery.attempt}/${recovery.maxAttempts})` : "..."}`
              : error}
          </span>
          <button
            type="button"
            onClick={errorRecoverable ? recovery.retryNow : () => void loadMatches()}
            className="inline-flex items-center gap-1.5 rounded-xl border border-current/40 px-3 py-1.5 text-xs font-semibold hover:bg-white/10 cursor-pointer"
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" /> Retry now
          </button>
        </div>
      ) : data && data.matches.length === 0 ? (
        <div className="glass-card rounded-2xl p-10 text-center text-sm text-slate-300">
          {hasEntityHits
            ? "No current matches found — browse matching teams, series, or players above."
            : "No real matches matched your current filters."}
        </div>
      ) : (
        <>
          {error && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber-400/35 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-100">
              <span className="inline-flex items-center gap-2">
                {errorRecoverable && !recovery.exhausted && (
                  <RefreshCw className="h-3 w-3 animate-spin" aria-hidden="true" />
                )}
                {errorRecoverable && !recovery.exhausted
                  ? `Reconnecting to server${recovery.attempt > 0 ? ` (${recovery.attempt}/${recovery.maxAttempts})` : "..."} — showing last loaded matches.`
                  : "Refresh failed — showing last loaded matches."}
              </span>
              <button
                type="button"
                onClick={errorRecoverable ? recovery.retryNow : () => void loadMatches(undefined, true)}
                className="inline-flex items-center gap-1 font-semibold underline hover:text-white cursor-pointer"
              >
                <RefreshCw className="h-3 w-3" aria-hidden="true" /> Retry
              </button>
            </div>
          )}
          {(() => {
            const items = data?.matches ?? [];
            if (statusFilter === "live") {
              const freshLive = items.filter((m) => isVerifiedLive(m));
              const overdueLive = items.filter((m) => isOverdueLive(m));
              return (
                <div className="space-y-8">
                  {freshLive.length > 0 && (
                    <section className="space-y-3">
                      <h2 className="text-sm font-semibold uppercase tracking-wider text-emerald-300">
                        Live Matches ({freshLive.length})
                      </h2>
                      <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                        {freshLive.map((match) => (
                          <GlobalMatchCard key={match.id} match={match} />
                        ))}
                      </div>
                    </section>
                  )}
                  {overdueLive.length > 0 && (
                    <section className="space-y-3">
                      <div>
                        <h2 className="text-sm font-semibold uppercase tracking-wider text-amber-200">
                          Unconfirmed Live — Updates Delayed / Stale ({overdueLive.length})
                        </h2>
                        <p className="mt-0.5 text-[11px] text-amber-200/85">
                          Last known match status: LIVE · Completion not confirmed. Showing last known
                          scores and timestamps while awaiting fresh provider updates.
                        </p>
                      </div>
                      <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                        {overdueLive.map((match) => (
                          <GlobalMatchCard key={match.id} match={match} />
                        ))}
                      </div>
                    </section>
                  )}
                  {freshLive.length === 0 && overdueLive.length === 0 && (
                    <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                      {items.map((match) => (
                        <GlobalMatchCard key={match.id} match={match} />
                      ))}
                    </div>
                  )}
                </div>
              );
            }
            return (
              <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                {items.map((match) => (
                  <GlobalMatchCard key={match.id} match={match} />
                ))}
              </div>
            );
          })()}
          {totalPages > 1 && (
            <div className="flex items-center justify-center gap-3 pt-2 text-xs">
              <button
                type="button"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                className="rounded-xl border border-kb-blue-soft/20 bg-kb-surface/70 px-3 py-1.5 text-slate-200 disabled:opacity-40 cursor-pointer"
              >
                Previous
              </button>
              <span className="text-slate-400 tabular-nums">
                Page {page} of {totalPages}
              </span>
              <button
                type="button"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                className="rounded-xl border border-kb-blue-soft/20 bg-kb-surface/70 px-3 py-1.5 text-slate-200 disabled:opacity-40 cursor-pointer"
              >
                Next
              </button>
            </div>
          )}
        </>
      )}

      <footer className="pt-2 text-center text-[11px] text-slate-500">
        <ProviderAttribution
          provider={data?.provider_status.provider}
          attribution={data?.provider_status.attribution}
        />
      </footer>
    </main>
  );
}
