import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  Activity,
  ArrowRight,
  Clock,
  Globe2,
  Radio,
  RefreshCw,
  Search,
  Sparkles,
  Trophy,
  X,
} from "lucide-react";
import { BrandLogo } from "../components/BrandLogo";
import { PlayerAvatar, TeamIdentityBadge, TournamentBadge } from "../components/CricketEntityMedia";
import { GlobalMatchCard, isOverdueLive, isVerifiedLive } from "../components/GlobalMatchCard";
import { ProviderAttribution } from "../components/ProviderAttribution";
import { useAutoRefresh } from "../hooks/useAutoRefresh";
import { useRecoveryPoll } from "../hooks/useRecoveryPoll";
import {
  ApiError,
  fetchGlobalMatches,
  fetchPlatformSearch,
  getRetryAfterDelayMs,
  isAbortError,
  isRecoverablePollingError,
} from "../services/api";
import { searchCanonicalFranchises } from "../services/cricketIdentity";
import { isMatchTodayIst } from "../utils/dateTimeIst";
import { mergeMatchListPreservingNewer } from "../utils/liveMatchMerge";
import type { GlobalMatchListResponse, PlatformSearchResponse, TeamListItem } from "../types/api";

const FORMAT_CHIPS = [
  ["all", "All Formats"],
  ["TEST", "TEST"],
  ["ODI", "ODI"],
  ["LIST_A", "List A"],
  ["T20", "T20"],
  ["T10", "T10"],
  ["OTHER", "Other"],
] as const;

