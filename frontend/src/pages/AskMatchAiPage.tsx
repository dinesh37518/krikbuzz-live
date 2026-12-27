import { useState } from "react";
import { Link } from "react-router-dom";
import { AlertCircle, Calendar, CheckCircle2, Database, Send, Sparkles, X } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { ApiError, askPlatformAi } from "../services/api";
import { formatMatchDateTimeIst } from "../utils/dateTimeIst";
import type { AskAiMatchMeta, AskAiRetrievalSummary } from "../types/api";

interface QaEntry {
  question: string;
  answer: string;
  responseStatus: "answered" | "ambiguous" | "insufficient_data";
  selectedMatch: AskAiMatchMeta | null;
  candidateMatches: AskAiMatchMeta[];
  supportingFacts: string[];
  unavailableDetails: string[];
  retrievalSummary: AskAiRetrievalSummary;
  attribution: string;
}

const EXAMPLE_QUESTIONS = [
  "Who won India vs Sri Lanka?",
  "Who was the highest run scorer?",
  "Who took the most wickets?",
  "What happened in the first innings?",
];

function matchStatusBadge(
  status: string,
  isStale?: boolean,
  freshnessStatus?: string,
) {
  const low = status.toLowerCase();
  if (low === "live") {
    if (isStale || freshnessStatus === "STALE") {
      return {
        label: "LAST KNOWN: LIVE · STALE",
        classes: "border-amber-400/40 bg-amber-500/15 text-amber-200",
      };
    }
    if (freshnessStatus === "DELAYED") {
      return {
        label: "LAST KNOWN: LIVE · DELAYED",
        classes: "border-amber-400/40 bg-amber-500/15 text-amber-200",
      };
    }
    if (freshnessStatus !== "FRESH") {
      return {
        label: "LAST KNOWN: LIVE · UNKNOWN",
        classes: "border-dashed border-kb-blue-soft/35 bg-kb-surface/70 text-kb-blue-soft",
      };
    }
    return {
      label: "LIVE",
      classes: "border-emerald-400/40 bg-emerald-500/15 text-emerald-300",
    };
  }
  if (low === "completed") {
    return {
      label: "COMPLETED",
      classes: "border-slate-400/30 bg-slate-500/15 text-slate-200",
    };
  }
  if (low === "abandoned" || low === "postponed") {
    return {
      label: low.toUpperCase(),
      classes: "border-amber-400/35 bg-amber-500/15 text-amber-200",
    };
  }
  return {
    label: low.toUpperCase(),
    classes: "border-kb-blue-soft/30 bg-kb-blue/15 text-kb-blue-soft",
  };
}

function formatMatchDate(meta: AskAiMatchMeta): string | null {
  return (
    formatMatchDateTimeIst(meta.scheduled_at, { hasTime: meta.scheduled_has_time !== false }) ??
    meta.scheduled_display_ist ??
    null
  );
}

function formatRetrievalFooter(summary: AskAiRetrievalSummary, attribution: string): string {
  const parts: string[] = [];
  const pCount = summary.provider_matches_searched ?? 0;
  const dCount = summary.db_matches_searched ?? 0;
  if (pCount > 0 || dCount > 0) {
    parts.push(
      `Searched ${pCount} synced match${pCount === 1 ? "" : "es"}${
        dCount > 0 ? ` and ${dCount} DB match${dCount === 1 ? "" : "es"}` : ""
      }`,
    );
  }
  if ((summary.scorecards_checked ?? 0) > 0) {
    parts.push(
      `${summary.scorecards_checked} scorecard${summary.scorecards_checked === 1 ? "" : "s"} checked`,
    );
  }
  if (summary.used_ball_records) {
    parts.push("ball-by-ball ledger used");
  }
  if (summary.generation_mode === "gemini_grounded") {
    parts.push("Gemini phrased from verified facts");
  } else if (summary.generation_mode === "deterministic_fallback") {
    parts.push("Answered directly from stored records (AI phrasing unavailable)");
  } else {
    parts.push("Calculated directly from stored records");
  }
  parts.push(attribution);
  return parts.join(" · ");
}

