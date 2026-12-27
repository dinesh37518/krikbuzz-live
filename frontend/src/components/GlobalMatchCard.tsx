import { Link } from "react-router-dom";
import { ArrowRight, Calendar, Clock, MapPin } from "lucide-react";
import { TeamIdentityBadge } from "./CricketEntityMedia";
import {
  formatMatchDateTimeIst,
  formatMatchTimeIst,
  getSeriesMatchLabel,
  isMatchTodayIst,
} from "../utils/dateTimeIst";
import {
  computeCurrentRunRate,
  formatProviderAgeLabel,
  getScoreAvailabilityState,
  hasValidScoreData,
  isInningsCompleted,
} from "../utils/liveMatchMerge";
import type { ExternalMatch, ExternalTeam } from "../types/api";

export function displayFormatLabel(fmt: ExternalMatch["match_format"]): string {
  return fmt === "LIST_A" ? "List A" : fmt;
}

export function statusBadgeClasses(status: ExternalMatch["match_status"]): string {
  switch (status) {
    case "live":
      return "border border-emerald-400/35 bg-emerald-500/15 text-emerald-300";
    case "completed":
      return "border border-slate-400/30 bg-slate-500/15 text-slate-300";
    case "abandoned":
    case "postponed":
      return "border border-amber-400/35 bg-amber-500/15 text-amber-200";
    case "unknown":
      return "border border-dashed border-slate-400/35 bg-slate-500/10 text-slate-300";
    default:
      return "border border-kb-blue-soft/30 bg-kb-blue/15 text-kb-blue-soft";
  }
}

export function formatLocalDateTime(iso: string | null): string | null {
  return formatMatchTimeIst(iso);
}

export function resolveTeamScores(
  homeTeam: ExternalTeam,
  awayTeam: ExternalTeam,
  scores: ExternalMatch["scores"],
): { homeScores: ExternalMatch["scores"]; awayScores: ExternalMatch["scores"] } {
  const homeScores: ExternalMatch["scores"] = [];
  const awayScores: ExternalMatch["scores"] = [];
  const homeName = homeTeam.name.trim().toLowerCase();
  const awayName = awayTeam.name.trim().toLowerCase();
  const homeValid = !homeTeam.is_placeholder && homeName.length > 0;
  const awayValid = !awayTeam.is_placeholder && awayName.length > 0;

  const matchSingle = (label: string): "home" | "away" | null => {
    if (homeValid && label === homeName) return "home";
    if (awayValid && label === awayName) return "away";
    const homeStarts = homeValid && label.startsWith(homeName);
    const awayStarts = awayValid && label.startsWith(awayName);
    if (homeStarts && awayStarts) return homeName.length >= awayName.length ? "home" : "away";
    if (homeStarts) return "home";
    if (awayStarts) return "away";
    return null;
  };

  let matchedAny = false;
  const deferredComma: Array<{ score: ExternalMatch["scores"][number]; parts: string[] }> = [];

  // Pass 1: assign unambiguous single-team inning labels first.
  for (const score of scores) {
    const rawPrefix = score.inning
      .replace(/\s+inning(?:s)?\s*\d*.*$/i, "")
      .trim()
      .toLowerCase();
    if (rawPrefix.includes(",")) {
      deferredComma.push({
        score,
        parts: rawPrefix.split(",").map((p) => p.trim()).filter(Boolean),
      });
      continue;
    }
    const target = matchSingle(rawPrefix);
    if (target === "home") {
      matchedAny = true;
      homeScores.push(score);
    } else if (target === "away") {
      matchedAny = true;
      awayScores.push(score);
    }
  }

  // Pass 2: assign CricketData comma-joined 2nd-inning labels (e.g. "Gujarat,Hyderabad Inning 1")
  // preferring the candidate team that does not already have an inning assigned.
  for (const { score, parts } of deferredComma) {
    const candidates = parts
      .map((p) => matchSingle(p))
      .filter((t): t is "home" | "away" => t !== null);
    let target: "home" | "away" | null = null;
    if (candidates.includes("home") && candidates.includes("away")) {
      if (homeScores.length === 0 && awayScores.length > 0) target = "home";
      else if (awayScores.length === 0 && homeScores.length > 0) target = "away";
      else target = candidates[0] ?? null;
    } else {
      target = candidates[0] ?? null;
    }
    if (target === "home") {
      matchedAny = true;
      homeScores.push(score);
    } else if (target === "away") {
      matchedAny = true;
      awayScores.push(score);
    }
  }

  if (!matchedAny && scores.length > 0) {
    if (scores[0]) homeScores.push(scores[0]);
    if (scores[1]) awayScores.push(scores[1]);
  }
  return { homeScores, awayScores };
}

