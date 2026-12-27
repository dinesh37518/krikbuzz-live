import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, Search, User, Users } from "lucide-react";
import { PlayerAvatar, TeamIdentityBadge } from "../components/CricketEntityMedia";
import {
  getCanonicalFranchiseByIdOrAlias,
  lookupVerifiedPlayerPhoto,
  resolveTeamIdentity,
  searchCanonicalFranchises,
  type FranchiseIdentityEntry,
} from "../services/cricketIdentity";
import { GlobalMatchCard } from "../components/GlobalMatchCard";
import {
  fetchPlayerProfile,
  fetchPlayersList,
  fetchTeamProfile,
  fetchTeamsList,
} from "../services/api";
import type { PlayerRecord, TeamListItem, TeamProfile } from "../types/api";

function franchiseToTeamItem(entry: FranchiseIdentityEntry): TeamListItem {
  return {
    id: entry.canonicalId,
    name: entry.canonicalName,
    short_name: entry.shortCode,
    logo_url: null,
    entity_type: "franchise_team",
    country: entry.country,
    competition: entry.competition,
    directory_only: true,
    is_womens: false,
    categories: ["franchise"],
    formats: ["T20"],
    series: [entry.competition],
    match_count: 0,
    live_count: 0,
    upcoming_count: 0,
    completed_count: 0,
    wins_in_synced: 0,
    provider: "canonical",
    attribution: "Canonical franchise profile",
  };
}

function franchiseToTeamProfile(entry: FranchiseIdentityEntry): TeamProfile {
  return {
    ...franchiseToTeamItem(entry),
    recent_matches: [],
    upcoming_matches: [],
    observed_players: [],
    stats_scope_note: "No matches for this franchise are in the current synced feed.",
    rankings_available: false,
    rankings_note: "Team rankings are not available.",
  };
}

export function TeamsPage() {
  const [teams, setTeams] = useState<TeamListItem[]>([]);
  const [scopeNote, setScopeNote] = useState("");
  const [q, setQ] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    const trimmed = q.trim();
    const t = window.setTimeout(() => {
      setLoading(true);
      const mergeDirectory = (serverTeams: TeamListItem[]) => {
        if (!trimmed) return serverTeams;
        const out = [...serverTeams];
        const seen = new Set(out.map((item) => item.id));
        for (const entry of searchCanonicalFranchises(trimmed)) {
          if (seen.has(entry.canonicalId)) continue;
          seen.add(entry.canonicalId);
          out.push(franchiseToTeamItem(entry));
        }
        return out;
      };
      fetchTeamsList(q, controller.signal, Boolean(trimmed))
        .then((res) => {
          setTeams(mergeDirectory(res.teams));
          setScopeNote(res.scope_note);
        })
        .catch(() => setTeams(mergeDirectory([])))
        .finally(() => setLoading(false));
    }, 200);
    return () => {
      window.clearTimeout(t);
      controller.abort();
    };
  }, [q]);

  return (
    <main className="mx-auto w-full max-w-7xl space-y-6 overflow-x-hidden px-4 py-8 sm:px-6">
      <section className="glass-panel space-y-4 rounded-3xl p-6 sm:p-8">
        <div>
          <p className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft">
            <Users className="h-3.5 w-3.5 text-kb-purple" />
            Teams Directory
          </p>
          <h1 className="mt-1 text-2xl font-bold text-white sm:text-3xl">Cricket Teams</h1>
          <p className="mt-1 text-xs text-slate-400">{scopeNote || "Derived from synced real matches."}</p>
        </div>
        <label htmlFor="teams-search" className="relative block max-w-md">
          <Search className="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-slate-400" />
          <input
            id="teams-search"
            name="q"
            type="text"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search team name or code..."
            className="glass-input w-full rounded-xl py-2 pr-3.5 pl-10 text-xs"
          />
        </label>
      </section>

      {loading ? (
        <div className="glass-card h-36 animate-pulse rounded-3xl" />
      ) : teams.length === 0 ? (
        <div className="glass-card rounded-2xl p-8 text-center text-sm text-slate-300">
          No teams matched your search in synced matches.
        </div>
      ) : (
        <div className="grid min-w-0 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {teams.map((t) => {
            const ident = resolveTeamIdentity(t, {
              category: t.categories.includes("franchise")
                ? "franchise"
                : t.categories.includes("international")
                  ? "international"
                  : "domestic",
            });
            return (
            <Link
              key={t.id}
              to={`/teams/${encodeURIComponent(t.id)}`}
              className="glass-card flex items-center gap-3.5 rounded-3xl p-5 transition hover:-translate-y-0.5 hover:border-kb-purple/55"
            >
              <TeamIdentityBadge
                team={t}
                category={ident.entityType === "franchise_team" ? "franchise" : ident.entityType === "national_team" ? "international" : "domestic"}
                sourceAttribution={t.attribution}
                size="lg"
              />
              <div className="min-w-0">
                <p className="truncate text-sm font-semibold text-white">{t.name}</p>
                <p className="text-[11px] text-slate-400">
                  {ident.entityType === "national_team" && ident.country
                    ? `National · ${ident.country}`
                    : ident.entityType === "franchise_team"
                      ? `${t.competition ?? ident.competition ?? "Franchise"}${t.competition || ident.competition ? " Franchise" : ""}${t.country ?? ident.country ? ` · ${t.country ?? ident.country}` : ""}`
                      : "Domestic"}{" "}
                  ·{" "}
                  {t.directory_only || t.match_count === 0
                    ? "Franchise profile"
                    : `${t.match_count} match${t.match_count === 1 ? "" : "es"}`}
                </p>
              </div>
            </Link>
            );
          })}
        </div>
      )}
    </main>
  );
}