export function AskMatchAiPage() {
  const { token, user } = useAuth();
  const [question, setQuestion] = useState("");
  const [activeMatch, setActiveMatch] = useState<AskAiMatchMeta | null>(null);
  const [history, setHistory] = useState<QaEntry[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runAsk = async (rawQuestion: string, overrideMatchId?: string) => {
    if (!token || !rawQuestion.trim()) return;
    const q = rawQuestion.trim();
    const targetMatchId = overrideMatchId ?? activeMatch?.id;
    setBusy(true);
    setError(null);
    try {
      const res = await askPlatformAi(token, {
        question: q,
        match_id: targetMatchId,
      });
      if (res.selected_match) {
        setActiveMatch(res.selected_match);
      } else if (res.response_status === "answered" && (res.candidate_matches?.length ?? 0) > 0) {
        setActiveMatch(null);
      }
      setHistory((prev) => [
        {
          question: q,
          answer: res.answer,
          responseStatus: res.response_status ?? "answered",
          selectedMatch: res.selected_match ?? null,
          candidateMatches: res.candidate_matches ?? [],
          supportingFacts: res.supporting_facts ?? [],
          unavailableDetails: res.unavailable_details ?? [],
          retrievalSummary: res.retrieval_summary ?? {},
          attribution: res.attribution,
        },
        ...prev,
      ]);
      setQuestion("");
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "AI request failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    await runAsk(question);
  };

  return (
    <main className="mx-auto w-full max-w-4xl space-y-6 px-4 py-10 sm:px-6">
      <section className="glass-panel space-y-4 rounded-3xl p-6 sm:p-8">
        <div>
          <p className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft">
            <Sparkles className="h-3.5 w-3.5 text-kb-purple" />
            Match-Aware Grounded Analyst
          </p>
          <h1 className="mt-1 text-2xl font-bold text-white sm:text-3xl">Ask Match AI</h1>
          <p className="mt-1 text-xs text-slate-400">
            Retrieves matching live and completed records from synced scorecards and stored match ledgers with deterministic stat calculations. Refuses to fabricate missing stats.
          </p>
        </div>

        {activeMatch && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-kb-purple/35 bg-kb-purple/10 px-3.5 py-2 text-xs">
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <span className="font-semibold text-kb-blue-soft">Focused match:</span>
              <span className="truncate font-medium text-white">{activeMatch.name}</span>
              {formatMatchDate(activeMatch) && (
                <span className="text-slate-300">· {formatMatchDate(activeMatch)}</span>
              )}
            </div>
            <button
              type="button"
              onClick={() => setActiveMatch(null)}
              aria-label="Clear focused match"
              className="inline-flex items-center gap-1 rounded-lg border border-kb-blue-soft/20 px-2 py-0.5 text-[11px] text-slate-300 hover:text-white cursor-pointer"
            >
              <X className="h-3 w-3" /> Clear
            </button>
          </div>
        )}

        {!user ? (
          <div className="rounded-2xl border border-kb-blue-soft/20 bg-kb-bg/60 p-5 text-xs text-slate-200">
            <Link to="/login?redirect=%2Fask-ai" className="font-semibold text-kb-blue-soft underline hover:text-white">
              Sign in
            </Link>{" "}
            to ask match-aware questions about synced and stored matches.
          </div>
        ) : (
          <div className="space-y-3">
            <form onSubmit={(e) => void handleSubmit(e)} className="flex flex-col gap-3 sm:flex-row">
              <label htmlFor="ask-ai-input" className="sr-only">
                Ask a cricket question
              </label>
              <input
                id="ask-ai-input"
                name="question"
                type="text"
                maxLength={500}
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder={
                  activeMatch
                    ? `Ask about ${activeMatch.name} (or click Clear to switch matches)`
                    : "e.g. Who won India vs Sri Lanka on 22 Dec? or What was India's total score?"
                }
                className="glass-input flex-1 rounded-xl px-4 py-2.5 text-sm"
              />
              <button
                type="submit"
                disabled={busy || !question.trim()}
                className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue px-5 py-2.5 text-xs font-semibold text-white disabled:opacity-50 cursor-pointer"
              >
                <Send className="h-3.5 w-3.5" />
                {busy ? "Checking..." : "Ask AI"}
              </button>
            </form>
            <div className="flex flex-wrap gap-1.5">
              {EXAMPLE_QUESTIONS.map((sample) => (
                <button
                  key={sample}
                  type="button"
                  disabled={busy}
                  onClick={() => setQuestion(sample)}
                  className="rounded-full border border-kb-blue-soft/20 bg-kb-bg/60 px-3 py-1 text-[11px] text-kb-blue-soft hover:border-kb-purple/50 hover:text-white disabled:opacity-50 cursor-pointer"
                >
                  {sample}
                </button>
              ))}
            </div>
          </div>
        )}

        {error && (
          <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200">
            {error}
          </div>
        )}
      </section>

      {history.length > 0 && (
        <section className="space-y-4">
          {history.map((item, idx) => {
            const matchBadge = item.selectedMatch
              ? matchStatusBadge(
                  item.selectedMatch.match_status,
                  item.selectedMatch.is_stale,
                  item.selectedMatch.freshness_status,
                )
              : null;
            const matchDate = item.selectedMatch ? formatMatchDate(item.selectedMatch) : null;
            return (
              <article key={idx} className="glass-card space-y-3 rounded-2xl p-5">
                <p className="text-xs font-semibold text-kb-blue-soft">{item.question}</p>

                {item.selectedMatch && matchBadge && (
                  <div className="flex flex-wrap items-center gap-2 rounded-xl border border-kb-blue-soft/15 bg-kb-bg/60 px-3 py-2 text-[11px]">
                    <span
                      className={`rounded-full border px-2 py-0.5 text-[10px] font-bold uppercase ${matchBadge.classes}`}
                    >
                      {matchBadge.label}
                    </span>
                    <span className="font-semibold text-white">{item.selectedMatch.name}</span>
                    {item.selectedMatch.series_display_label && (
                      <span className="rounded border border-kb-purple/35 bg-kb-purple/15 px-1.5 py-0.5 text-[10px] text-kb-blue-soft">
                        {item.selectedMatch.series_display_label}
                      </span>
                    )}
                    {matchDate && (
                      <span className="inline-flex items-center gap-1 text-slate-300">
                        <Calendar className="h-3 w-3 text-kb-blue-soft" aria-hidden="true" />
                        {matchDate}
                      </span>
                    )}
                    <Link
                      to={
                        item.selectedMatch.source === "provider"
                          ? `/cricket/${encodeURIComponent(item.selectedMatch.id)}`
                          : `/matches/${encodeURIComponent(item.selectedMatch.id)}`
                      }
                      className="ml-auto text-kb-blue-soft hover:underline"
                    >
                      Open Match &rarr;
                    </Link>
                  </div>
                )}

                <p className="text-sm leading-relaxed text-slate-100">{item.answer}</p>

                {item.candidateMatches.length > 0 && (
                  <div className="space-y-2">
                    {item.responseStatus !== "ambiguous" && (
                      <p className="text-[11px] font-medium text-slate-400">
                        Select a match to ask match-specific questions:
                      </p>
                    )}
                    <div className="grid gap-2 sm:grid-cols-2">
                      {item.candidateMatches.map((cand) => {
                        const badge = matchStatusBadge(
                          cand.match_status,
                          cand.is_stale,
                          cand.freshness_status,
                        );
                        const candDate = formatMatchDate(cand);
                        return (
                          <button
                            key={cand.id}
                            type="button"
                            disabled={busy}
                            onClick={() => {
                              setActiveMatch(cand);
                              void runAsk(
                                item.responseStatus === "ambiguous"
                                  ? item.question
                                  : "Give me an overview of this match",
                                cand.id,
                              );
                            }}
                            className="flex flex-col items-start gap-1 rounded-xl border border-kb-blue-soft/20 bg-kb-bg/70 p-3 text-left text-xs transition hover:border-kb-purple/60 hover:bg-kb-surface/80 cursor-pointer disabled:opacity-50"
                          >
                            <div className="flex w-full items-center justify-between gap-2">
                              <span
                                className={`rounded-full border px-2 py-0.5 text-[9px] font-bold uppercase ${badge.classes}`}
                              >
                                {badge.label}
                              </span>
                              {cand.scorecard_available && (
                                <span className="text-[9px] font-medium text-emerald-300">
                                  Scorecard stored
                                </span>
                              )}
                            </div>
                            <span className="font-semibold text-white">{cand.name}</span>
                            {cand.tournament_name && (
                              <span className="text-[11px] text-kb-blue-soft/90">
                                {cand.tournament_name}
                                {cand.series_display_label ? ` · ${cand.series_display_label}` : ""}
                              </span>
                            )}
                            {cand.current_score && (
                              <span className="text-[11px] font-medium text-slate-200 tabular-nums">
                                {cand.current_score}
                              </span>
                            )}
                            {candDate && (
                              <span className="inline-flex items-center gap-1 text-[10px] text-slate-400">
                                <Calendar className="h-3 w-3" aria-hidden="true" />
                                {candDate}
                              </span>
                            )}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}

                {item.supportingFacts.length > 0 && (
                  <div className="space-y-1.5 rounded-xl border border-kb-blue-soft/12 bg-kb-bg/50 px-3.5 py-2.5">
                    <p className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-kb-blue-soft">
                      <CheckCircle2 className="h-3 w-3 text-emerald-400" aria-hidden="true" />
                      Supporting Stored Data
                    </p>
                    <ul className="space-y-1 text-xs text-slate-300 tabular-nums">
                      {item.supportingFacts.map((fact, fIdx) => (
                        <li key={fIdx}>&bull; {fact}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {item.unavailableDetails.length > 0 && (
                  <div className="flex items-start gap-2 rounded-xl border border-amber-400/25 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-100">
                    <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-300" aria-hidden="true" />
                    <span>{item.unavailableDetails.join(" ")}</span>
                  </div>
                )}

                <p className="flex flex-wrap items-center gap-1.5 text-[10px] text-slate-500">
                  <Database className="h-3 w-3 shrink-0" aria-hidden="true" />
                  {formatRetrievalFooter(item.retrievalSummary, item.attribution)}
                </p>
              </article>
            );
          })}
        </section>
      )}
    </main>
  );
}