function renderTeamScores(
  entries: ExternalMatch["scores"],
  toneClass: string,
  match: ExternalMatch,
) {
  if (entries.length === 0) return null;
  const isLiveMatch = match.match_status === "live";
  return (
    <span className={`ml-auto flex max-w-full flex-wrap justify-end gap-x-2 gap-y-1 text-right tabular-nums ${toneClass}`}>
      {entries.map((entry, idx) => {
        const completed = isInningsCompleted(entry, match.match_format);
        const crr =
          isLiveMatch && !completed
            ? computeCurrentRunRate(entry.runs, entry.overs)
            : null;
        return (
          <span
            key={`${entry.inning}-${idx}`}
            className="inline-flex flex-col items-end"
          >
            <span className="text-sm font-bold leading-tight whitespace-nowrap">
              {idx > 0 && <span className="mr-1 font-normal text-slate-500">&amp;</span>}
              {entry.runs ?? "–"}
              {entry.wickets !== null ? `/${entry.wickets}` : ""}
              {entry.overs ? (
                <span className="ml-1 text-[11px] font-normal text-kb-blue-soft">
                  ({entry.overs})
                </span>
              ) : null}
            </span>
            {crr !== null && (
              <span className="text-[10px] font-normal leading-tight text-slate-400">
                CRR {crr.toFixed(2)}
              </span>
            )}
          </span>
        );
      })}
    </span>
  );
}

