import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Check, Pause, Play, Shield, Square, StepForward, Trash2 } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import {
  ApiError,
  controlSimulator,
  fetchAdminOverview,
  fetchModerationQueue,
  moderateChatMessage,
} from "../services/api";
import type {
  AdminOverviewResponse,
  ModerationQueueResponse,
  ModerationQueueStatusFilter,
} from "../types/api";

const QUEUE_FILTERS: ReadonlyArray<[ModerationQueueStatusFilter, string]> = [
  ["all", "All Queue"],
  ["pending_review", "Pending Review"],
  ["flagged", "Flagged"],
  ["rejected", "Rejected"],
  ["removed", "Removed"],
  ["approved", "Approved"],
];

export function AdminPage() {
  const { token } = useAuth();
  const [overview, setOverview] = useState<AdminOverviewResponse | null>(null);
  const [queue, setQueue] = useState<ModerationQueueResponse | null>(null);
  const [queueStatus, setQueueStatus] = useState<ModerationQueueStatusFilter>("all");
  const [queuePage, setQueuePage] = useState(1);
  const [queueLoading, setQueueLoading] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const loadQueue = useCallback(async () => {
    if (!token) return;
    setQueueLoading(true);
    try {
      const q = await fetchModerationQueue(token, {
        status: queueStatus,
        page: queuePage,
        page_size: 25,
      });
      setQueue(q);
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Failed to load moderation queue.");
    } finally {
      setQueueLoading(false);
    }
  }, [token, queueStatus, queuePage]);

  const load = useCallback(async () => {
    if (!token) return;
    try {
      const data = await fetchAdminOverview(token);
      setOverview(data);
      setError(null);
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Failed to load admin overview.");
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    void loadQueue();
  }, [loadQueue]);

  const handleSimAction = async (action: "step" | "start" | "pause" | "stop") => {
    if (!token) return;
    setBusy(true);
    setNotice(null);
    setError(null);
    try {
      const res = await controlSimulator(token, "demo", action);
      setNotice(res.detail);
      await load();
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Simulator action failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleModerate = async (
    matchId: string,
    messageId: string,
    status: "approved" | "rejected" | "removed",
  ) => {
    if (!token) return;
    try {
      await moderateChatMessage(token, matchId, messageId, status);
      await Promise.all([load(), loadQueue()]);
    } catch {
      setError("Failed to update moderation status.");
    }
  };

  return (
    <main className="mx-auto w-full max-w-6xl space-y-6 px-4 py-10 sm:px-6">
      <section className="glass-panel rounded-3xl p-6 sm:p-8">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="flex h-11 w-11 items-center justify-center rounded-2xl border border-kb-purple/40 bg-kb-purple/15">
              <Shield className="h-5 w-5 text-kb-blue-soft" aria-hidden="true" />
            </div>
            <div>
              <h1 className="text-2xl font-bold text-white">Admin Control Panel</h1>
              <p className="text-xs text-slate-400">
                Manage the demo match simulator, inspect readiness flags, and moderate fan chat.
              </p>
            </div>
          </div>
          <Link
            to="/matches/demo"
            className="rounded-xl border border-kb-blue-soft/25 bg-kb-surface/80 px-4 py-2 text-xs font-semibold text-kb-blue-soft hover:text-white"
          >
            Open Demo Match Centre
          </Link>
        </div>

        {loading ? (
          <p className="py-10 text-center text-sm text-slate-400">Loading operational metrics...</p>
        ) : overview ? (
          <div className="mt-7 space-y-7">
            <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              {[
                ["Database", overview.database_connected ? "Connected" : "Offline"],
                ["Redis Pub/Sub", overview.redis_connected ? "Connected" : "Memory fallback"],
                ["Gemini AI", overview.gemini_configured ? "Configured" : "Not configured"],
                ["WS Clients", String(overview.websocket_connections)],
                ["Simulator", overview.simulator_state],
                ["Matches", String(overview.total_matches)],
                ["Users", String(overview.total_users)],
                ["Predictions", String(overview.total_predictions)],
              ].map(([label, val]) => (
                <div
                  key={label}
                  className="rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/70 p-4 tabular-nums"
                >
                  <dt className="text-[11px] uppercase tracking-wider text-slate-400">{label}</dt>
                  <dd className="mt-1 text-base font-bold text-white">{val}</dd>
                </div>
              ))}
            </dl>

            <div className="space-y-3 rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/55 p-5">
              <h2 className="text-sm font-semibold text-white">Demo Simulator Controls</h2>
              <div className="flex flex-wrap gap-2.5">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleSimAction("step")}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue px-4 py-2 text-xs font-semibold text-white disabled:opacity-50 cursor-pointer"
                >
                  <StepForward className="h-3.5 w-3.5" /> Step 1 Ball
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleSimAction("start")}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-400/35 bg-emerald-500/15 px-4 py-2 text-xs font-semibold text-emerald-200 disabled:opacity-50 cursor-pointer"
                >
                  <Play className="h-3.5 w-3.5" /> Start
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleSimAction("pause")}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-amber-400/35 bg-amber-500/15 px-4 py-2 text-xs font-semibold text-amber-200 disabled:opacity-50 cursor-pointer"
                >
                  <Pause className="h-3.5 w-3.5" /> Pause
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleSimAction("stop")}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-rose-400/35 bg-rose-500/15 px-4 py-2 text-xs font-semibold text-rose-200 disabled:opacity-50 cursor-pointer"
                >
                  <Square className="h-3.5 w-3.5" /> Stop
                </button>
              </div>
              {notice && <p className="text-xs text-emerald-300">{notice}</p>}
              {error && <p className="text-xs text-rose-300">{error}</p>}
            </div>

            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-white">
                  Moderation Queue
                  {queue && (
                    <span className="ml-2 text-xs font-normal text-slate-400 tabular-nums">
                      ({queue.total} total · {queue.pending_review_count} pending review)
                    </span>
                  )}
                </h2>
                <div className="flex flex-wrap gap-1.5">
                  {QUEUE_FILTERS.map(([val, label]) => (
                    <button
                      key={val}
                      type="button"
                      onClick={() => {
                        setQueueStatus(val);
                        setQueuePage(1);
                      }}
                      className={`rounded-lg px-2.5 py-1 text-[11px] font-semibold cursor-pointer ${
                        queueStatus === val
                          ? "border border-kb-purple bg-kb-purple/25 text-white"
                          : "border border-kb-blue-soft/15 bg-kb-bg/60 text-slate-400 hover:text-white"
                      }`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
              {(() => {
                const queueItems = queue?.items ?? overview.flagged_or_removed_messages;
                if (queueLoading && !queue) {
                  return <p className="text-xs text-kb-blue-soft">Loading moderation queue...</p>;
                }
                if (queueItems.length === 0) {
                  return <p className="text-xs text-slate-400">No messages match this filter.</p>;
                }
                return (
                  <ul className="space-y-2">
                    {queueItems.map((msg) => (
                      <li
                        key={msg.id}
                        className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-kb-blue-soft/12 bg-kb-bg/65 p-4 text-xs"
                      >
                        <div className="space-y-1">
                          <p className="font-semibold text-white">
                            {msg.user_name}{" "}
                            <span className="font-normal text-slate-400">
                              on {msg.match_id} &middot; {msg.moderation_status}
                            </span>
                          </p>
                          <p className="text-slate-300">{msg.body}</p>
                          {msg.moderation_reason && (
                            <p className="text-[11px] text-rose-300">{msg.moderation_reason}</p>
                          )}
                        </div>
                        <div className="flex gap-2">
                          <button
                            type="button"
                            onClick={() => void handleModerate(msg.match_id, msg.id, "approved")}
                            className="inline-flex items-center gap-1 rounded-lg border border-emerald-400/35 bg-emerald-500/10 px-2.5 py-1.5 text-emerald-200 cursor-pointer"
                          >
                            <Check className="h-3 w-3" /> Approve
                          </button>
                          <button
                            type="button"
                            onClick={() => void handleModerate(msg.match_id, msg.id, "rejected")}
                            className="inline-flex items-center gap-1 rounded-lg border border-rose-400/35 bg-rose-500/10 px-2.5 py-1.5 text-rose-200 cursor-pointer"
                          >
                            <Trash2 className="h-3 w-3" /> Reject
                          </button>
                        </div>
                      </li>
                    ))}
                  </ul>
                );
              })()}
              {queue && queue.total > queue.page_size && (
                <div className="flex items-center justify-between pt-2 text-xs text-slate-400 tabular-nums">
                  <span>
                    Page {queue.page} of {Math.max(1, Math.ceil(queue.total / queue.page_size))}
                  </span>
                  <div className="flex gap-2">
                    <button
                      type="button"
                      disabled={queue.page <= 1 || queueLoading}
                      onClick={() => setQueuePage((prev) => Math.max(1, prev - 1))}
                      className="rounded-lg border border-kb-blue-soft/20 px-3 py-1 text-kb-blue-soft hover:text-white disabled:opacity-40 cursor-pointer"
                    >
                      Prev
                    </button>
                    <button
                      type="button"
                      disabled={!queue.has_more || queueLoading}
                      onClick={() => setQueuePage((prev) => prev + 1)}
                      className="rounded-lg border border-kb-blue-soft/20 px-3 py-1 text-kb-blue-soft hover:text-white disabled:opacity-40 cursor-pointer"
                    >
                      Next
                    </button>
                  </div>
                </div>
              )}
            </div>
          </div>
        ) : (
          <p className="mt-6 text-sm text-rose-200">{error ?? "Unavailable"}</p>
        )}
      </section>
    </main>
  );
}
