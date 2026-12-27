import { AlertTriangle, CircleDot, Flame, ShieldAlert, Zap } from "lucide-react";
import type { BallEvent } from "../types/api";
import type {
  DeliveryEventKind,
  DeliveryEventMeta,
  DerivedInningsScore,
} from "../utils/chatTimeline";

interface EventVisualTheme {
  card: string;
  badge: string;
  label: string;
  accentBar: string;
}

const EVENT_THEMES: Record<DeliveryEventKind, EventVisualTheme> = {
  wicket: {
    card: "border-rose-500/45 bg-gradient-to-r from-rose-950/75 via-kb-bg/90 to-rose-950/40 shadow-sm shadow-rose-900/30",
    badge: "border-rose-400/70 bg-rose-500/30 text-rose-100",
    label: "text-rose-200",
    accentBar: "bg-rose-500",
  },
  six: {
    card: "border-kb-purple/55 bg-gradient-to-r from-purple-950/80 via-kb-bg/90 to-fuchsia-950/45 shadow-sm shadow-kb-purple/30",
    badge: "border-fuchsia-400/70 bg-gradient-to-br from-fuchsia-600/80 to-kb-purple/90 text-white",
    label: "text-fuchsia-200",
    accentBar: "bg-gradient-to-b from-fuchsia-400 to-kb-purple",
  },
  four: {
    card: "border-kb-blue/50 bg-gradient-to-r from-sky-950/80 via-kb-bg/90 to-blue-950/45 shadow-sm shadow-kb-blue/25",
    badge: "border-cyan-300/70 bg-gradient-to-br from-cyan-500/80 to-kb-blue/90 text-white",
    label: "text-cyan-200",
    accentBar: "bg-gradient-to-b from-cyan-300 to-kb-blue",
  },
  no_ball: {
    card: "border-amber-400/45 bg-gradient-to-r from-amber-950/65 via-kb-bg/90 to-amber-950/30",
    badge: "border-amber-300/60 bg-amber-500/25 text-amber-100",
    label: "text-amber-200",
    accentBar: "bg-amber-400",
  },
  wide: {
    card: "border-amber-500/35 bg-gradient-to-r from-amber-950/50 via-kb-bg/85 to-kb-bg/80",
    badge: "border-amber-400/50 bg-amber-500/20 text-amber-200",
    label: "text-amber-200",
    accentBar: "bg-amber-500/80",
  },
  bye: {
    card: "border-slate-500/35 bg-kb-surface/60",
    badge: "border-slate-400/45 bg-slate-500/20 text-slate-100",
    label: "text-slate-200",
    accentBar: "bg-slate-400",
  },
  leg_bye: {
    card: "border-slate-500/35 bg-kb-surface/60",
    badge: "border-slate-400/45 bg-slate-500/20 text-slate-100",
    label: "text-slate-200",
    accentBar: "bg-slate-400",
  },
  penalty: {
    card: "border-orange-500/40 bg-orange-950/40",
    badge: "border-orange-400/50 bg-orange-500/25 text-orange-100",
    label: "text-orange-200",
    accentBar: "bg-orange-400",
  },
  three_runs: {
    card: "border-emerald-500/35 bg-gradient-to-r from-emerald-950/50 via-kb-bg/85 to-kb-bg/80",
    badge: "border-emerald-400/50 bg-emerald-500/20 text-emerald-100",
    label: "text-emerald-200",
    accentBar: "bg-emerald-400",
  },
  two_runs: {
    card: "border-emerald-500/30 bg-gradient-to-r from-emerald-950/40 via-kb-bg/85 to-kb-bg/80",
    badge: "border-emerald-400/40 bg-emerald-500/15 text-emerald-100",
    label: "text-emerald-200",
    accentBar: "bg-emerald-400/80",
  },
  one_run: {
    card: "border-kb-blue-soft/20 bg-kb-surface/55",
    badge: "border-kb-blue-soft/35 bg-kb-blue/20 text-kb-blue-soft",
    label: "text-slate-100",
    accentBar: "bg-kb-blue-soft/70",
  },
  other_runs: {
    card: "border-emerald-500/35 bg-emerald-950/35",
    badge: "border-emerald-400/50 bg-emerald-500/20 text-emerald-100",
    label: "text-emerald-200",
    accentBar: "bg-emerald-400",
  },
  dot: {
    card: "border-slate-600/30 bg-kb-bg/55",
    badge: "border-slate-500/40 bg-slate-700/35 text-slate-300",
    label: "text-slate-300",
    accentBar: "bg-slate-500/60",
  },
};

