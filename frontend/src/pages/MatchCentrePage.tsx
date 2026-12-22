import { useCallback, useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import {
  ArrowLeft,
  MessageSquare,
  RefreshCw,
  Send,
  Sparkles,
  Target,
  Trash2,
  Trophy,
  Wifi,
  WifiOff,
} from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { useMatchSocket } from "../hooks/useMatchSocket";
import {
  ApiError,
  askMatchQuestion,
  fetchChatHistory,
  fetchLeaderboard,
  fetchMatchBalls,
  fetchMatchCommentary,
  fetchMatchDetail,
  fetchMyPredictions,
  moderateChatMessage,
  sendChatMessage,
  submitPrediction,
} from "../services/api";
import type {
  BallEvent,
  ChatMessageItem,
  LeaderboardEntry,
  MatchDetail,
  PredictionListResponse,
} from "../types/api";

type TabId = "feed" | "scorecard" | "predictions" | "leaderboard";

function outcomeChip(ball: BallEvent): { label: string; className: string } {
  if (ball.is_wicket) {
    return { label: "W", className: "bg-rose-500/25 border-rose-400/50 text-rose-200" };
  }
  if (ball.extra_type === "wide") {
    return { label: `WD+${ball.total_runs}`, className: "bg-amber-500/20 border-amber-400/40 text-amber-200" };
  }
  if (ball.extra_type === "no_ball") {
    return { label: `NB+${ball.total_runs}`, className: "bg-amber-500/20 border-amber-400/40 text-amber-200" };
  }
  if (ball.extra_type === "bye") {
    return { label: `B${ball.extras}`, className: "bg-slate-500/25 border-slate-400/40 text-slate-200" };
  }
  if (ball.extra_type === "leg_bye") {
    return { label: `LB${ball.extras}`, className: "bg-slate-500/25 border-slate-400/40 text-slate-200" };
  }
  if (ball.batsman_runs === 6) {
    return { label: "6", className: "bg-kb-purple/35 border-kb-purple text-white shadow-sm shadow-kb-purple/40" };
  }
  if (ball.batsman_runs === 4) {
    return { label: "4", className: "bg-kb-blue/35 border-kb-blue-soft/60 text-white" };
  }
  return {
    label: String(ball.total_runs),
    className: "bg-kb-surface/80 border-kb-blue-soft/20 text-slate-200",
  };
}

function summarizePlayers(balls: BallEvent[], inningsNumber: number) {
  const batters = new Map<string, { runs: number; balls: number; fours: number; sixes: number }>();
  const bowlers = new Map<string, { runs: number; legal: number; wickets: number }>();
  for (const ball of balls) {
    if (ball.innings_number !== inningsNumber) {
      continue;
    }
    const striker = ball.striker ?? ball.batter;
    if (striker) {
      const curr = batters.get(striker) ?? { runs: 0, balls: 0, fours: 0, sixes: 0 };
      curr.runs += ball.batsman_runs;
      if (ball.extra_type !== "wide") {
        curr.balls += 1;
      }
      if (ball.batsman_runs === 4) curr.fours += 1;
      if (ball.batsman_runs === 6) curr.sixes += 1;
      batters.set(striker, curr);
    }
    if (ball.bowler) {
      const curr = bowlers.get(ball.bowler) ?? { runs: 0, legal: 0, wickets: 0 };
      if (!["bye", "leg_bye", "penalty"].includes(ball.extra_type ?? "")) {
        curr.runs += ball.total_runs;
      }
      if (ball.is_legal_delivery) curr.legal += 1;
      if (ball.is_wicket && ball.wicket_type !== "run_out") curr.wickets += 1;
      bowlers.set(ball.bowler, curr);
    }
  }
  return {
    batters: Array.from(batters.entries()).sort((a, b) => b[1].runs - a[1].runs),
    bowlers: Array.from(bowlers.entries()).sort((a, b) => b[1].wickets - a[1].wickets || a[1].runs - b[1].runs),
  };
}

export function MatchCentrePage() {
  const { matchId = "demo" } = useParams<{ matchId: string }>();
  const { token, user } = useAuth();

  const [match, setMatch] = useState<MatchDetail | null>(null);
  const [balls, setBalls] = useState<BallEvent[]>([]);
  const [commentaryBySeq, setCommentaryBySeq] = useState<Record<number, string>>({});
  const [predictionsData, setPredictionsData] = useState<PredictionListResponse | null>(null);
  const [leaderboard, setLeaderboard] = useState<LeaderboardEntry[]>([]);
  const [chat, setChat] = useState<ChatMessageItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [activeTab, setActiveTab] = useState<TabId>("feed");
  const [railTab, setRailTab] = useState<"chat" | "ask">("chat");
  const [selectedInnings, setSelectedInnings] = useState<number>(1);

  const [predRuns, setPredRuns] = useState("8");
  const [predMsg, setPredMsg] = useState<string | null>(null);
  const [predErr, setPredErr] = useState<string | null>(null);
  const [predBusy, setPredBusy] = useState(false);

  const [chatInput, setChatInput] = useState("");
  const [chatErr, setChatErr] = useState<string | null>(null);
  const [chatNotice, setChatNotice] = useState<string | null>(null);
  const [chatBusy, setChatBusy] = useState(false);

  const [question, setQuestion] = useState("");
  const [qaHistory, setQaHistory] = useState<Array<{ q: string; a: string; isError?: boolean }>>([]);
  const [askBusy, setAskBusy] = useState(false);

  const refreshDetail = useCallback(async () => {
    try {
      const detail = await fetchMatchDetail(matchId);
      setMatch(detail);
    } catch {
      // Keep current rendered match state on transient refresh failure.
    }
  }, [matchId]);

  const refreshEngagement = useCallback(async () => {
    if (!token) return;
    try {
      const [preds, lb] = await Promise.all([
        fetchMyPredictions(token, matchId),
        fetchLeaderboard(matchId),
      ]);
      setPredictionsData(preds);
      setLeaderboard(lb.entries);
    } catch {
      // Non-fatal background refresh.
    }
  }, [matchId, token]);

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    setLoading(true);
    setError(null);

    Promise.all([
      fetchMatchDetail(matchId, controller.signal),
      fetchMatchBalls(matchId, 0, controller.signal),
      fetchMatchCommentary(matchId, 0, controller.signal),
      fetchMyPredictions(token, matchId, controller.signal),
      fetchLeaderboard(matchId, controller.signal),
      fetchChatHistory(token, matchId, controller.signal),
    ])
      .then(([detail, ballList, commList, preds, lb, messages]) => {
        setMatch(detail);
        setSelectedInnings(detail.current_innings);
        setBalls(ballList);
        const commMap: Record<number, string> = {};
        for (const item of commList) {
          if (item.status === "completed" && item.commentary) {
            commMap[item.sequence_number] = item.commentary;
          }
        }
        setCommentaryBySeq(commMap);
        setPredictionsData(preds);
        setLeaderboard(lb.entries);
        setChat(messages);
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === "AbortError") return;
        setError(err instanceof ApiError ? err.message : "Failed to load match centre.");
      })
      .finally(() => setLoading(false));

    return () => controller.abort();
  }, [matchId, token]);

  const maxSeq = useMemo(
    () => balls.reduce((max, b) => Math.max(max, b.sequence_number), 0),
    [balls],
  );

  const handleBall = useCallback(
    (incoming: BallEvent) => {
      const seq = typeof incoming.seq === "number" ? incoming.seq : incoming.sequence_number;
      const normalized: BallEvent = { ...incoming, sequence_number: seq };
      setBalls((prev) => {
        if (prev.some((b) => b.sequence_number === seq)) {
          return prev;
        }
        return [...prev, normalized].sort((a, b) => a.sequence_number - b.sequence_number);
      });
      void refreshDetail();
    },
    [refreshDetail],
  );

  const handleCommentary = useCallback((seq: number, text: string) => {
    setCommentaryBySeq((prev) => ({ ...prev, [seq]: text }));
  }, []);

  const handleChat = useCallback((message: ChatMessageItem) => {
    setChat((prev) => {
      if (prev.some((m) => m.id === message.id)) {
        return prev.map((m) => (m.id === message.id ? message : m));
      }
      return [...prev, message];
    });
  }, []);

  const handleChatRemoved = useCallback(
    (messageId: string) => {
      if (user?.role === "admin") {
        setChat((prev) =>
          prev.map((m) => (m.id === messageId ? { ...m, moderation_status: "removed" } : m)),
        );
      } else {
        setChat((prev) => prev.filter((m) => m.id !== messageId));
      }
    },
    [user?.role],
  );

  const { status: socketStatus, reconnectNow } = useMatchSocket({
    matchId,
    token,
    initialLastSeq: maxSeq,
    onBall: handleBall,
    onCommentary: handleCommentary,
    onChat: handleChat,
    onChatRemoved: handleChatRemoved,
    onPredictionScored: () => {
      void refreshEngagement();
    },
  });

  const handleSubmitPrediction = async (event: FormEvent) => {
    event.preventDefault();
    if (!token) return;
    const parsed = Number.parseInt(predRuns, 10);
    if (Number.isNaN(parsed) || parsed < 0 || parsed > 60) {
      setPredErr("Enter a whole number between 0 and 60.");
      return;
    }
    setPredErr(null);
    setPredMsg(null);
    setPredBusy(true);
    try {
      const created = await submitPrediction(
        token,
        matchId,
        parsed,
        predictionsData?.open_target_over_number ?? undefined,
      );
      setPredMsg(
        `Locked ${created.predicted_runs} runs for Over ${created.target_over_number + 1}!`,
      );
      await refreshEngagement();
    } catch (err: unknown) {
      setPredErr(err instanceof ApiError ? err.message : "Could not submit prediction.");
    } finally {
      setPredBusy(false);
    }
  };

  const handleSendChat = async (event: FormEvent) => {
    event.preventDefault();
    if (!token || !chatInput.trim()) return;
    setChatErr(null);
    setChatNotice(null);
    setChatBusy(true);
    try {
      const sent = await sendChatMessage(token, matchId, chatInput.trim());
      setChatInput("");
      if (sent.moderation_status !== "approved") {
        setChatNotice(`Message held by moderation: ${sent.moderation_reason ?? "Policy check"}`);
        if (user?.role === "admin") {
          handleChat(sent);
        }
      } else {
        handleChat(sent);
      }
    } catch (err: unknown) {
      setChatErr(err instanceof ApiError ? err.message : "Could not send message.");
    } finally {
      setChatBusy(false);
    }
  };

  const handleModerate = async (messageId: string, nextStatus: "approved" | "removed") => {
    if (!token) return;
    try {
      const updated = await moderateChatMessage(token, matchId, messageId, nextStatus);
      handleChat(updated);
    } catch {
      // Non-fatal.
    }
  };

  const handleAsk = async (promptText?: string) => {
    const q = (promptText ?? question).trim();
    if (!token || q.length < 3 || askBusy) return;
    setAskBusy(true);
    setQuestion("");
    try {
      const res = await askMatchQuestion(token, matchId, q);
      setQaHistory((prev) => [...prev, { q, a: res.answer }]);
    } catch (err: unknown) {
      const msg = err instanceof ApiError ? err.message : "AI assistant unavailable.";
      setQaHistory((prev) => [...prev, { q, a: msg, isError: true }]);
    } finally {
      setAskBusy(false);
    }
  };

  if (loading) {
    return (
      <main className="mx-auto max-w-7xl px-4 py-12 sm:px-6">
        <div className="glass-panel rounded-3xl p-8 text-sm text-kb-blue-soft">
          Loading match centre &amp; persisted ball history...
        </div>
      </main>
    );
  }

  if (error || !match) {
    return (
      <main className="mx-auto max-w-3xl space-y-4 px-4 py-12 sm:px-6">
        <div className="glass-panel rounded-3xl border border-rose-500/30 p-8 text-sm text-rose-200">
          {error ?? "Match not found."}
        </div>
        <Link to="/" className="inline-flex items-center gap-1.5 text-xs text-kb-blue-soft hover:text-white">
          <ArrowLeft className="h-3.5 w-3.5" /> Back to matches
        </Link>
      </main>
    );
  }

  const activeInningsObj = match.innings.find((i) => i.innings_number === match.current_innings);
  const viewedInningsObj =
    match.innings.find((i) => i.innings_number === selectedInnings) ?? activeInningsObj;
  const { batters, bowlers } = summarizePlayers(balls, viewedInningsObj?.innings_number ?? 1);
  const reversedBalls = [...balls].reverse();

  return (
    <main className="mx-auto w-full max-w-7xl space-y-6 px-4 py-6 sm:px-6 sm:py-8">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Link
          to="/"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft hover:text-white"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          All Matches
        </Link>
        <div className="flex items-center gap-2">
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11px] font-semibold ${
              socketStatus === "live"
                ? "border-emerald-400/35 bg-emerald-500/15 text-emerald-300"
                : socketStatus === "offline"
                  ? "border-rose-400/35 bg-rose-500/15 text-rose-200"
                  : "border-amber-400/35 bg-amber-500/15 text-amber-200"
            }`}
          >
            {socketStatus === "live" ? (
              <Wifi className="h-3.5 w-3.5" aria-hidden="true" />
            ) : (
              <WifiOff className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            {socketStatus === "live"
              ? `Live · seq #${maxSeq}`
              : socketStatus === "reconnecting"
                ? "Reconnecting..."
                : socketStatus === "connecting"
                  ? "Connecting..."
                  : "Offline"}
          </span>
          {socketStatus !== "live" && (
            <button
              type="button"
              onClick={reconnectNow}
              className="inline-flex items-center gap-1 rounded-full border border-kb-blue-soft/25 bg-kb-surface/80 px-2.5 py-1 text-[11px] text-kb-blue-soft hover:text-white cursor-pointer"
            >
              <RefreshCw className="h-3 w-3" aria-hidden="true" /> Retry
            </button>
          )}
        </div>
      </div>

      {/* Hero Scoreboard */}
      <section className="glass-panel relative overflow-hidden rounded-3xl p-6 sm:p-8">
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -top-24 right-0 h-56 w-56 rounded-full bg-kb-purple/20 blur-3xl"
        />
        <div className="relative z-10 flex flex-col gap-5 md:flex-row md:items-center md:justify-between">
          <div className="space-y-2">
            <p className="text-xs font-medium text-kb-blue-soft">
              {match.competition_name} &middot; {match.venue}
            </p>
            <h1 className="text-2xl font-bold tracking-tight text-white sm:text-3xl">
              {match.home_team.name}{" "}
              <span className="text-slate-400 font-normal">vs</span> {match.away_team.name}
            </h1>
            {activeInningsObj && (
              <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-300">
                <span>
                  Striker:{" "}
                  <strong className="text-white">{activeInningsObj.striker ?? "N/A"}</strong>
                </span>
                <span>
                  Non-striker:{" "}
                  <strong className="text-white">{activeInningsObj.non_striker ?? "N/A"}</strong>
                </span>
                <span>
                  Bowler:{" "}
                  <strong className="text-white">{activeInningsObj.bowler ?? "N/A"}</strong>
                </span>
              </div>
            )}
          </div>

          <div className="text-left tabular-nums md:text-right">
            <div className="text-4xl font-extrabold tracking-tight text-white sm:text-5xl">
              {match.score}/{match.wickets}
            </div>
            <div className="mt-1 text-sm font-medium text-kb-blue-soft">
              {match.overs} / {match.overs_limit} ov &middot; CRR {match.run_rate.toFixed(2)} &middot;
              Extras {match.extras}
            </div>
            {activeInningsObj?.target_runs && (
              <div className="mt-1 text-xs font-semibold text-emerald-300">
                Target: {activeInningsObj.target_runs} runs
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Main Layout */}
      <div className="grid gap-6 lg:grid-cols-12">
        {/* Left: Primary match tabs */}
        <section className="space-y-4 lg:col-span-8">
          <div className="flex flex-wrap gap-2" role="tablist" aria-label="Match views">
            {(
              [
                ["feed", "Live Feed"],
                ["scorecard", "Scorecard"],
                ["predictions", "Predictions"],
                ["leaderboard", "Leaderboard"],
              ] as const
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={activeTab === id}
                onClick={() => setActiveTab(id)}
                className={`rounded-xl px-4 py-2 text-xs font-semibold transition cursor-pointer ${
                  activeTab === id
                    ? "bg-gradient-to-r from-kb-purple to-kb-blue text-white shadow-lg shadow-kb-purple/20"
                    : "border border-kb-blue-soft/15 bg-kb-surface/65 text-slate-300 hover:text-white"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          {activeTab === "feed" && (
            <div className="glass-panel space-y-3 rounded-3xl p-5 sm:p-6">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold text-white">Ball-by-Ball Commentary</h2>
                <span className="text-xs text-slate-400 tabular-nums">
                  {balls.length} deliveries
                </span>
              </div>
              {reversedBalls.length === 0 ? (
                <p className="py-8 text-center text-sm text-slate-400">
                  No deliveries persisted yet for this match.
                </p>
              ) : (
                <ul className="max-h-[34rem] space-y-2.5 overflow-y-auto pr-1">
                  {reversedBalls.map((ball) => {
                    const chip = outcomeChip(ball);
                    const aiLine = commentaryBySeq[ball.sequence_number];
                    return (
                      <li
                        key={ball.id}
                        className="rounded-2xl border border-kb-blue-soft/12 bg-kb-bg/65 p-3.5"
                      >
                        <div className="flex items-start justify-between gap-3">
                          <div className="flex items-start gap-3">
                            <span
                              className={`inline-flex min-w-10 shrink-0 items-center justify-center rounded-xl border px-2 py-1.5 text-xs font-bold tabular-nums ${chip.className}`}
                            >
                              {chip.label}
                            </span>
                            <div className="space-y-1">
                              <p className="text-xs font-semibold text-white">
                                Over {ball.over_number}.{ball.ball_in_over}{" "}
                                <span className="font-normal text-slate-400">
                                  (seq #{ball.sequence_number})
                                </span>
                              </p>
                              <p className="text-xs text-slate-300">
                                {ball.bowler ?? "Bowler"} to{" "}
                                {ball.striker ?? ball.batter ?? "Batter"} &middot;{" "}
                                {ball.total_runs} run{ball.total_runs === 1 ? "" : "s"}
                                {ball.is_wicket && ball.wicket_type
                                  ? ` · WICKET (${ball.wicket_type})`
                                  : ""}
                              </p>
                              {aiLine && (
                                <p className="flex items-center gap-1.5 pt-0.5 text-xs text-kb-blue-soft">
                                  <Sparkles className="h-3 w-3 shrink-0 text-kb-purple" aria-hidden="true" />
                                  {aiLine}
                                </p>
                              )}
                            </div>
                          </div>
                          {ball.is_simulated && (
                            <span className="shrink-0 rounded-full border border-kb-purple/30 bg-kb-purple/10 px-2 py-0.5 text-[10px] font-medium text-kb-blue-soft">
                              DEMO
                            </span>
                          )}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          )}

          {activeTab === "scorecard" && (
            <div className="glass-panel space-y-5 rounded-3xl p-5 sm:p-6">
              <div className="flex flex-wrap gap-2">
                {match.innings.map((inn) => (
                  <button
                    key={inn.id}
                    type="button"
                    onClick={() => setSelectedInnings(inn.innings_number)}
                    className={`rounded-lg px-3 py-1.5 text-xs font-medium cursor-pointer ${
                      selectedInnings === inn.innings_number
                        ? "border border-kb-purple/50 bg-kb-purple/20 text-white"
                        : "border border-kb-blue-soft/15 bg-kb-bg/60 text-slate-400"
                    }`}
                  >
                    Innings {inn.innings_number}: {inn.batting_team.short_name}
                  </button>
                ))}
              </div>

              {viewedInningsObj && (
                <>
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 tabular-nums">
                    <div className="rounded-2xl border border-kb-blue-soft/12 bg-kb-bg/60 p-3">
                      <p className="text-[10px] uppercase tracking-wider text-slate-400">Score</p>
                      <p className="mt-1 text-lg font-bold text-white">
                        {viewedInningsObj.scorecard.total_runs}/{viewedInningsObj.scorecard.wickets}
                      </p>
                    </div>
                    <div className="rounded-2xl border border-kb-blue-soft/12 bg-kb-bg/60 p-3">
                      <p className="text-[10px] uppercase tracking-wider text-slate-400">Overs</p>
                      <p className="mt-1 text-lg font-bold text-white">
                        {viewedInningsObj.scorecard.overs}
                      </p>
                    </div>
                    <div className="rounded-2xl border border-kb-blue-soft/12 bg-kb-bg/60 p-3">
                      <p className="text-[10px] uppercase tracking-wider text-slate-400">Run Rate</p>
                      <p className="mt-1 text-lg font-bold text-white">
                        {viewedInningsObj.scorecard.run_rate.toFixed(2)}
                      </p>
                    </div>
                    <div className="rounded-2xl border border-kb-blue-soft/12 bg-kb-bg/60 p-3">
                      <p className="text-[10px] uppercase tracking-wider text-slate-400">Extras</p>
                      <p className="mt-1 text-lg font-bold text-white">
                        {viewedInningsObj.scorecard.extras}
                      </p>
                    </div>
                  </div>

                  <p className="text-[11px] text-slate-400 tabular-nums">
                    Extras breakdown: WD {viewedInningsObj.scorecard.extras_breakdown.wide}, NB{" "}
                    {viewedInningsObj.scorecard.extras_breakdown.no_ball}, B{" "}
                    {viewedInningsObj.scorecard.extras_breakdown.bye}, LB{" "}
                    {viewedInningsObj.scorecard.extras_breakdown.leg_bye}, P{" "}
                    {viewedInningsObj.scorecard.extras_breakdown.penalty}
                  </p>

                  <div className="grid gap-5 md:grid-cols-2">
                    <div>
                      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-kb-blue-soft">
                        Batting
                      </h3>
                      {batters.length === 0 ? (
                        <p className="text-xs text-slate-400">No player batting data yet.</p>
                      ) : (
                        <table className="w-full text-xs tabular-nums">
                          <thead className="border-b border-kb-blue-soft/15 text-slate-400">
                            <tr>
                              <th className="py-1.5 text-left">Batter</th>
                              <th className="py-1.5 text-right">R</th>
                              <th className="py-1.5 text-right">B</th>
                              <th className="py-1.5 text-right">4s/6s</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-kb-blue-soft/10 text-slate-200">
                            {batters.map(([name, st]) => (
                              <tr key={name}>
                                <td className="py-2 font-medium text-white">{name}</td>
                                <td className="py-2 text-right font-bold">{st.runs}</td>
                                <td className="py-2 text-right">{st.balls}</td>
                                <td className="py-2 text-right">
                                  {st.fours}/{st.sixes}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      )}
                    </div>

                    <div>
                      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-kb-blue-soft">
                        Bowling
                      </h3>
                      {bowlers.length === 0 ? (
                        <p className="text-xs text-slate-400">No player bowling data yet.</p>
                      ) : (
                        <table className="w-full text-xs tabular-nums">
                          <thead className="border-b border-kb-blue-soft/15 text-slate-400">
                            <tr>
                              <th className="py-1.5 text-left">Bowler</th>
                              <th className="py-1.5 text-right">O</th>
                              <th className="py-1.5 text-right">R</th>
                              <th className="py-1.5 text-right">W</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-kb-blue-soft/10 text-slate-200">
                            {bowlers.map(([name, st]) => (
                              <tr key={name}>
                                <td className="py-2 font-medium text-white">{name}</td>
                                <td className="py-2 text-right">
                                  {Math.floor(st.legal / 6)}.{st.legal % 6}
                                </td>
                                <td className="py-2 text-right">{st.runs}</td>
                                <td className="py-2 text-right font-bold">{st.wickets}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      )}
                    </div>
                  </div>
                </>
              )}
            </div>
          )}

          {activeTab === "predictions" && (
            <div className="glass-panel space-y-5 rounded-3xl p-5 sm:p-6">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
                    <Target className="h-4 w-4 text-kb-purple" aria-hidden="true" />
                    Predict Next Over Runs
                  </h2>
                  <p className="mt-1 text-xs text-slate-400">
                    Exact hit = 100 pts &middot; &plusmn;1 = 60 pts &middot; &plusmn;2 = 35 pts &middot;
                    &plusmn;3–4 = 15 pts.
                  </p>
                </div>
                {predictionsData?.open_target_over_number !== null &&
                  predictionsData?.open_target_over_number !== undefined && (
                    <span className="shrink-0 rounded-full border border-kb-purple/40 bg-kb-purple/15 px-3 py-1 text-xs font-semibold text-kb-blue-soft">
                      Open: Over {predictionsData.open_target_over_number + 1}
                    </span>
                  )}
              </div>

              <form onSubmit={handleSubmitPrediction} className="flex flex-wrap items-end gap-3">
                <label className="space-y-1">
                  <span className="text-[11px] font-medium text-slate-300">
                    Predicted runs (0–60)
                  </span>
                  <input
                    type="number"
                    min={0}
                    max={60}
                    required
                    value={predRuns}
                    onChange={(e) => setPredRuns(e.target.value)}
                    disabled={predictionsData?.open_target_over_number === null}
                    className="glass-input w-32 rounded-xl px-3 py-2 text-sm tabular-nums"
                  />
                </label>
                <button
                  type="submit"
                  disabled={predBusy || predictionsData?.open_target_over_number === null}
                  className="rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue px-4 py-2 text-xs font-semibold text-white shadow-lg shadow-kb-purple/25 disabled:opacity-50 cursor-pointer"
                >
                  {predBusy ? "Locking..." : "Lock Prediction"}
                </button>
              </form>

              {predMsg && (
                <p className="rounded-xl border border-emerald-500/35 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
                  {predMsg}
                </p>
              )}
              {predErr && (
                <p className="rounded-xl border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                  {predErr}
                </p>
              )}

              <div className="space-y-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Your Predictions
                </h3>
                {!predictionsData || predictionsData.predictions.length === 0 ? (
                  <p className="text-xs text-slate-400">No predictions submitted yet.</p>
                ) : (
                  <ul className="space-y-2 tabular-nums">
                    {predictionsData.predictions.map((p) => (
                      <li
                        key={p.id}
                        className="flex items-center justify-between rounded-xl border border-kb-blue-soft/12 bg-kb-bg/60 px-3.5 py-2.5 text-xs"
                      >
                        <span className="text-slate-200">
                          Inn {p.innings_number} &middot; Over {p.target_over_number + 1} — Picked{" "}
                          <strong className="text-white">{p.predicted_runs}</strong>
                        </span>
                        <span className="flex items-center gap-2">
                          {p.status === "scored" ? (
                            <span className="rounded-full border border-emerald-400/35 bg-emerald-500/15 px-2.5 py-0.5 font-semibold text-emerald-300">
                              Actual {p.actual_runs} &middot; +{p.points_awarded} pts
                            </span>
                          ) : (
                            <span className="rounded-full border border-kb-blue-soft/25 bg-kb-surface px-2.5 py-0.5 text-kb-blue-soft">
                              {p.status}
                            </span>
                          )}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          )}

          {activeTab === "leaderboard" && (
            <div className="glass-panel space-y-4 rounded-3xl p-5 sm:p-6">
              <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
                <Trophy className="h-4 w-4 text-kb-blue-soft" aria-hidden="true" />
                Match Leaderboard
              </h2>
              {leaderboard.length === 0 ? (
                <p className="py-6 text-center text-xs text-slate-400">
                  No scored predictions for this match yet.
                </p>
              ) : (
                <table className="w-full text-left text-xs tabular-nums">
                  <thead className="border-b border-kb-blue-soft/15 text-slate-400">
                    <tr>
                      <th className="py-2 pr-3">Rank</th>
                      <th className="py-2 pr-3">Fan</th>
                      <th className="py-2 pr-3 text-right">Exact</th>
                      <th className="py-2 text-right">Points</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-kb-blue-soft/10">
                    {leaderboard.map((entry) => (
                      <tr key={entry.user_id}>
                        <td className="py-2.5 pr-3 font-bold text-kb-blue-soft">#{entry.rank}</td>
                        <td className="py-2.5 pr-3 font-medium text-white">{entry.user_name}</td>
                        <td className="py-2.5 pr-3 text-right text-slate-300">{entry.exact_hits}</td>
                        <td className="py-2.5 text-right font-bold text-white">
                          {entry.total_points}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          )}
        </section>

        {/* Right rail: Fan Chat & Ask the Match AI */}
        <aside className="flex flex-col lg:col-span-4">
          <div className="glass-panel flex h-[38rem] flex-col overflow-hidden rounded-3xl">
            <div className="flex border-b border-kb-blue-soft/15">
              <button
                type="button"
                onClick={() => setRailTab("chat")}
                className={`flex flex-1 items-center justify-center gap-1.5 py-3 text-xs font-semibold transition cursor-pointer ${
                  railTab === "chat"
                    ? "border-b-2 border-kb-purple bg-kb-purple/10 text-white"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                <MessageSquare className="h-3.5 w-3.5" aria-hidden="true" />
                Fan Chat
              </button>
              <button
                type="button"
                onClick={() => setRailTab("ask")}
                className={`flex flex-1 items-center justify-center gap-1.5 py-3 text-xs font-semibold transition cursor-pointer ${
                  railTab === "ask"
                    ? "border-b-2 border-kb-blue bg-kb-blue/10 text-white"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                Ask the Match AI
              </button>
            </div>

            {railTab === "chat" ? (
              <div className="flex min-h-0 flex-1 flex-col">
                <div className="flex-1 space-y-2.5 overflow-y-auto p-4">
                  {chat.length === 0 ? (
                    <p className="py-10 text-center text-xs text-slate-400">
                      Start the live conversation! Messages pass automated moderation.
                    </p>
                  ) : (
                    chat.map((msg) => (
                      <div
                        key={msg.id}
                        className={`rounded-2xl border p-3 text-xs ${
                          msg.moderation_status === "removed"
                            ? "border-rose-500/30 bg-rose-500/10 opacity-75"
                            : "border-kb-blue-soft/12 bg-kb-bg/65"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold text-kb-blue-soft">
                            {msg.user_name}
                            {msg.user_role === "admin" && (
                              <span className="ml-1.5 rounded bg-kb-purple/30 px-1.5 py-0.5 text-[9px] text-white">
                                ADMIN
                              </span>
                            )}
                          </span>
                          {user?.role === "admin" && msg.moderation_status !== "removed" && (
                            <button
                              type="button"
                              aria-label="Remove message"
                              onClick={() => void handleModerate(msg.id, "removed")}
                              className="text-slate-400 hover:text-rose-300 cursor-pointer"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          )}
                        </div>
                        <p className="mt-1 break-words text-slate-100">{msg.body}</p>
                        {msg.moderation_status === "removed" && (
                          <p className="mt-1 text-[10px] text-rose-300">
                            Removed: {msg.moderation_reason ?? "Moderation"}
                          </p>
                        )}
                      </div>
                    ))
                  )}
                </div>
                <form
                  onSubmit={handleSendChat}
                  className="space-y-2 border-t border-kb-blue-soft/15 p-3.5"
                >
                  {chatNotice && (
                    <p className="text-[11px] text-amber-300">{chatNotice}</p>
                  )}
                  {chatErr && <p className="text-[11px] text-rose-300">{chatErr}</p>}
                  <div className="flex gap-2">
                    <input
                      type="text"
                      maxLength={400}
                      value={chatInput}
                      onChange={(e) => setChatInput(e.target.value)}
                      placeholder="Cheer your team..."
                      className="glass-input min-w-0 flex-1 rounded-xl px-3 py-2 text-xs"
                    />
                    <button
                      type="submit"
                      disabled={chatBusy || !chatInput.trim()}
                      aria-label="Send message"
                      className="inline-flex items-center justify-center rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue px-3 py-2 text-white disabled:opacity-50 cursor-pointer"
                    >
                      <Send className="h-4 w-4" aria-hidden="true" />
                    </button>
                  </div>
                </form>
              </div>
            ) : (
              <div className="flex min-h-0 flex-1 flex-col">
                <div className="flex-1 space-y-3 overflow-y-auto p-4">
                  <div className="flex flex-wrap gap-1.5">
                    {[
                      "What is the current score?",
                      "Who scored the most runs?",
                      "How many extras so far?",
                    ].map((prompt) => (
                      <button
                        key={prompt}
                        type="button"
                        onClick={() => void handleAsk(prompt)}
                        className="rounded-full border border-kb-blue-soft/20 bg-kb-surface/70 px-2.5 py-1 text-[10px] text-kb-blue-soft hover:border-kb-purple hover:text-white cursor-pointer"
                      >
                        {prompt}
                      </button>
                    ))}
                  </div>
                  {qaHistory.length === 0 ? (
                    <p className="py-8 text-center text-xs text-slate-400">
                      Answers are grounded exclusively in verified PostgreSQL match data.
                    </p>
                  ) : (
                    qaHistory.map((item, idx) => (
                      <div key={idx} className="space-y-1.5 text-xs">
                        <div className="ml-6 rounded-2xl bg-kb-purple/25 px-3 py-2 text-white">
                          {item.q}
                        </div>
                        <div
                          className={`mr-6 rounded-2xl border px-3 py-2 ${
                            item.isError
                              ? "border-amber-500/35 bg-amber-500/10 text-amber-200"
                              : "border-kb-blue-soft/15 bg-kb-bg/75 text-slate-200"
                          }`}
                        >
                          {item.a}
                        </div>
                      </div>
                    ))
                  )}
                </div>
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void handleAsk();
                  }}
                  className="flex gap-2 border-t border-kb-blue-soft/15 p-3.5"
                >
                  <input
                    type="text"
                    maxLength={500}
                    value={question}
                    onChange={(e) => setQuestion(e.target.value)}
                    placeholder="Ask about this match..."
                    className="glass-input min-w-0 flex-1 rounded-xl px-3 py-2 text-xs"
                  />
                  <button
                    type="submit"
                    disabled={askBusy || question.trim().length < 3}
                    aria-label="Ask AI"
                    className="inline-flex items-center justify-center rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue px-3 py-2 text-white disabled:opacity-50 cursor-pointer"
                  >
                    <Sparkles className="h-4 w-4" aria-hidden="true" />
                  </button>
                </form>
              </div>
            )}
          </div>
        </aside>
      </div>
    </main>
  );
}
