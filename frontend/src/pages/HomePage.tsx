import { useEffect, useState } from "react";
import { Activity, Database, Server } from "lucide-react";
import { fetchHealth } from "../services/api";
import type { HealthResponse } from "../types/api";

type HealthState =
  | { kind: "checking" }
  | { kind: "reachable"; data: HealthResponse }
  | { kind: "offline" };

export function HomePage() {
  const [health, setHealth] = useState<HealthState>({ kind: "checking" });

  useEffect(() => {
    const controller = new AbortController();

    fetchHealth(controller.signal)
      .then((data) => {
        setHealth({ kind: "reachable", data });
      })
      .catch((error: unknown) => {
        if (error instanceof DOMException && error.name === "AbortError") {
          return;
        }
        setHealth({ kind: "offline" });
      });

    return () => controller.abort();
  }, []);

  const apiLabel =
    health.kind === "checking"
      ? "Checking..."
      : health.kind === "reachable"
        ? `Reachable (${health.data.environment})`
        : "Offline";

  const databaseLabel =
    health.kind === "reachable"
      ? health.data.database === "not_configured"
        ? "Not configured"
        : "Configured (unverified)"
      : "Unavailable";

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-5xl flex-col justify-center px-5 py-12 sm:px-8">
      <section className="glass-panel relative overflow-hidden rounded-3xl p-8 sm:p-12">
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -top-24 -right-24 h-64 w-64 rounded-full bg-kb-purple/20 blur-3xl"
        />
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -bottom-24 -left-24 h-64 w-64 rounded-full bg-kb-blue/20 blur-3xl"
        />

        <div className="relative z-10 space-y-8">
          <header className="space-y-4">
            <p className="inline-flex items-center gap-2 rounded-full border border-kb-blue-soft/25 bg-kb-surface/70 px-3.5 py-1 text-xs font-medium tracking-wide text-kb-blue-soft">
              <Activity className="h-3.5 w-3.5 text-kb-purple" aria-hidden="true" />
              Phase 00 Foundation
            </p>
            <h1 className="text-4xl font-semibold tracking-tight text-white sm:text-5xl">
              Krikbuzz{" "}
              <span className="bg-gradient-to-r from-kb-purple via-kb-blue-soft to-kb-blue bg-clip-text text-transparent">
                Live
              </span>
            </h1>
            <p className="max-w-2xl text-lg text-kb-blue-soft/90">
              Feel the Cricket. Live the Moment.
            </p>
            <p className="max-w-2xl text-sm leading-relaxed text-slate-300">
              Foundation shell initialized for the real-time cricket match centre. Live scorecards
              (including the always-live <code className="text-kb-blue-soft">demo</code> match),
              authentication, commentary, predictions, and fan chat will connect in upcoming phases
              using persisted backend data.
            </p>
          </header>

          <dl className="grid gap-4 sm:grid-cols-2">
            <div className="rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/60 p-4">
              <dt className="flex items-center gap-2 text-xs font-medium uppercase tracking-wider text-slate-400">
                <Server className="h-4 w-4 text-kb-purple" aria-hidden="true" />
                Backend API
              </dt>
              <dd
                className="mt-2 text-sm font-medium text-white"
                data-testid="backend-status"
              >
                {apiLabel}
              </dd>
            </div>

            <div className="rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/60 p-4">
              <dt className="flex items-center gap-2 text-xs font-medium uppercase tracking-wider text-slate-400">
                <Database className="h-4 w-4 text-kb-blue" aria-hidden="true" />
                Database Status
              </dt>
              <dd
                className="mt-2 text-sm font-medium text-white"
                data-testid="database-status"
              >
                {databaseLabel}
              </dd>
            </div>
          </dl>
        </div>
      </section>
    </main>
  );
}
