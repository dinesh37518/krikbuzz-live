import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  Activity,
  ArrowRight,
  Database,
  MapPin,
  Radio,
  Server,
  Sparkles,
  Trophy,
} from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { fetchHealth, fetchMatches } from "../services/api";
import type { HealthResponse, MatchSummary } from "../types/api";

type HealthState =
  | { kind: "checking" }
  | { kind: "reachable"; data: HealthResponse }
  | { kind: "offline" };

export function HomePage() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const [health, setHealth] = useState<HealthState>({ kind: "checking" });
  const [matches, setMatches] = useState<MatchSummary[]>([]);
  const [matchesLoading, setMatchesLoading] = useState(true);
  const [matchesError, setMatchesError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();

    fetchHealth(controller.signal)
      .then((data) => setHealth({ kind: "reachable", data }))
      .catch((error: unknown) => {
        if (error instanceof DOMException && error.name === "AbortError") {
          return;
        }
        setHealth({ kind: "offline" });
      });

    fetchMatches(controller.signal)
      .then((list) => {
        setMatches(list);
        setMatchesError(null);
      })
      .catch((error: unknown) => {
        if (error instanceof DOMException && error.name === "AbortError") {
          return;
        }
        setMatchesError("Unable to load live matches right now.");
      })
      .finally(() => setMatchesLoading(false));

    return () => controller.abort();
  }, []);

  const openMatch = (matchId: string) => {
    const target = `/matches/${encodeURIComponent(matchId)}`;
    if (user) {
      navigate(target);
    } else {
      navigate(`/login?redirect=${encodeURIComponent(target)}`);
    }
  };

  const apiLabel =
    health.kind === "checking"
      ? "Checking..."
      : health.kind === "reachable"
        ? `Reachable (${health.data.environment})`
        : "Offline";

  const databaseLabel =
    health.kind === "reachable"
      ? health.data.database === "connected"
        ? "Connected"
        : health.data.database === "not_configured"
          ? "Not configured"
          : "Configured (unverified)"
      : "Unavailable";

  return (
    <main className="mx-auto flex min-h-[calc(100vh-4rem)] w-full max-w-7xl flex-col gap-10 px-4 py-10 sm:px-6 sm:py-12">
      {/* Hero */}
      <section className="glass-panel relative overflow-hidden rounded-3xl p-7 sm:p-11">
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -top-28 -right-24 h-72 w-72 rounded-full bg-kb-purple/25 blur-3xl"
        />
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -bottom-28 -left-24 h-72 w-72 rounded-full bg-kb-blue/25 blur-3xl"
        />

        <div className="relative z-10 flex flex-col gap-8 lg:flex-row lg:items-end lg:justify-between">
          <div className="max-w-2xl space-y-4">
            <p className="inline-flex items-center gap-2 rounded-full border border-kb-blue-soft/25 bg-kb-surface/80 px-3.5 py-1 text-xs font-medium tracking-wide text-kb-blue-soft">
              <Radio className="h-3.5 w-3.5 text-kb-purple" aria-hidden="true" />
              Real-Time Match Centre &amp; Grounded AI
            </p>
            <h1 className="text-4xl font-bold tracking-tight text-white sm:text-5xl">
              Krikbuzz{" "}
              <span className="bg-gradient-to-r from-kb-purple via-kb-blue-soft to-kb-blue bg-clip-text text-transparent">
                Live
              </span>
            </h1>
            <p className="text-lg font-medium text-kb-blue-soft/95">
              Feel the Cricket. Live the Moment.
            </p>
            <p className="text-sm leading-relaxed text-slate-300">
              Follow persisted ball-by-ball scorecards with gap-free WebSocket replay,
              non-blocking AI commentary, grounded match Q&amp;A, over-run predictions,
              live leaderboards, and moderated fan chat.
            </p>
          </div>

          <dl className="grid shrink-0 grid-cols-2 gap-3 sm:gap-4">
            <div className="rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/70 px-4 py-3">
              <dt className="flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-wider text-slate-400">
                <Server className="h-3.5 w-3.5 text-kb-purple" aria-hidden="true" />
                Backend API
              </dt>
              <dd
                className="mt-1.5 text-xs font-semibold text-white sm:text-sm"
                data-testid="backend-status"
              >
                {apiLabel}
              </dd>
            </div>
            <div className="rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/70 px-4 py-3">
              <dt className="flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-wider text-slate-400">
                <Database className="h-3.5 w-3.5 text-kb-blue" aria-hidden="true" />
                Database
              </dt>
              <dd
                className="mt-1.5 text-xs font-semibold text-white sm:text-sm"
                data-testid="database-status"
              >
                {databaseLabel}
              </dd>
            </div>
          </dl>
        </div>
      </section>

      {/* Live & Upcoming Matches */}
      <section className="space-y-5" aria-labelledby="matches-heading">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h2 id="matches-heading" className="text-xl font-semibold text-white sm:text-2xl">
              Live &amp; Persisted Matches
            </h2>
            <p className="mt-1 text-xs text-slate-400 sm:text-sm">
              Scores are derived strictly from persisted PostgreSQL ball records.
            </p>
          </div>
          {!user && (
            <span className="text-xs text-kb-blue-soft/85">
              Sign in when entering a match centre to join live chat &amp; predictions.
            </span>
          )}
        </div>

        {matchesLoading ? (
          <div className="grid gap-5 md:grid-cols-2">
            {[0, 1].map((idx) => (
              <div
                key={idx}
                className="glass-card h-52 animate-pulse rounded-3xl border border-kb-blue-soft/10 p-6"
              />
            ))}
          </div>
        ) : matchesError ? (
          <div className="glass-card rounded-2xl border border-rose-500/30 p-6 text-sm text-rose-200">
            {matchesError}
          </div>
        ) : matches.length === 0 ? (
          <div className="glass-card rounded-2xl p-8 text-center text-sm text-slate-300">
            No matches are currently available in the database.
          </div>
        ) : (
          <div className="grid gap-5 md:grid-cols-2">
            {matches.map((match) => {
              const isLive = match.match_status === "live";
              return (
                <button
                  key={match.id}
                  type="button"
                  onClick={() => openMatch(match.id)}
                  className="glass-card group relative flex w-full flex-col justify-between overflow-hidden rounded-3xl p-6 text-left transition duration-200 hover:-translate-y-0.5 hover:border-kb-purple/55 hover:shadow-xl hover:shadow-kb-purple/15 focus:outline-none focus-visible:ring-2 focus-visible:ring-kb-purple cursor-pointer"
                >
                  <div className="flex items-center justify-between gap-3">
                    <span className="truncate text-xs font-medium text-kb-blue-soft/90">
                      {match.competition_name}
                    </span>
                    <span
                      className={`inline-flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold uppercase tracking-wide ${
                        isLive
                          ? "border border-emerald-400/35 bg-emerald-500/15 text-emerald-300"
                          : match.match_status === "completed"
                            ? "border border-slate-400/30 bg-slate-500/15 text-slate-300"
                            : "border border-kb-blue-soft/30 bg-kb-blue/15 text-kb-blue-soft"
                      }`}
                    >
                      {isLive && (
                        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-emerald-400" />
                      )}
                      {match.match_status}
                    </span>
                  </div>

                  <div className="my-5 flex items-center justify-between gap-4">
                    <div className="space-y-2">
                      <div className="flex items-center gap-2.5">
                        <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl border border-kb-purple/40 bg-kb-purple/15 text-[11px] font-bold text-white">
                          {match.home_team.short_name}
                        </span>
                        <span className="text-base font-semibold text-white">
                          {match.home_team.name}
                        </span>
                      </div>
                      <div className="flex items-center gap-2.5">
                        <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl border border-kb-blue/40 bg-kb-blue/15 text-[11px] font-bold text-white">
                          {match.away_team.short_name}
                        </span>
                        <span className="text-base font-semibold text-slate-200">
                          {match.away_team.name}
                        </span>
                      </div>
                    </div>

                    <div className="text-right tabular-nums">
                      <div className="text-3xl font-bold tracking-tight text-white">
                        {match.score}/{match.wickets}
                      </div>
                      <div className="mt-0.5 text-xs font-medium text-kb-blue-soft">
                        {match.overs} ov &middot; CRR {match.run_rate.toFixed(2)}
                      </div>
                      {match.batting_team && (
                        <div className="mt-1 text-[11px] text-slate-400">
                          Batting: {match.batting_team.short_name}
                        </div>
                      )}
                    </div>
                  </div>

                  <div className="flex items-center justify-between border-t border-kb-blue-soft/10 pt-3.5 text-xs text-slate-400">
                    <span className="inline-flex items-center gap-1.5 truncate">
                      <MapPin className="h-3.5 w-3.5 shrink-0 text-kb-purple" aria-hidden="true" />
                      {match.venue}
                    </span>
                    <span className="inline-flex shrink-0 items-center gap-1 font-semibold text-kb-blue-soft transition group-hover:translate-x-0.5 group-hover:text-white">
                      {user ? "Enter Match Centre" : "Sign in to Enter"}
                      <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                    </span>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </section>

      {/* Feature Highlights */}
      <section className="grid gap-4 sm:grid-cols-3" aria-label="Platform capabilities">
        <div className="glass-card rounded-2xl p-5">
          <Activity className="h-5 w-5 text-kb-purple" aria-hidden="true" />
          <h3 className="mt-3 text-sm font-semibold text-white">Gap-Free Live Replay</h3>
          <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
            Sequence-numbered WebSocket delivery recovers every missed ball on reconnect with zero duplicates.
          </p>
        </div>
        <div className="glass-card rounded-2xl p-5">
          <Sparkles className="h-5 w-5 text-kb-blue-soft" aria-hidden="true" />
          <h3 className="mt-3 text-sm font-semibold text-white">Grounded AI Insights</h3>
          <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
            One-line commentary and Ask the Match Q&amp;A run strictly from verified PostgreSQL match state.
          </p>
        </div>
        <div className="glass-card rounded-2xl p-5">
          <Trophy className="h-5 w-5 text-kb-blue" aria-hidden="true" />
          <h3 className="mt-3 text-sm font-semibold text-white">Over Predictions &amp; Chat</h3>
          <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
            Lock next-over run predictions, climb the server-scored leaderboard, and chat with moderation.
          </p>
        </div>
      </section>
    </main>
  );
}