export function formatAgeLabel(ageSeconds?: number | null): string | null {
  if (ageSeconds === null || ageSeconds === undefined || ageSeconds < 0) return null;
  if (ageSeconds < 60) return `${ageSeconds}s ago`;
  const mins = Math.floor(ageSeconds / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  return `${hrs}h ${mins % 60}m ago`;
}

export function isVerifiedLive(match: ExternalMatch): boolean {
  // Active LIVE requires authoritative confirmation AND fresh, non-stale data.
  return (
    match.match_status === "live" &&
    match.status_confidence !== "unverified" &&
    !match.is_stale &&
    match.freshness_status === "FRESH"
  );
}

export function isOverdueLive(match: ExternalMatch): boolean {
  // Previously-live match whose feed is delayed, stale, or lacks verified freshness.
  return (
    match.match_status === "live" &&
    match.status_confidence !== "unverified" &&
    !isVerifiedLive(match)
  );
}

export function getTrustBadge(match: ExternalMatch): {
  label: string;
  classes: string;
  pulse: boolean;
} {
  if (match.match_status === "live") {
    if (match.status_confidence === "unverified") {
      return {
        label: "STATUS UNVERIFIED",
        classes: "border border-dashed border-amber-300/40 bg-amber-500/10 text-amber-200",
        pulse: false,
      };
    }
    if (match.is_stale || match.freshness_status === "STALE") {
      return {
        label: "STALE",
        classes: "border border-amber-400/40 bg-amber-500/15 text-amber-200",
        pulse: false,
      };
    }
    if (match.freshness_status === "DELAYED") {
      return {
        label: "DELAYED",
        classes: "border border-amber-400/40 bg-amber-500/15 text-amber-200",
        pulse: false,
      };
    }
    if (match.freshness_status === "UNKNOWN") {
      return {
        label: "UPDATE UNKNOWN",
        classes: "border border-dashed border-kb-blue-soft/35 bg-kb-surface/70 text-kb-blue-soft",
        pulse: false,
      };
    }
    if (isVerifiedLive(match)) {
      if (!hasValidScoreData(match)) {
        return {
          label: "LIVE · NO SCORE",
          classes: "border border-dashed border-kb-blue-soft/40 bg-kb-surface/80 text-kb-blue-soft",
          pulse: false,
        };
      }
      return {
        label: "LIVE",
        classes: "border border-emerald-400/35 bg-emerald-500/15 text-emerald-300",
        pulse: true,
      };
    }
    return {
      label: "UPDATE UNKNOWN",
      classes: "border border-dashed border-kb-blue-soft/35 bg-kb-surface/70 text-kb-blue-soft",
      pulse: false,
    };
  }
  if (match.is_stale || match.freshness_status === "STALE") {
    return {
      label: "DATA STALE",
      classes: "border border-amber-400/40 bg-amber-500/15 text-amber-200",
      pulse: false,
    };
  }
  if (match.match_status === "unknown") {
    return {
      label: "STATUS UNVERIFIED",
      classes: "border border-dashed border-amber-300/40 bg-amber-500/10 text-amber-200",
      pulse: false,
    };
  }
  return {
    label: match.match_status.toUpperCase(),
    classes: statusBadgeClasses(match.match_status),
    pulse: false,
  };
}

export function GlobalMatchCard({ match }: { match: ExternalMatch }) {
  const trust = getTrustBadge(match);
  const isLive = isVerifiedLive(match);
  const hasScoreData = hasValidScoreData(match);
  const scoreState = getScoreAvailabilityState(match);
  const isDelayed = match.match_status === "live" && match.freshness_status === "DELAYED";
  const isStale = Boolean(match.is_stale || match.freshness_status === "STALE");
  const isTodayIst =
    (isLive ||
      match.match_status === "upcoming" ||
      match.match_status === "postponed") &&
    isMatchTodayIst(match.scheduled_at);
  const scheduledDisplay = formatMatchDateTimeIst(match.scheduled_at, {
    hasTime: match.scheduled_has_time !== false,
  });
  const seriesMatchLabel = getSeriesMatchLabel(match);
  const ageLabel = formatAgeLabel(match.data_age_seconds);
  const providerAgeLabel = formatProviderAgeLabel(match.provider_updated_at);
  const backendSyncedTime = formatMatchTimeIst(match.last_provider_fetch_at);
  const sourceUpdatedTime = !backendSyncedTime
    ? formatMatchTimeIst(match.source_updated_at)
    : null;
  const homeLabel = match.home_team.is_placeholder ? "To be confirmed" : match.home_team.name;
  const awayLabel = match.away_team.is_placeholder ? "To be confirmed" : match.away_team.name;
  const { homeScores, awayScores } = hasScoreData
    ? resolveTeamScores(match.home_team, match.away_team, match.scores)
    : { homeScores: [], awayScores: [] };

  return (
    <Link
      to={`/cricket/${encodeURIComponent(match.id)}`}
      className="glass-card group flex min-w-0 flex-col justify-between overflow-hidden rounded-3xl p-5 transition duration-200 hover:-translate-y-0.5 hover:border-kb-purple/55 hover:shadow-xl hover:shadow-kb-purple/15 focus:outline-none focus-visible:ring-2 focus-visible:ring-kb-purple"
    >
      <div className="space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="rounded-full border border-kb-blue-soft/20 bg-kb-surface/80 px-2 py-0.5 text-[10px] font-semibold text-kb-blue-soft">
              {displayFormatLabel(match.match_format)}
            </span>
            {match.category !== "other" && (
              <span className="rounded-full border border-kb-blue-soft/15 bg-kb-bg/60 px-2 py-0.5 text-[10px] capitalize text-slate-300">
                {match.category}
              </span>
            )}
            {match.is_womens && (
              <span className="rounded-full border border-pink-400/30 bg-pink-500/10 px-2 py-0.5 text-[10px] font-medium text-pink-200">
                Women
              </span>
            )}
          </div>
          <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
            {isTodayIst && (
              <span className="rounded-full border border-kb-blue-soft/45 bg-kb-blue/20 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-kb-blue-soft">
                TODAY
              </span>
            )}
            <span
              className={`inline-flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${trust.classes}`}
            >
              {trust.pulse && <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-emerald-400" />}
              {trust.label}
            </span>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {match.tournament_name ? (
            <p className="min-w-0 truncate text-xs font-medium text-kb-blue-soft/90">
              {match.tournament_name}
            </p>
          ) : (
            <p className="min-w-0 truncate text-xs font-medium text-kb-blue-soft/90">
              {match.name}
            </p>
          )}
          {seriesMatchLabel && (
            <span className="shrink-0 rounded-md border border-kb-purple/35 bg-kb-purple/15 px-1.5 py-0.5 text-[10px] font-semibold text-kb-blue-soft">
              {seriesMatchLabel}
            </span>
          )}
        </div>

        <div className="space-y-2.5 py-1">
          <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
            <div className="flex min-w-[8rem] flex-1 items-center gap-2.5">
              <TeamIdentityBadge
                team={match.home_team}
                category={match.category}
                sourceAttribution={match.provider === "sportscore" ? "SportScore" : "CricketData.org"}
              />
              <span
                className={`truncate text-sm font-semibold ${
                  match.home_team.is_placeholder ? "italic text-slate-400" : "text-white"
                }`}
              >
                {homeLabel}
              </span>
            </div>
            {renderTeamScores(homeScores, "text-white", match)}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
            <div className="flex min-w-[8rem] flex-1 items-center gap-2.5">
              <TeamIdentityBadge
                team={match.away_team}
                category={match.category}
                sourceAttribution={match.provider === "sportscore" ? "SportScore" : "CricketData.org"}
              />
              <span
                className={`truncate text-sm font-semibold ${
                  match.away_team.is_placeholder ? "italic text-slate-400" : "text-slate-200"
                }`}
              >
                {awayLabel}
              </span>
            </div>
            {renderTeamScores(awayScores, "text-slate-100", match)}
          </div>
        </div>

        {match.result_summary ? (
          <p className="text-xs font-medium text-emerald-300">{match.result_summary}</p>
        ) : match.status_text ? (
          /\b(?:gmt|utc)\b/i.test(match.status_text) && match.match_status === "upcoming" ? null : (
            <p className="text-xs text-slate-300">{match.status_text}</p>
          )
        ) : null}
        {scoreState === "live_no_score" && (
          <div className="space-y-0.5 rounded-lg border border-kb-blue-soft/25 bg-kb-surface/65 px-2.5 py-2 text-[10px] leading-snug text-slate-300">
            <p className="font-semibold uppercase tracking-wide text-kb-blue-soft">
              LIVE · SCORE NOT AVAILABLE
            </p>
            <p className="text-slate-400">
              Provider reports this match in progress, but has not supplied score or innings data yet.
            </p>
          </div>
        )}
        {(isDelayed || isStale) && match.match_status === "live" ? (
          <div className="space-y-0.5 rounded-lg border border-amber-400/30 bg-amber-500/10 px-2.5 py-1.5 text-[10px] leading-snug text-amber-100">
            <p className="font-semibold uppercase tracking-wide text-amber-200">
              Last known match status: LIVE
            </p>
            <p className="uppercase tracking-wide text-amber-200/90">
              Data status: {isStale ? "STALE" : "UPDATES DELAYED"} · Completion not confirmed
            </p>
            <p className="text-amber-100/80">
              {hasScoreData
                ? "Last known score preserved — awaiting fresh provider update."
                : "No score data received before updates stopped — awaiting fresh provider update."}
            </p>
          </div>
        ) : (isDelayed || isStale) ? (
          <p className="rounded-lg border border-amber-400/25 bg-amber-500/10 px-2.5 py-1 text-[10px] text-amber-200">
            Data status: STALE — awaiting fresh provider sync.
          </p>
        ) : null}
        {match.match_status === "live" && !isDelayed && !isStale && match.freshness_status === "UNKNOWN" && (
          <div className="space-y-0.5 rounded-lg border border-kb-blue-soft/25 bg-kb-surface/60 px-2.5 py-1.5 text-[10px] leading-snug text-slate-300">
            <p className="font-semibold uppercase tracking-wide text-kb-blue-soft">
              Last known match status: LIVE
            </p>
            <p className="uppercase tracking-wide text-slate-300">
              Data status: UPDATE UNKNOWN · Completion not confirmed
            </p>
          </div>
        )}
      </div>

      <div className="mt-4 space-y-2 border-t border-kb-blue-soft/10 pt-3 text-[11px] text-slate-400">
        {match.venue && (
          <p className="flex items-center gap-1.5 truncate">
            <MapPin className="h-3.5 w-3.5 shrink-0 text-kb-purple" aria-hidden="true" />
            {match.venue}
          </p>
        )}
        <div className="flex items-center justify-between gap-2">
          <span
            className="inline-flex min-w-0 items-center gap-1.5 truncate"
            title={scheduledDisplay ? `Scheduled start: ${scheduledDisplay}` : "Start time unavailable"}
          >
            {scheduledDisplay ? (
              <>
                <Calendar className="h-3 w-3 shrink-0 text-kb-blue-soft/80" aria-hidden="true" />
                <span className="truncate">{scheduledDisplay}</span>
              </>
            ) : (
              <>
                <Calendar className="h-3 w-3 shrink-0 opacity-60" aria-hidden="true" />
                <span className="text-slate-500">Time unavailable</span>
              </>
            )}
          </span>
          <span className="inline-flex shrink-0 items-center gap-1 font-semibold text-kb-blue-soft group-hover:text-white">
            {match.match_status === "completed" ? "View Scorecard" : "Details"}
            <ArrowRight className="h-3 w-3" aria-hidden="true" />
          </span>
        </div>
        {match.match_status === "live" && (
          <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[10px] leading-snug">
            {isLive && match.freshness_status === "FRESH" && !isStale && hasScoreData ? (
              <>
                <span className="h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-emerald-400" aria-hidden="true" />
                <span className="shrink-0 font-semibold text-emerald-300">LIVE</span>
                <span
                  className="min-w-0 break-words text-slate-400"
                  title={
                    backendSyncedTime
                      ? `Backend fetched ${backendSyncedTime}${ageLabel ? ` (backend fetch age ${ageLabel})` : ""} — does not prove a new score${
                          providerAgeLabel
                            ? `; provider reported update ${providerAgeLabel}`
                            : "; provider update timestamp unavailable"
                        }`
                      : sourceUpdatedTime
                        ? `Backend fetch time unavailable; source timestamp ${sourceUpdatedTime}${
                            providerAgeLabel
                              ? `; provider reported update ${providerAgeLabel}`
                              : "; provider update timestamp unavailable"
                          }`
                        : providerAgeLabel
                          ? `Backend fetch time unavailable; provider reported update ${providerAgeLabel}`
                          : "Backend fetch time and provider update timestamp unavailable"
                  }
                >
                  {backendSyncedTime
                    ? `· Fetched ${backendSyncedTime}${providerAgeLabel ? ` · Provider ${providerAgeLabel}` : ""}`
                    : sourceUpdatedTime
                      ? `· Source ${sourceUpdatedTime}${providerAgeLabel ? ` · Provider ${providerAgeLabel}` : ""}`
                      : providerAgeLabel
                        ? `· Provider ${providerAgeLabel}`
                        : "· Fetch time unavailable"}
                </span>
              </>
            ) : isLive && match.freshness_status === "FRESH" && !isStale && !hasScoreData ? (
              <>
                <Clock className="h-3 w-3 shrink-0 text-kb-blue-soft" aria-hidden="true" />
                <span
                  className="min-w-0 break-words text-slate-400"
                  title={
                    backendSyncedTime
                      ? `Feed checked ${backendSyncedTime}, but no score data was supplied by the provider${
                          providerAgeLabel
                            ? `; provider reported update ${providerAgeLabel}`
                            : "; provider update timestamp unavailable"
                        }`
                      : "Feed checked, but no score data was supplied by the provider"
                  }
                >
                  {backendSyncedTime
                    ? `Feed checked ${backendSyncedTime} · Score data pending${providerAgeLabel ? ` · Provider ${providerAgeLabel}` : ""}`
                    : "Score data pending"}
                </span>
              </>
            ) : isDelayed || isStale ? (
              <>
                <Clock className="h-3 w-3 shrink-0 text-amber-300" aria-hidden="true" />
                <span
                  className="min-w-0 break-words text-amber-200"
                  title={
                    backendSyncedTime
                      ? `Last backend fetch ${backendSyncedTime} (does not confirm a new score)${
                          providerAgeLabel
                            ? `; provider reported update ${providerAgeLabel}`
                            : "; provider update timestamp unavailable"
                        }`
                      : "Awaiting fresh provider score update"
                  }
                >
                  {backendSyncedTime
                    ? `Last known LIVE · Fetched ${backendSyncedTime}${providerAgeLabel ? ` · Provider ${providerAgeLabel}` : ""}`
                    : sourceUpdatedTime
                      ? `Last known LIVE · Source ${sourceUpdatedTime}${providerAgeLabel ? ` · Provider ${providerAgeLabel}` : ""}`
                      : "Last known LIVE · Fetch time unavailable"}
                </span>
              </>
            ) : (
              <>
                <Clock className="h-3 w-3 shrink-0 text-kb-blue-soft" aria-hidden="true" />
                <span className="min-w-0 break-words text-slate-400">
                  Last known LIVE · Freshness unknown
                  {backendSyncedTime ? ` · Fetched ${backendSyncedTime}` : ""}
                </span>
              </>
            )}
          </div>
        )}
      </div>
    </Link>
  );
}