function EventIcon({ kind }: { kind: DeliveryEventKind }) {
  switch (kind) {
    case "wicket":
      return <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-rose-300" aria-hidden="true" />;
    case "six":
      return <Flame className="h-3.5 w-3.5 shrink-0 text-fuchsia-300" aria-hidden="true" />;
    case "four":
      return <Zap className="h-3.5 w-3.5 shrink-0 text-cyan-300" aria-hidden="true" />;
    case "wide":
    case "no_ball":
    case "penalty":
      return <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-300" aria-hidden="true" />;
    case "dot":
      return <CircleDot className="h-3.5 w-3.5 shrink-0 text-slate-400" aria-hidden="true" />;
    default:
      return null;
  }
}

export function ChatEventCard({
  ball,
  event,
  scoreAfterBall,
}: {
  ball: BallEvent;
  event: DeliveryEventMeta;
  scoreAfterBall: DerivedInningsScore | null;
}) {
  const theme = EVENT_THEMES[event.kind];
  const batterName = (ball.striker ?? ball.batter)?.trim() || null;
  const bowlerName = ball.bowler?.trim() || null;
  const matchupText =
    bowlerName && batterName
      ? `${bowlerName} to ${batterName}`
      : batterName
        ? batterName
        : bowlerName
          ? `Bowled by ${bowlerName}`
          : null;

  const isMajor = event.kind === "wicket" || event.kind === "six" || event.kind === "four";

  return (
    <article
      data-event-kind={event.kind}
      data-seq={ball.sequence_number}
      aria-label={`Match event: ${event.label}, Over ${ball.over_number}.${ball.ball_in_over}, sequence ${ball.sequence_number}`}
      className={`relative overflow-hidden rounded-2xl border px-3 py-2.5 pl-3.5 text-xs ${theme.card}`}
    >
      <span
        aria-hidden="true"
        className={`absolute inset-y-0 left-0 w-1 ${theme.accentBar}`}
      />
      <div className="flex items-start justify-between gap-2.5">
        <div className="flex min-w-0 items-start gap-2.5">
          <span
            className={`inline-flex h-8 min-w-8 shrink-0 items-center justify-center rounded-xl border px-1.5 text-xs font-black tabular-nums ${theme.badge}`}
          >
            {event.badge}
          </span>
          <div className="min-w-0 space-y-0.5">
            <div className="flex flex-wrap items-center gap-1.5">
              <EventIcon kind={event.kind} />
              <span
                className={`font-extrabold tracking-wide ${isMajor ? "text-xs" : "text-[11px]"} ${theme.label}`}
              >
                {event.label}
              </span>
              <span className="rounded bg-black/25 px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider text-slate-300">
                Inn {ball.innings_number} &middot; {ball.over_number}.{ball.ball_in_over}
              </span>
              {ball.is_simulated && (
                <span className="rounded border border-kb-purple/35 bg-kb-purple/15 px-1 py-0.5 text-[8px] font-semibold uppercase tracking-wider text-kb-blue-soft">
                  DEMO
                </span>
              )}
            </div>
            <p className="text-[11px] text-slate-300">{event.sublabel}</p>
            {matchupText && (
              <p className="truncate text-[10px] text-slate-400">{matchupText}</p>
            )}
          </div>
        </div>

        <div className="shrink-0 text-right tabular-nums">
          {scoreAfterBall && (
            <p className="text-[11px] font-bold text-white">
              {scoreAfterBall.runs}/{scoreAfterBall.wickets}
            </p>
          )}
          <p className="text-[9px] text-slate-400">
            {scoreAfterBall ? `${scoreAfterBall.overs} ov · ` : ""}#{ball.sequence_number}
          </p>
        </div>
      </div>
    </article>
  );
}
