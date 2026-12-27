import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Radio, RefreshCw } from "lucide-react";
import { GlobalMatchCard, isOverdueLive, isVerifiedLive } from "../components/GlobalMatchCard";
import { ProviderAttribution } from "../components/ProviderAttribution";
import { useAutoRefresh } from "../hooks/useAutoRefresh";
import { useRecoveryPoll } from "../hooks/useRecoveryPoll";
import {
  ApiError,
  fetchGlobalMatches,
  getRetryAfterDelayMs,
  isAbortError,
  isRecoverablePollingError,
} from "../services/api";
import { isMatchTodayIst } from "../utils/dateTimeIst";
import { mergeMatchListPreservingNewer } from "../utils/liveMatchMerge";
import type { GlobalMatchListResponse } from "../types/api";

const PAGE_SIZE = 200;

const CATEGORY_FILTERS = [
  ["all", "All"],
  ["international", "International"],
  ["franchise", "League"],
  ["domestic", "Domestic"],
  ["women", "Women's Cricket"],
] as const;

const FORMAT_FILTERS = [
  ["all", "All Formats"],
  ["TEST", "Test"],
  ["ODI", "ODI"],
  ["T20", "T20 / T20I"],
  ["LIST_A", "List A"],
  ["T10", "T10"],
  ["OTHER", "Other"],
] as const;

function parsePositivePage(raw: string | null): number {
  const parsed = Number(raw);
  return Number.isInteger(parsed) && parsed >= 1 ? parsed : 1;
}