export function TeamProfilePage() {
  const { teamId = "" } = useParams<{ teamId: string }>();
  const [team, setTeam] = useState<TeamProfile | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    fetchTeamProfile(teamId, controller.signal)
      .then((res) => setTeam(res))
      .catch(() => {
        const canonical = getCanonicalFranchiseByIdOrAlias(teamId);
        setTeam(canonical ? franchiseToTeamProfile(canonical) : null);
      })
      .finally(() => setLoading(false));
    return () => controller.abort();
  }, [teamId]);

  if (loading) {
    return <main className="mx-auto max-w-6xl px-4 py-12 text-sm text-kb-blue-soft">Loading team profile...</main>;
  }
  if (!team) {
    return (
      <main className="mx-auto max-w-3xl space-y-4 px-4 py-12">
        <div className="glass-panel rounded-3xl p-8 text-sm text-rose-200">Team not found in synced matches.</div>
        <Link to="/teams" className="inline-flex items-center gap-1.5 text-xs text-kb-blue-soft">
          <ArrowLeft className="h-3.5 w-3.5" /> Back to Teams
        </Link>
      </main>
    );
  }

  return (
    <main className="mx-auto w-full max-w-7xl space-y-6 overflow-x-hidden px-4 py-8 sm:px-6">
      <Link to="/teams" className="inline-flex items-center gap-1.5 text-xs text-kb-blue-soft hover:text-white">
        <ArrowLeft className="h-3.5 w-3.5" /> All Teams
      </Link>
      <section className="glass-panel space-y-3 rounded-3xl p-6 sm:p-8">
        <div className="flex flex-wrap items-center gap-4">
          <TeamIdentityBadge team={team} sourceAttribution={team.attribution} size="lg" />
          <div>
            <h1 className="text-2xl font-bold text-white sm:text-3xl">{team.name}</h1>
            <p className="text-xs text-kb-blue-soft">
              {team.entity_type === "national_team" && team.country
                ? `National team · ${team.country}`
                : team.entity_type === "franchise_team"
                  ? `${team.competition ? `${team.competition} Franchise` : "Franchise team"}${team.country ? ` · ${team.country}` : ""}`
                  : "Domestic / regional team"}
            </p>
          </div>
        </div>
        <p className="text-xs text-amber-200/90">
          {team.directory_only || team.match_count === 0
            ? "No matches for this franchise are in the current synced feed."
            : team.stats_scope_note}
        </p>
      </section>

      {!team.directory_only && team.match_count > 0 && team.observed_players.length > 0 && (
        <section className="glass-card space-y-3 rounded-3xl p-6">
          <h2 className="text-sm font-semibold text-white">Players Observed in Match Scorecards</h2>
          <div className="flex flex-wrap gap-2">
            {team.observed_players.map((p) => (
              <Link
                key={p.id}
                to={`/players/${encodeURIComponent(p.id)}`}
                className="inline-flex items-center gap-2 rounded-xl border border-kb-blue-soft/20 bg-kb-bg/60 px-3 py-1 text-xs text-kb-blue-soft hover:text-white"
              >
                <PlayerAvatar name={p.name} photo={p.photo} size="sm" />
                <span>{p.name}</span>
              </Link>
            ))}
          </div>
        </section>
      )}

      {!team.directory_only && team.upcoming_matches.length > 0 && (
        <section className="space-y-3">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-kb-blue-soft">
            Upcoming Matches ({team.upcoming_matches.length})
          </h2>
          <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
            {team.upcoming_matches.map((m) => (
              <GlobalMatchCard key={m.id} match={m} />
            ))}
          </div>
        </section>
      )}

      {!team.directory_only && team.recent_matches.length > 0 && (
        <section className="space-y-3">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
            Recent / Live Matches ({team.recent_matches.length})
          </h2>
          <div className="grid min-w-0 gap-5 md:grid-cols-2 lg:grid-cols-3">
            {team.recent_matches.map((m) => (
              <GlobalMatchCard key={m.id} match={m} />
            ))}
          </div>
        </section>
      )}
    </main>
  );
}