export function HomePage() {
  const [globalData, setGlobalData] = useState<GlobalMatchListResponse | null>(null);
  const [globalLoading, setGlobalLoading] = useState(true);
  const [globalRefreshing, setGlobalRefreshing] = useState(false);
  const [globalError, setGlobalError] = useState<string | null>(null);
  const [globalRecoverable, setGlobalRecoverable] = useState(false);
  const [globalRetryMinDelayMs, setGlobalRetryMinDelayMs] = useState(0);
  const [selectedFormat, setSelectedFormat] = useState<string>("all");

  const [searchInput, setSearchInput] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [searchData, setSearchData] = useState<GlobalMatchListResponse | null>(null);
  const [searchEntities, setSearchEntities] = useState<PlatformSearchResponse | null>(null);
  const [searchLoading, setSearchLoading] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const requestEpochRef = useRef(0);
  const searchEpochRef = useRef(0);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(searchInput.trim());
    }, 250);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const refreshGlobal = useCallback(
    async (signal?: AbortSignal, silent = false) => {
      const myEpoch = silent ? requestEpochRef.current : ++requestEpochRef.current;
      if (silent) {
        setGlobalRefreshing(true);
      } else {
        setGlobalLoading(true);
      }
      try {
        const res = await fetchGlobalMatches(
          { format: selectedFormat, page_size: 200 },
          signal,
        );
        if (signal?.aborted || requestEpochRef.current !== myEpoch) return;
        setGlobalData((prev) =>
          silent && prev
            ? {
                ...res,
                matches: mergeMatchListPreservingNewer(prev.matches, res.matches),
              }
            : res,
        );
        setGlobalError(null);
        setGlobalRecoverable(false);
        setGlobalRetryMinDelayMs(0);
      } catch (error: unknown) {
        if (isAbortError(error) || requestEpochRef.current !== myEpoch) return;
        const recoverable = isRecoverablePollingError(error);
        setGlobalRecoverable(recoverable);
        setGlobalRetryMinDelayMs(getRetryAfterDelayMs(error) ?? 0);
        // Preserve last valid cached scores during transient refresh failures.
        setGlobalError(
          error instanceof ApiError && error.status === 429
            ? "Rate limited — retrying shortly while showing cached scores."
            : recoverable
              ? "Reconnecting to Krikbuzz Live feed..."
              : "Unable to reach global cricket feed.",
        );
      } finally {
        if (requestEpochRef.current === myEpoch) {
          setGlobalLoading(false);
          setGlobalRefreshing(false);
        }
      }
    },
    [selectedFormat],
  );

  useEffect(() => {
    const controller = new AbortController();
    void refreshGlobal(controller.signal, false);
    return () => controller.abort();
  }, [refreshGlobal]);

  const refreshSearch = useCallback(
    async (signal?: AbortSignal, silent = false) => {
      if (!debouncedQuery) {
        searchEpochRef.current += 1;
        setSearchData(null);
        setSearchEntities(null);
        setSearchError(null);
        setSearchLoading(false);
        return;
      }
      const mySearchEpoch = silent ? searchEpochRef.current : ++searchEpochRef.current;
      if (!silent) {
        setSearchLoading(true);
        setSearchError(null);
      }
      try {
        const res = await fetchGlobalMatches(
          { q: debouncedQuery, format: selectedFormat, page_size: 24 },
          signal,
        );
        if (signal?.aborted || searchEpochRef.current !== mySearchEpoch) return;
        setSearchData((prev) =>
          silent && prev
            ? {
                ...res,
                matches: mergeMatchListPreservingNewer(prev.matches, res.matches),
              }
            : res,
        );
        setSearchError(null);
        if (!silent) {
          const ent = await fetchPlatformSearch(
            { q: debouncedQuery, format: selectedFormat },
            signal,
          ).catch(() => null);
          if (!signal?.aborted && searchEpochRef.current === mySearchEpoch) {
            setSearchEntities(ent);
          }
        }
      } catch (error: unknown) {
        if (isAbortError(error) || signal?.aborted || searchEpochRef.current !== mySearchEpoch) {
          return;
        }
        if (!silent) {
          setSearchError("Search failed. Please try again.");
        }
      } finally {
        if (!signal?.aborted && searchEpochRef.current === mySearchEpoch && !silent) {
          setSearchLoading(false);
        }
      }
    },
    [debouncedQuery, selectedFormat],
  );

  useEffect(() => {
    const controller = new AbortController();
    void refreshSearch(controller.signal, false);
    return () => controller.abort();
  }, [refreshSearch]);

  const hasLiveMatches = debouncedQuery
    ? (searchData?.matches.some((m) => isVerifiedLive(m) || isOverdueLive(m)) ?? false)
    : selectedFormat !== "all"
      ? (globalData?.matches.some((m) => isVerifiedLive(m) || isOverdueLive(m)) ?? false)
      : (globalData?.provider_status.live_match_count ?? 0) > 0 ||
        (globalData?.matches.some((m) => isVerifiedLive(m) || isOverdueLive(m)) ?? false);

  const handleAutoRefresh = useCallback(async () => {
    await Promise.all([
      refreshGlobal(undefined, true),
      debouncedQuery ? refreshSearch(undefined, true) : Promise.resolve(),
    ]);
  }, [refreshGlobal, refreshSearch, debouncedQuery]);

  useAutoRefresh({
    enabled: globalData?.provider_status.status !== "not_configured" && !globalError,
    intervalMs: hasLiveMatches ? 15_000 : 300_000,
    onRefresh: handleAutoRefresh,
  });

  const globalRecovery = useRecoveryPoll({
    active: Boolean(globalError && globalRecoverable),
    minDelayMs: globalRetryMinDelayMs,
    onRetry: handleAutoRefresh,
  });

  const allMatches = globalData?.matches ?? [];
  const liveGlobal = allMatches.filter((m) => isVerifiedLive(m));
  const overdueLiveGlobal = allMatches.filter((m) => isOverdueLive(m));
  const upcomingGlobal = allMatches
    .filter((m) => m.match_status === "upcoming" || m.match_status === "postponed")
    .slice()
    .sort((a, b) => {
      const aToday = isMatchTodayIst(a.scheduled_at) ? 0 : 1;
      const bToday = isMatchTodayIst(b.scheduled_at) ? 0 : 1;
      if (aToday !== bToday) return aToday - bToday;
      const aPh = Number(a.home_team.is_placeholder || a.away_team.is_placeholder);
      const bPh = Number(b.home_team.is_placeholder || b.away_team.is_placeholder);
      if (aPh !== bPh) return aPh - bPh;
      const ta = a.scheduled_at ? new Date(a.scheduled_at).getTime() : Number.POSITIVE_INFINITY;
      const tb = b.scheduled_at ? new Date(b.scheduled_at).getTime() : Number.POSITIVE_INFINITY;
      return ta - tb;
    });
  const completedGlobal = allMatches
    .filter((m) => m.match_status === "completed")
    .slice()
    .sort((a, b) => {
      const ta = a.scheduled_at ? new Date(a.scheduled_at).getTime() : 0;
      const tb = b.scheduled_at ? new Date(b.scheduled_at).getTime() : 0;
      return tb - ta;
    });
  const abandonedGlobal = allMatches.filter((m) => m.match_status === "abandoned");
  const isSearching = debouncedQuery.length > 0;

  const mergedSearchTeams: TeamListItem[] = (() => {
    if (!isSearching) return [];
    const map = new Map<string, TeamListItem>();
    for (const t of searchEntities?.teams ?? []) map.set(t.id, t);
    for (const f of searchCanonicalFranchises(debouncedQuery)) {
      if (!map.has(f.canonicalId)) {
        map.set(f.canonicalId, {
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
          series: [],
          match_count: 0,
          live_count: 0,
          upcoming_count: 0,
          completed_count: 0,
          wins_in_synced: 0,
          provider: "krikbuzz-identity-directory",
          attribution: "Canonical franchise identity",
        });
      }
    }
    return Array.from(map.values());
  })();

  return (
    <main className="mx-auto flex min-h-[calc(100vh-4rem)] w-full max-w-7xl flex-col gap-8 overflow-x-hidden px-4 py-8 sm:px-6 sm:py-10">
      {/* Compact Search-First Hero */}
      <section className="glass-panel relative overflow-hidden rounded-3xl p-6 sm:p-9">
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -top-28 -right-24 h-72 w-72 rounded-full bg-kb-purple/25 blur-3xl"
        />
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -bottom-28 -left-24 h-72 w-72 rounded-full bg-kb-blue/25 blur-3xl"
        />

        <div className="relative z-10 flex flex-col gap-6">
          <div className="flex flex-col gap-5 lg:flex-row lg:items-end lg:justify-between">
            <div className="max-w-2xl space-y-2.5">
              <p className="inline-flex items-center gap-2 rounded-full border border-kb-blue-soft/25 bg-kb-surface/80 px-3 py-1 text-[11px] font-medium tracking-wide text-kb-blue-soft">
                <Radio className="h-3.5 w-3.5 text-kb-purple" aria-hidden="true" />
                Live Cricket Scores &amp; Grounded AI
              </p>
              <div>
                <BrandLogo variant="full" size="lg" />
              </div>
              <h1 className="sr-only">Krikbuzz Live</h1>
              <p className="text-sm font-medium text-kb-blue-soft/90 sm:text-base">
                Real-time global scores, scorecards &amp; grounded match AI.
              </p>
            </div>
          </div>

          {/* Search bar near the top */}
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            <label htmlFor="home-match-search" className="relative flex-1">
              <span className="sr-only">Search cricket matches</span>
              <Search
                className="pointer-events-none absolute top-1/2 left-4 h-4 w-4 -translate-y-1/2 text-kb-blue-soft/80"
                aria-hidden="true"
              />
              <input
                id="home-match-search"
                name="q"
                type="search"
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="Search teams, series, format..."
                className="glass-input w-full rounded-2xl py-3 pr-10 pl-11 text-sm placeholder:text-slate-400 [&::-webkit-search-cancel-button]:hidden"
              />
              {searchInput && (
                <button
                  type="button"
                  onClick={() => setSearchInput("")}
                  aria-label="Clear search"
                  className="absolute top-1/2 right-3 -translate-y-1/2 rounded-lg p-1 text-slate-400 hover:bg-kb-surface hover:text-white cursor-pointer"
                >
                  <X className="h-4 w-4" aria-hidden="true" />
                </button>
              )}
            </label>
            <Link
              to="/explore"
              className="inline-flex shrink-0 items-center justify-center gap-2 rounded-2xl bg-gradient-to-r from-kb-purple to-kb-blue px-5 py-3 text-xs font-semibold text-white shadow-lg shadow-kb-purple/25 hover:opacity-95"
            >
              <Globe2 className="h-4 w-4" aria-hidden="true" />
              Explore All Matches
            </Link>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap gap-1.5">
              {FORMAT_CHIPS.map(([fmt, label]) => (
                <button
                  key={fmt}
                  type="button"
                  onClick={() => setSelectedFormat(fmt)}
                  className={`rounded-xl px-3 py-1.5 text-xs font-semibold cursor-pointer ${
                    selectedFormat === fmt
                      ? "border border-kb-purple bg-kb-purple/30 text-white"
                      : "border border-kb-blue-soft/15 bg-kb-surface/60 text-slate-300 hover:text-white"
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
            <span className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft/90">
              <Clock className="h-3.5 w-3.5 text-kb-blue-soft" aria-hidden="true" />
              All times in IST (Asia/Kolkata)
            </span>
          </div>
        </div>
      </section>

      {/* Live Search Results */}
      {isSearching && (
        <section className="space-y-4" aria-labelledby="search-results-heading">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="search-results-heading" className="text-lg font-semibold text-white sm:text-xl">
              Search Results for &ldquo;{debouncedQuery}&rdquo;
              {searchData
                ? searchData.total > 0
                  ? ` (${searchData.total})`
                  : mergedSearchTeams.length > 0
                    ? ` (${mergedSearchTeams.length} team${mergedSearchTeams.length === 1 ? "" : "s"})`
                    : " (0)"
                : ""}
            </h2>
            <Link
              to={`/explore?q=${encodeURIComponent(debouncedQuery)}`}
              className="text-xs font-medium text-kb-blue-soft hover:text-white"
            >
              Open in Explorer &rarr;
            </Link>
          </div>

          {searchLoading ? (
            <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
              {[0, 1, 2].map((i) => (
                <div
                  key={i}
                  className="glass-card h-48 animate-pulse rounded-3xl border border-kb-blue-soft/10"
                />
              ))}
            </div>
          ) : searchError && mergedSearchTeams.length === 0 ? (
            <div className="glass-card rounded-2xl border border-rose-500/30 p-5 text-xs text-rose-200">
              {searchError}
            </div>
          ) : (
            <div className="space-y-4">
              {searchError && (
                <p className="rounded-xl border border-amber-400/25 bg-amber-500/10 px-4 py-2 text-xs text-amber-100">
                  Live match search is temporarily unavailable — showing matching franchise identities below.
                </p>
              )}
              {(mergedSearchTeams.length > 0 ||
                (searchEntities?.series.length ?? 0) > 0 ||
                (searchEntities?.players.length ?? 0) > 0) && (
                <div className="grid gap-3 md:grid-cols-3">
                  {mergedSearchTeams.length > 0 && (
                    <div className="glass-card space-y-2 rounded-2xl p-4">
                      <h3 className="text-[11px] font-semibold uppercase tracking-wider text-kb-blue-soft">
                        Teams ({mergedSearchTeams.length})
                      </h3>
                      <ul className="space-y-2 text-xs">
                        {mergedSearchTeams.slice(0, 5).map((t) => (
                          <li key={t.id}>
                            <Link
                              to={`/teams/${encodeURIComponent(t.id)}`}
                              className="flex items-center gap-2.5 text-slate-100 hover:text-white"
                            >
                              <TeamIdentityBadge team={t} size="sm" />
                              <span className="min-w-0">
                                <span className="block truncate font-semibold">{t.name}</span>
                                <span className="text-[10px] text-slate-400">
                                  {t.competition ? `${t.competition} Franchise` : t.entity_type === "national_team" ? "National" : "Team"}
                                  {t.short_name ? ` · ${t.short_name}` : ""}
                                </span>
                              </span>
                            </Link>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {(searchEntities?.series.length ?? 0) > 0 && (
                    <div className="glass-card space-y-2 rounded-2xl p-4">
                      <h3 className="text-[11px] font-semibold uppercase tracking-wider text-kb-blue-soft">
                        Series ({searchEntities?.series.length ?? 0})
                      </h3>
                      <ul className="space-y-2 text-xs">
                        {(searchEntities?.series ?? []).slice(0, 4).map((s) => (
                          <li key={s.id}>
                            <Link to={`/series/${encodeURIComponent(s.id)}`} className="flex items-center gap-2 text-slate-200 hover:text-white">
                              <TournamentBadge name={s.name} size="sm" />
                              <span className="truncate">{s.name}</span>
                            </Link>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {(searchEntities?.players.length ?? 0) > 0 && (
                    <div className="glass-card space-y-2 rounded-2xl p-4">
                      <h3 className="text-[11px] font-semibold uppercase tracking-wider text-kb-blue-soft">
                        Players ({searchEntities?.players.length ?? 0})
                      </h3>
                      <ul className="space-y-2 text-xs">
                        {(searchEntities?.players ?? []).slice(0, 4).map((p) => (
                          <li key={p.id}>
                            <Link to={`/players/${encodeURIComponent(p.id)}`} className="flex items-center gap-2 text-slate-200 hover:text-white">
                              <PlayerAvatar name={p.name} photo={p.photo} size="sm" />
                              <span className="truncate">{p.name}</span>
                            </Link>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}

              {searchData && searchData.matches.length === 0 ? (
                mergedSearchTeams.length === 0 && (searchEntities?.series.length ?? 0) === 0 && (searchEntities?.players.length ?? 0) === 0 ? (
                  <div className="glass-card rounded-2xl p-8 text-center text-sm text-slate-300">
                    No matching teams, series, players, or matches found for &ldquo;{debouncedQuery}&rdquo;.
                  </div>
                ) : (
                  <p className="text-center text-xs text-slate-400">
                    No current matches found for &ldquo;{debouncedQuery}&rdquo;.
                  </p>
                )
              ) : (
                <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                  {searchData?.matches.map((m) => (
                    <GlobalMatchCard key={m.id} match={m} />
                  ))}
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {/* Global Real Cricket Data Sections */}
      {!isSearching && (
        <section className="space-y-7" aria-labelledby="global-heading">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div>
              <h2 id="global-heading" className="text-xl font-semibold text-white sm:text-2xl">
                Global Cricket Matches
              </h2>
              <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-400">
                <span>Live scores, upcoming IST fixtures, and recent match scorecards.</span>
                {globalRefreshing && (
                  <span className="inline-flex items-center gap-1 text-kb-blue-soft">
                    <RefreshCw className="h-3 w-3 animate-spin" aria-hidden="true" />
                    Refreshing cache...
                  </span>
                )}
              </p>
            </div>
            <Link
              to="/explore"
              className="inline-flex items-center gap-1.5 rounded-xl border border-kb-blue-soft/20 bg-kb-surface/70 px-3.5 py-2 text-xs font-semibold text-kb-blue-soft hover:text-white"
            >
              All Matches ({globalData?.total ?? 0})
              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
          </div>

          {globalLoading ? (
            <div className="grid min-w-0 gap-5 md:grid-cols-3">
              {[0, 1, 2].map((i) => (
                <div
                  key={i}
                  className="glass-card h-48 animate-pulse rounded-3xl border border-kb-blue-soft/10"
                />
              ))}
            </div>
          ) : globalError && !globalData ? (
            <div
              className={`glass-card flex flex-wrap items-center justify-between gap-3 rounded-2xl border p-5 text-xs ${
                globalRecoverable && !globalRecovery.exhausted
                  ? "border-amber-400/35 bg-amber-500/10 text-amber-100"
                  : "border-rose-500/30 text-rose-200"
              }`}
            >
              <span className="inline-flex items-center gap-2">
                {globalRecoverable && !globalRecovery.exhausted && (
                  <RefreshCw className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                )}
                {globalRecoverable && !globalRecovery.exhausted
                  ? `Reconnecting to Krikbuzz Live server${globalRecovery.attempt > 0 ? ` (attempt ${globalRecovery.attempt}/${globalRecovery.maxAttempts})` : "..."}`
                  : globalError}
              </span>
              <button
                type="button"
                onClick={globalRecoverable ? globalRecovery.retryNow : () => void refreshGlobal(undefined, false)}
                className="inline-flex items-center gap-1.5 rounded-xl border border-current/40 px-3 py-1.5 font-semibold hover:bg-white/10 cursor-pointer"
              >
                <RefreshCw className="h-3 w-3" aria-hidden="true" /> Retry now
              </button>
            </div>
          ) : globalData?.provider_status.status === "not_configured" ? (
            <div className="glass-card rounded-2xl border border-amber-500/25 bg-amber-500/5 p-6 text-xs text-amber-100/95">
              Live cricket matches are temporarily unavailable right now. Please check back shortly
              or browse teams and series in the{" "}
              <Link to="/explore" className="text-kb-blue-soft underline hover:text-white">
                Match Explorer
              </Link>
              .
            </div>
          ) : (
            <div className="space-y-8">
              {globalError && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber-400/35 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-100">
                  <span className="inline-flex items-center gap-2">
                    {globalRecoverable && !globalRecovery.exhausted && (
                      <RefreshCw className="h-3 w-3 animate-spin" aria-hidden="true" />
                    )}
                    {globalRecoverable && !globalRecovery.exhausted
                      ? `Reconnecting to server${globalRecovery.attempt > 0 ? ` (${globalRecovery.attempt}/${globalRecovery.maxAttempts})` : "..."} — showing last known cached scores.`
                      : "Refresh failed — showing last known cached scores."}
                  </span>
                  <button
                    type="button"
                    onClick={globalRecoverable ? globalRecovery.retryNow : () => void refreshGlobal(undefined, true)}
                    className="inline-flex items-center gap-1 font-semibold underline hover:text-white cursor-pointer"
                  >
                    <RefreshCw className="h-3 w-3" aria-hidden="true" /> Retry
                  </button>
                </div>
              )}
              {/* Priority 1: Fresh Verified Live Matches */}
              {liveGlobal.length > 0 && (
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-sm font-semibold uppercase tracking-wider text-emerald-300">
                      Live Matches ({liveGlobal.length})
                    </h3>
                    <Link to="/explore?status=live" className="text-xs text-kb-blue-soft hover:text-white">
                      View all
                    </Link>
                  </div>
                  <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                    {liveGlobal.slice(0, 6).map((m) => (
                      <GlobalMatchCard key={m.id} match={m} />
                    ))}
                  </div>
                </div>
              )}

              {/* Separate section for previously-live matches awaiting fresh confirmation (never moved to Completed) */}
              {overdueLiveGlobal.length > 0 && (
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h3 className="text-sm font-semibold uppercase tracking-wider text-amber-200">
                        Unconfirmed Live — Updates Delayed / Stale ({overdueLiveGlobal.length})
                      </h3>
                      <p className="mt-0.5 text-[11px] text-amber-200/80">
                        Last known match status: LIVE · Completion not confirmed. Awaiting fresh provider sync.
                      </p>
                    </div>
                    <Link to="/live" className="text-xs text-kb-blue-soft hover:text-white">
                      Open Live Scores &rarr;
                    </Link>
                  </div>
                  <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                    {overdueLiveGlobal.slice(0, 6).map((m) => (
                      <GlobalMatchCard key={m.id} match={m} />
                    ))}
                  </div>
                </div>
              )}

              {/* Promote Recent Completed Matches when no fresh live match is active */}
              {liveGlobal.length === 0 && completedGlobal.length > 0 && (
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-sm font-semibold uppercase tracking-wider text-kb-blue-soft">
                      Recent Completed Matches ({completedGlobal.length})
                    </h3>
                    <Link to="/results" className="text-xs text-kb-blue-soft hover:text-white">
                      All Results &rarr;
                    </Link>
                  </div>
                  <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                    {completedGlobal.slice(0, 9).map((m) => (
                      <GlobalMatchCard key={m.id} match={m} />
                    ))}
                  </div>
                </div>
              )}

              {/* Upcoming Matches */}
              {(upcomingGlobal.length > 0 || (liveGlobal.length === 0 && completedGlobal.length === 0)) && (
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-sm font-semibold uppercase tracking-wider text-kb-blue-soft">
                      Upcoming Matches ({upcomingGlobal.length})
                    </h3>
                    <Link to="/explore?status=upcoming" className="text-xs text-kb-blue-soft hover:text-white">
                      View all
                    </Link>
                  </div>
                  {upcomingGlobal.length === 0 ? (
                    <p className="glass-card rounded-2xl p-5 text-xs text-slate-400">
                      No matches are available for this filter right now.
                    </p>
                  ) : (
                    <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                      {upcomingGlobal
                        .slice()
                        .sort(
                          (a, b) =>
                            Number(a.home_team.is_placeholder || a.away_team.is_placeholder) -
                            Number(b.home_team.is_placeholder || b.away_team.is_placeholder),
                        )
                        .slice(0, 6)
                        .map((m) => (
                          <GlobalMatchCard key={m.id} match={m} />
                        ))}
                    </div>
                  )}
                </div>
              )}

              {/* Keep Recent Matches below Upcoming when Live Matches took top priority */}
              {liveGlobal.length > 0 && completedGlobal.length > 0 && (
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
                      Recent Matches ({completedGlobal.length})
                    </h3>
                    <Link to="/results" className="text-xs text-kb-blue-soft hover:text-white">
                      View all
                    </Link>
                  </div>
                  <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                    {completedGlobal.slice(0, 6).map((m) => (
                      <GlobalMatchCard key={m.id} match={m} />
                    ))}
                  </div>
                </div>
              )}

              {/* Keep abandoned / no-result fixtures strictly separated from completed results */}
              {abandonedGlobal.length > 0 && (
                <div className="space-y-3">
                  <h3 className="text-sm font-semibold uppercase tracking-wider text-amber-200">
                    Abandoned / No Result ({abandonedGlobal.length})
                  </h3>
                  <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                    {abandonedGlobal.slice(0, 3).map((m) => (
                      <GlobalMatchCard key={m.id} match={m} />
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {/* Capabilities */}
      <section className="grid gap-4 sm:grid-cols-3" aria-label="Platform capabilities">
        <div className="glass-card rounded-2xl p-5">
          <Activity className="h-5 w-5 text-kb-purple" aria-hidden="true" />
          <h3 className="mt-3 text-sm font-semibold text-white">IST-First Live Coverage</h3>
          <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
            Track live matches, upcoming fixtures, and completed results displayed in India Standard Time.
          </p>
        </div>
        <div className="glass-card rounded-2xl p-5">
          <Sparkles className="h-5 w-5 text-kb-blue-soft" aria-hidden="true" />
          <h3 className="mt-3 text-sm font-semibold text-white">Broadcast Analytics</h3>
          <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
            Explore innings comparisons, boundary splits, and over-by-over graphs grounded in match records.
          </p>
        </div>
        <div className="glass-card rounded-2xl p-5">
          <Trophy className="h-5 w-5 text-kb-blue" aria-hidden="true" />
          <h3 className="mt-3 text-sm font-semibold text-white">Scorecards &amp; Search</h3>
          <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
            Search international teams, IPL franchises, series, and historical ODI, Test, and T20 scorecards.
          </p>
        </div>
      </section>

      {globalData && (
        <footer className="text-center text-[11px] text-slate-500">
          <ProviderAttribution
            provider={globalData.provider_status.provider}
            attribution={globalData.provider_status.attribution}
          />
        </footer>
      )}
    </main>
  );
}