export function LiveScoresPage({
  mode,
}: {
  mode: "live" | "schedule" | "results";
}) {
  const [searchParams, setSearchParams] = useSearchParams();
  const [category, setCategory] = useState(searchParams.get("category") ?? "all");
  const [format, setFormat] = useState(searchParams.get("format") ?? "all");
  const [dateFrom, setDateFrom] = useState(searchParams.get("date_from") ?? "");
  const [dateTo, setDateTo] = useState(searchParams.get("date_to") ?? "");
  const [page, setPage] = useState(() => parsePositivePage(searchParams.get("page")));
  const [data, setData] = useState<GlobalMatchListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorRecoverable, setErrorRecoverable] = useState(false);
  const [retryMinDelayMs, setRetryMinDelayMs] = useState(0);
  const requestEpochRef = useRef(0);

  useEffect(() => {
    setPage(1);
  }, [mode]);

  const statusQuery =
    mode === "schedule" ? "upcoming" : mode === "results" ? "recent" : undefined;

  const loadScoreboard = useCallback(
    async (signal?: AbortSignal, silent = false) => {
      const myEpoch = silent ? requestEpochRef.current : ++requestEpochRef.current;
      if (silent) setRefreshing(true);
      else setLoading(true);
      try {
        const res = await fetchGlobalMatches(
          {
            status: statusQuery,
            category,
            format,
            date_from: mode === "results" && dateFrom ? dateFrom : undefined,
            date_to: mode === "results" && dateTo ? dateTo : undefined,
            page,
            page_size: PAGE_SIZE,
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
      } catch (err: unknown) {
        if (isAbortError(err) || requestEpochRef.current !== myEpoch) return;
        const recoverable = isRecoverablePollingError(err);
        setErrorRecoverable(recoverable);
        setRetryMinDelayMs(getRetryAfterDelayMs(err) ?? 0);
        // Retain last valid cached scores on transient refresh failure.
        setError(
          err instanceof ApiError && err.status === 429
            ? "Rate limited — retrying shortly while showing cached scores."
            : recoverable
              ? "Reconnecting to cricket scoreboard..."
              : "Unable to load cricket scoreboard right now.",
        );
      } finally {
        if (requestEpochRef.current === myEpoch) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    [statusQuery, category, format, mode, dateFrom, dateTo, page],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadScoreboard(controller.signal, false);
    const next = new URLSearchParams();
    if (category !== "all") next.set("category", category);
    if (format !== "all") next.set("format", format);
    if (mode === "results" && dateFrom) next.set("date_from", dateFrom);
    if (mode === "results" && dateTo) next.set("date_to", dateTo);
    if (page > 1) next.set("page", String(page));
    setSearchParams(next, { replace: true });
    return () => controller.abort();
  }, [category, format, mode, dateFrom, dateTo, page, loadScoreboard, setSearchParams]);

  const rows = data?.matches ?? [];
  const totalMatches = data?.total ?? rows.length;
  const pageSizeUsed = data?.page_size ?? PAGE_SIZE;
  const totalPages = Math.max(1, Math.ceil(totalMatches / pageSizeUsed));
  const rangeStart = totalMatches === 0 ? 0 : (page - 1) * pageSizeUsed + 1;
  const rangeEnd = Math.min(totalMatches, rangeStart + rows.length - 1);
  const liveRows = rows.filter((m) => isVerifiedLive(m));
  const overdueLiveRows = rows.filter((m) => isOverdueLive(m));

  useAutoRefresh({
    enabled: data?.provider_status.status !== "not_configured" && !error,
    intervalMs:
      mode === "live" || liveRows.length > 0 || overdueLiveRows.length > 0
        ? 15_000
        : 300_000,
    onRefresh: () => loadScoreboard(undefined, true),
  });

  const recovery = useRecoveryPoll({
    active: Boolean(error && errorRecoverable),
    minDelayMs: retryMinDelayMs,
    onRetry: () => loadScoreboard(undefined, Boolean(data)),
  });
  const upcomingRows = rows.filter((m) => m.match_status === "upcoming");
  const recentRows = rows.filter((m) => m.match_status === "completed");
  const disruptedRows = rows.filter(
    (m) => m.match_status === "abandoned" || m.match_status === "postponed",
  );

  const meta =
    mode === "live"
      ? {
          title: "Live Cricket Scores",
          subtitle:
            "Verified live matches only — stale or contradictory records are never shown as live.",
        }
      : mode === "schedule"
        ? {
            title: "Cricket Schedule & Upcoming Fixtures",
            subtitle:
              "Confirmed scheduled fixtures listed ahead of TBD knockout placeholders.",
          }
        : {
            title: "Recent Cricket Results",
            subtitle:
              "Verified completed results and abandoned fixtures paginated from synced provider data.",
          };

  return (
    <main className="mx-auto w-full max-w-7xl space-y-6 overflow-x-hidden px-4 py-8 sm:px-6">
      <section className="glass-panel space-y-4 rounded-3xl p-6 sm:p-8">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft">
              <Radio className="h-3.5 w-3.5 text-kb-purple" aria-hidden="true" />
              Live Cricket Scoreboard · IST (Asia/Kolkata)
            </p>
            <h1 className="mt-1 text-2xl font-bold text-white sm:text-3xl">{meta.title}</h1>
            <p className="mt-1 text-xs text-slate-400">{meta.subtitle}</p>
          </div>
          {refreshing && (
            <span className="inline-flex items-center gap-1.5 rounded-full border border-kb-blue-soft/20 bg-kb-bg/70 px-3 py-1 text-[11px] text-kb-blue-soft">
              <RefreshCw className="h-3 w-3 animate-spin" aria-hidden="true" />
              Updating scores...
            </span>
          )}
        </div>

        <div className="flex flex-wrap gap-1.5">
          {CATEGORY_FILTERS.map(([val, label]) => (
            <button
              key={val}
              type="button"
              onClick={() => {
                setPage(1);
                setCategory(val);
              }}
              className={`rounded-xl px-3 py-1.5 text-xs font-semibold cursor-pointer ${
                category === val
                  ? "bg-gradient-to-r from-kb-purple to-kb-blue text-white"
                  : "border border-kb-blue-soft/15 bg-kb-bg/60 text-slate-300 hover:text-white"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap gap-1.5">
            {FORMAT_FILTERS.map(([val, label]) => (
              <button
                key={val}
                type="button"
                onClick={() => {
                  setPage(1);
                  setFormat(val);
                }}
                className={`rounded-lg px-2.5 py-1 text-[11px] font-medium cursor-pointer ${
                  format === val
                    ? "border border-kb-purple bg-kb-purple/25 text-white"
                    : "border border-kb-blue-soft/15 bg-kb-surface/50 text-slate-300 hover:text-white"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
          {data && totalMatches > 0 && (
            <p className="text-[11px] text-slate-400 tabular-nums">
              Showing {rangeStart}–{rangeEnd} of {totalMatches} matches
            </p>
          )}
        </div>

        {mode === "results" && (
          <div className="flex flex-wrap items-center gap-3 pt-1">
            <label htmlFor="results-date-from" className="inline-flex items-center gap-1.5 text-[11px] text-slate-400">
              <span>From</span>
              <input
                id="results-date-from"
                type="date"
                aria-label="Results from date"
                value={dateFrom}
                onChange={(e) => {
                  setPage(1);
                  setDateFrom(e.target.value);
                }}
                className="glass-input rounded-lg px-2.5 py-1 text-xs"
              />
            </label>
            <label htmlFor="results-date-to" className="inline-flex items-center gap-1.5 text-[11px] text-slate-400">
              <span>To</span>
              <input
                id="results-date-to"
                type="date"
                aria-label="Results to date"
                value={dateTo}
                onChange={(e) => {
                  setPage(1);
                  setDateTo(e.target.value);
                }}
                className="glass-input rounded-lg px-2.5 py-1 text-xs"
              />
            </label>
            {(dateFrom || dateTo) && (
              <button
                type="button"
                onClick={() => {
                  setPage(1);
                  setDateFrom("");
                  setDateTo("");
                }}
                className="rounded-lg border border-kb-blue-soft/20 px-2.5 py-1 text-[11px] text-kb-blue-soft hover:text-white cursor-pointer"
              >
                Clear dates &times;
              </button>
            )}
          </div>
        )}
      </section>

      {loading ? (
        <div className="grid gap-5 md:grid-cols-2 lg:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <div key={i} className="glass-card h-48 animate-pulse rounded-3xl" />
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
            onClick={errorRecoverable ? recovery.retryNow : () => void loadScoreboard(undefined, false)}
            className="inline-flex items-center gap-1.5 rounded-xl border border-current/40 px-3 py-1.5 text-xs font-semibold hover:bg-white/10 cursor-pointer"
          >
            <RefreshCw className="h-3 w-3" aria-hidden="true" /> Retry now
          </button>
        </div>
      ) : (
        <div className="space-y-8">
          {error && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber-400/35 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-100">
              <span className="inline-flex items-center gap-2">
                {errorRecoverable && !recovery.exhausted && (
                  <RefreshCw className="h-3 w-3 animate-spin" aria-hidden="true" />
                )}
                {errorRecoverable && !recovery.exhausted
                  ? `Reconnecting to server${recovery.attempt > 0 ? ` (${recovery.attempt}/${recovery.maxAttempts})` : "..."} — showing last known cached scores.`
                  : "Refresh failed — showing last known cached scores."}
              </span>
              <button
                type="button"
                onClick={errorRecoverable ? recovery.retryNow : () => void loadScoreboard(undefined, true)}
                className="inline-flex items-center gap-1 font-semibold underline hover:text-white cursor-pointer"
              >
                <RefreshCw className="h-3 w-3" aria-hidden="true" /> Retry
              </button>
            </div>
          )}
          {mode === "live" && (
            <section className="space-y-3">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-emerald-300">
                Live Matches ({liveRows.length})
              </h2>
              {liveRows.length === 0 ? (
                <p className="glass-card rounded-2xl p-6 text-xs text-slate-400">
                  {overdueLiveRows.length > 0
                    ? "No fresh, verified live matches are currently active for this filter — see unconfirmed live matches below."
                    : "No fresh, verified live matches are currently active for this filter."}
                </p>
              ) : (
                <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                  {liveRows.map((m) => (
                    <GlobalMatchCard key={m.id} match={m} />
                  ))}
                </div>
              )}
            </section>
          )}

          {mode === "live" && overdueLiveRows.length > 0 && (
            <section className="space-y-3">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-amber-200">
                Unconfirmed Live — Updates Delayed / Stale ({overdueLiveRows.length})
              </h2>
              <p className="text-[11px] text-amber-200/85">
                Last known match status: LIVE · Completion not confirmed. Showing last known scores
                and timestamps while awaiting fresh provider updates.
              </p>
              <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                {overdueLiveRows.map((m) => (
                  <GlobalMatchCard key={m.id} match={m} />
                ))}
              </div>
            </section>
          )}

          {(mode === "schedule" || (mode === "live" && upcomingRows.length > 0)) && (
            <section className="space-y-3">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-kb-blue-soft">
                Upcoming Fixtures ({upcomingRows.length})
              </h2>
              {upcomingRows.length === 0 ? (
                <p className="glass-card rounded-2xl p-6 text-xs text-slate-400">
                  No upcoming fixtures match this filter.
                </p>
              ) : (
                <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                  {upcomingRows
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
                    })
                    .map((m) => (
                      <GlobalMatchCard key={m.id} match={m} />
                    ))}
                </div>
              )}
            </section>
          )}

          {(mode === "results" || (mode === "live" && recentRows.length > 0)) && (
            <section className="space-y-3">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
                Recently Completed Matches ({recentRows.length})
              </h2>
              {recentRows.length === 0 ? (
                <p className="glass-card rounded-2xl p-6 text-xs text-slate-400">
                  No completed matches match this filter.
                </p>
              ) : (
                <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                  {recentRows.map((m) => (
                    <GlobalMatchCard key={m.id} match={m} />
                  ))}
                </div>
              )}
            </section>
          )}

          {disruptedRows.length > 0 && (
            <section className="space-y-3">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-amber-200">
                Abandoned / Postponed ({disruptedRows.length})
              </h2>
              <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
                {disruptedRows.map((m) => (
                  <GlobalMatchCard key={m.id} match={m} />
                ))}
              </div>
            </section>
          )}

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
        </div>
      )}

      <footer className="text-center text-[11px] text-slate-500">
        <ProviderAttribution
          provider={data?.provider_status.provider}
          attribution={data?.provider_status.attribution}
        />
      </footer>
    </main>
  );
}