export function PlayersPage() {
  const [players, setPlayers] = useState<PlayerRecord[]>([]);
  const [cachedCount, setCachedCount] = useState(0);
  const [note, setNote] = useState("");
  const [q, setQ] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    const t = window.setTimeout(() => {
      setLoading(true);
      fetchPlayersList(q, controller.signal)
        .then((res) => {
          setPlayers(res.players);
          setCachedCount(res.cached_scorecards_count);
          setNote(res.note);
        })
        .catch(() => setPlayers([]))
        .finally(() => setLoading(false));
    }, 200);
    return () => {
      window.clearTimeout(t);
      controller.abort();
    };
  }, [q]);

  return (
    <main className="mx-auto w-full max-w-7xl space-y-6 overflow-x-hidden px-4 py-8 sm:px-6">
      <section className="glass-panel space-y-4 rounded-3xl p-6 sm:p-8">
        <div>
          <p className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft">
            <User className="h-3.5 w-3.5 text-kb-purple" />
            Players Directory (Cached Scorecards Only)
          </p>
          <h1 className="mt-1 text-2xl font-bold text-white sm:text-3xl">Cricket Players</h1>
          <p className="mt-1 text-xs text-slate-400">
            {note && !/quota|free[- ]tier|10-hit/i.test(note)
              ? note
              : "Players and match figures reflect loaded match scorecards only — not complete career records."}{" "}
            ({cachedCount} scorecards loaded)
          </p>
        </div>
        <label htmlFor="players-search" className="relative block max-w-md">
          <Search className="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-slate-400" />
          <input
            id="players-search"
            name="q"
            type="text"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search player name..."
            className="glass-input w-full rounded-xl py-2 pr-3.5 pl-10 text-xs"
          />
        </label>
      </section>

      {loading ? (
        <div className="glass-card h-36 animate-pulse rounded-3xl" />
      ) : players.length === 0 ? (
        <div className="glass-card rounded-2xl p-8 text-center text-sm text-slate-300">
          {cachedCount === 0
            ? "Player profiles appear here once a match scorecard has been opened."
            : "No players matched your search."}
        </div>
      ) : (
        <div className="grid min-w-0 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {players.map((p) => (
            <Link
              key={p.id}
              to={`/players/${encodeURIComponent(p.id)}`}
              className="glass-card flex items-center gap-3.5 rounded-3xl p-5 transition hover:-translate-y-0.5 hover:border-kb-purple/55"
            >
              <PlayerAvatar name={p.name} sourceAttribution={p.attribution} photo={p.photo} size="lg" />
              <div className="min-w-0 space-y-1">
                <p className="truncate text-sm font-semibold text-white">{p.name}</p>
                <p className="text-xs text-kb-blue-soft tabular-nums">
                  {p.runs} runs · {p.wickets} wkts · {p.matches_in_cache} match{p.matches_in_cache === 1 ? "" : "es"}
                </p>
                <p className="text-[10px] text-slate-500">{p.attribution}</p>
              </div>
            </Link>
          ))}
        </div>
      )}
    </main>
  );
}

export function PlayerProfilePage() {
  const { playerId = "" } = useParams<{ playerId: string }>();
  const [player, setPlayer] = useState<PlayerRecord | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    fetchPlayerProfile(playerId, controller.signal)
      .then((res) => setPlayer(res))
      .catch(() => setPlayer(null))
      .finally(() => setLoading(false));
    return () => controller.abort();
  }, [playerId]);

  if (loading) {
    return <main className="mx-auto max-w-6xl px-4 py-12 text-sm text-kb-blue-soft">Loading player profile...</main>;
  }
  if (!player) {
    return (
      <main className="mx-auto max-w-3xl space-y-4 px-4 py-12">
        <div className="glass-panel rounded-3xl p-8 text-sm text-rose-200">
          Player not found in cached scorecards. Krikbuzz Live does not fabricate career profiles.
        </div>
        <Link to="/players" className="inline-flex items-center gap-1.5 text-xs text-kb-blue-soft">
          <ArrowLeft className="h-3.5 w-3.5" /> Back to Players
        </Link>
      </main>
    );
  }

  return (
    <main className="mx-auto w-full max-w-5xl space-y-6 px-4 py-8 sm:px-6">
      <Link to="/players" className="inline-flex items-center gap-1.5 text-xs text-kb-blue-soft hover:text-white">
        <ArrowLeft className="h-3.5 w-3.5" /> All Players
      </Link>
      <section className="glass-panel space-y-4 rounded-3xl p-6 sm:p-8">
        <div className="flex flex-wrap items-center gap-4">
          <PlayerAvatar name={player.name} sourceAttribution={player.attribution} photo={player.photo} size="lg" />
          <div>
            <h1 className="text-2xl font-bold text-white sm:text-3xl">{player.name}</h1>
            <p className="text-[11px] text-slate-400">
              Match-derived profile ({player.matches_in_cache} loaded match{player.matches_in_cache === 1 ? "" : "es"}) · {player.attribution}
            </p>
            {(() => {
              const photo = player.photo ?? lookupVerifiedPlayerPhoto(player.name);
              if (!photo) return null;
              return (
                <p className="mt-1 text-[10px] text-slate-400">
                  Photo:{" "}
                  <a
                    href={photo.source_page_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-kb-blue-soft underline hover:text-white"
                  >
                    {photo.source_name}
                  </a>{" "}
                  · {photo.artist} ·{" "}
                  {photo.license_url ? (
                    <a
                      href={photo.license_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-kb-blue-soft underline hover:text-white"
                    >
                      {photo.license_name}
                    </a>
                  ) : (
                    photo.license_name
                  )}
                </p>
              );
            })()}
          </div>
        </div>
        <p className="text-xs text-amber-200/90">{player.scope_note}</p>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 tabular-nums">
          <div className="rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/60 p-4">
            <p className="text-[11px] text-slate-400">Runs (cached)</p>
            <p className="mt-1 text-xl font-bold text-white">{player.runs}</p>
          </div>
          <div className="rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/60 p-4">
            <p className="text-[11px] text-slate-400">Strike Rate</p>
            <p className="mt-1 text-xl font-bold text-white">
              {player.strike_rate !== null ? player.strike_rate.toFixed(1) : "–"}
            </p>
          </div>
          <div className="rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/60 p-4">
            <p className="text-[11px] text-slate-400">Wickets (cached)</p>
            <p className="mt-1 text-xl font-bold text-white">{player.wickets}</p>
          </div>
          <div className="rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/60 p-4">
            <p className="text-[11px] text-slate-400">Best Bowling</p>
            <p className="mt-1 text-xl font-bold text-white">{player.best_bowling ?? "–"}</p>
          </div>
        </div>
      </section>

      <section className="glass-card space-y-3 rounded-3xl p-6">
        <h2 className="text-sm font-semibold text-white">Cached Scorecard Appearances</h2>
        <ul className="space-y-2 text-xs">
          {player.recent_performances.map((perf, idx) => (
            <li key={idx} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-kb-blue-soft/10 bg-kb-bg/60 px-3 py-2">
              <span className="text-slate-300">
                <strong className="capitalize text-kb-blue-soft">{perf.type}</strong> · {perf.inning}
              </span>
              <span className="tabular-nums text-white">{perf.summary}</span>
            </li>
          ))}
        </ul>
      </section>
    </main>
  );
}
