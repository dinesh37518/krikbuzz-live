import { useMemo, useState } from "react";
import { Activity, BarChart3, Flame, GitBranch, TrendingUp, Zap } from "lucide-react";
import type {
  InningsAnalytics,
  MatchAnalyticsResponse,
  WicketTimelineEvent,
} from "../types/api";

const SERIES_COLORS = [
  { stroke: "#a855f7", fill: "rgba(168, 85, 247, 0.22)", badge: "bg-kb-purple/25 text-purple-200 border-kb-purple/50", bar: "#8b5cf6" },
  { stroke: "#38bdf8", fill: "rgba(56, 189, 248, 0.2)", badge: "bg-sky-500/20 text-sky-200 border-sky-400/50", bar: "#38bdf8" },
  { stroke: "#f59e0b", fill: "rgba(245, 158, 11, 0.18)", badge: "bg-amber-500/20 text-amber-200 border-amber-400/45", bar: "#f59e0b" },
  { stroke: "#34d399", fill: "rgba(52, 211, 153, 0.18)", badge: "bg-emerald-500/20 text-emerald-200 border-emerald-400/45", bar: "#34d399" },
] as const;

function colorFor(idx: number) {
  return SERIES_COLORS[idx % SERIES_COLORS.length]!;
}

/** Smooth horizontal tick generator for readable axes without label overlap. */
function makeTicks(maxVal: number, count = 4): number[] {
  if (maxVal <= 0) return [0];
  const step = Math.max(1, Math.ceil(maxVal / count));
  const out: number[] = [];
  for (let v = 0; v < maxVal; v += step) out.push(v);
  out.push(maxVal);
  return out;
}

function WormChart({ innings }: { innings: InningsAnalytics[] }) {
  const [hoverOver, setHoverOver] = useState<number | null>(null);
  const series = innings.filter((i) => i.overs_summary.length > 0 && !i.is_super_over);
  const superOvers = innings.filter((i) => i.overs_summary.length > 0 && i.is_super_over);

  const width = 680;
  const height = 270;
  const padL = 48;
  const padR = 20;
  const padT = 20;
  const padB = 38;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const maxOver = Math.max(1, ...series.flatMap((i) => i.overs_summary.map((p) => p.over)));
  const targetVal = Math.max(0, ...series.map((i) => i.target_runs ?? 0));
  const maxRuns = Math.max(
    10,
    targetVal,
    ...series.flatMap((i) => i.overs_summary.map((p) => p.cumulative_runs)),
  );
  const xTicks = makeTicks(maxOver, Math.min(maxOver, 6));
  const yTicks = makeTicks(maxRuns, 4);

  const xPos = (ov: number) => padL + (ov / maxOver) * plotW;
  const yPos = (runs: number) => padT + plotH - (runs / maxRuns) * plotH;

  return (
    <div className="glass-panel space-y-4 rounded-3xl p-5 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-bold text-white sm:text-base">
            <TrendingUp className="h-4 w-4 text-kb-purple" aria-hidden="true" />
            Worm Graph — Innings Run Progression
          </h3>
          <p className="text-[11px] text-slate-400">
            Cumulative runs per over with wicket milestones (hover or tap any over).
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {series.map((inn, idx) => (
            <span
              key={inn.innings_number}
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[10px] font-semibold ${colorFor(idx).badge}`}
            >
              <span
                className="h-2 w-2 rounded-full"
                style={{ backgroundColor: colorFor(idx).stroke }}
                aria-hidden="true"
              />
              {inn.batting_team} ({inn.total_runs ?? 0}/{inn.wickets ?? 0})
            </span>
          ))}
        </div>
      </div>

      <div className="relative overflow-x-auto">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          className="h-auto w-full min-w-[320px]"
          role="img"
          aria-label="Worm graph comparing cumulative runs across overs"
        >
          {/* Horizontal gridlines */}
          {yTicks.map((t) => (
            <g key={`y-${t}`}>
              <line
                x1={padL}
                x2={width - padR}
                y1={yPos(t)}
                y2={yPos(t)}
                stroke="rgba(165,180,252,0.12)"
                strokeDasharray="4 4"
              />
              <text
                x={padL - 8}
                y={yPos(t) + 4}
                textAnchor="end"
                fontSize="10"
                fill="#94a3b8"
              >
                {t}
              </text>
            </g>
          ))}

          {/* X axis labels */}
          {xTicks.map((t) => (
            <text
              key={`x-${t}`}
              x={xPos(t)}
              y={height - 14}
              textAnchor="middle"
              fontSize="10"
              fill="#94a3b8"
            >
              {t === 0 ? "0" : `Ov ${t}`}
            </text>
          ))}

          {/* Target dashed line when chasing */}
          {targetVal > 0 && (
            <g>
              <line
                x1={padL}
                x2={width - padR}
                y1={yPos(targetVal)}
                y2={yPos(targetVal)}
                stroke="#f59e0b"
                strokeDasharray="6 4"
                strokeOpacity="0.7"
              />
              <text
                x={width - padR - 4}
                y={Math.max(14, yPos(targetVal) - 5)}
                textAnchor="end"
                fontSize="10"
                fontWeight="600"
                fill="#fbbf24"
              >
                Target {targetVal}
              </text>
            </g>
          )}

          {/* Hover vertical guide */}
          {hoverOver !== null && (
            <line
              x1={xPos(hoverOver)}
              x2={xPos(hoverOver)}
              y1={padT}
              y2={padT + plotH}
              stroke="rgba(248,250,252,0.28)"
              strokeDasharray="3 3"
            />
          )}

          {/* Innings lines + wicket markers */}
          {series.map((inn, idx) => {
            const c = colorFor(idx);
            const pathD = [
              `M ${xPos(0)} ${yPos(0)}`,
              ...inn.overs_summary.map((p) => `L ${xPos(p.over)} ${yPos(p.cumulative_runs)}`),
            ].join(" ");
            return (
              <g key={inn.innings_number}>
                <path
                  d={pathD}
                  fill="none"
                  stroke={c.stroke}
                  strokeWidth="2.8"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                {inn.overs_summary.map((p) => (
                  <g
                    key={`${inn.innings_number}-${p.over}`}
                    onMouseEnter={() => setHoverOver(p.over)}
                    onClick={() => setHoverOver(p.over)}
                    className="cursor-pointer"
                  >
                    <circle
                      cx={xPos(p.over)}
                      cy={yPos(p.cumulative_runs)}
                      r={p.wickets > 0 ? 5.2 : hoverOver === p.over ? 4.5 : 2.6}
                      fill={p.wickets > 0 ? "#ef4444" : c.stroke}
                      stroke={p.wickets > 0 ? "#fecaca" : "#08080d"}
                      strokeWidth={p.wickets > 0 ? 1.6 : 1}
                    />
                    {p.wickets > 0 && (
                      <text
                        x={xPos(p.over)}
                        y={yPos(p.cumulative_runs) - 9}
                        textAnchor="middle"
                        fontSize="9"
                        fontWeight="700"
                        fill="#fca5a5"
                      >
                        {p.wickets > 1 ? `${p.wickets}W` : "W"}
                      </text>
                    )}
                  </g>
                ))}
              </g>
            );
          })}
        </svg>
      </div>

      {/* Selected / hovered over readout */}
      {hoverOver !== null && (
        <div
          role="status"
          aria-live="polite"
          className="flex flex-wrap items-center gap-3 rounded-2xl border border-kb-blue-soft/20 bg-kb-bg/75 px-4 py-2.5 text-xs tabular-nums"
        >
          <span className="font-bold text-kb-blue-soft">Over {hoverOver}</span>
          {series.map((inn, idx) => {
            const pt = inn.overs_summary.find((p) => p.over === hoverOver);
            if (!pt) return null;
            return (
              <span key={inn.innings_number} className="inline-flex items-center gap-1.5 text-slate-200">
                <span className="h-2 w-2 rounded-full" style={{ backgroundColor: colorFor(idx).stroke }} />
                <strong>{inn.batting_team}:</strong> {pt.cumulative_runs}/{pt.cumulative_wickets}
                <span className="text-slate-400">({pt.runs} in ov · RR {pt.run_rate.toFixed(2)})</span>
              </span>
            );
          })}
        </div>
      )}

      {superOvers.length > 0 && (
        <div className="rounded-2xl border border-amber-400/30 bg-amber-500/10 p-3 text-xs text-amber-100">
          <strong>Super Over:</strong>{" "}
          {superOvers.map((s) => `${s.batting_team} ${s.total_runs ?? 0}/${s.wickets ?? 0} (${s.overs ?? "–"} ov)`).join(" · ")}
        </div>
      )}
    </div>
  );
}

function ManhattanChart({ innings }: { innings: InningsAnalytics[] }) {
  const validInnings = innings.filter((i) => i.overs_summary.length > 0);
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [activeOver, setActiveOver] = useState<number | null>(null);
  const current = validInnings[Math.min(selectedIdx, validInnings.length - 1)];
  if (!current) return null;

  const width = 680;
  const height = 240;
  const padL = 40;
  const padR = 16;
  const padT = 26;
  const padB = 34;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;
  const count = Math.max(1, current.overs_summary.length);
  const maxRuns = Math.max(6, ...current.overs_summary.map((p) => p.runs));
  const barGap = 4;
  const barW = Math.max(8, (plotW - barGap * (count - 1)) / count);
  const c = colorFor(selectedIdx);

  const selectedPt = current.overs_summary.find((p) => p.over === activeOver) ?? current.overs_summary[current.overs_summary.length - 1];

  return (
    <div className="glass-panel space-y-4 rounded-3xl p-5 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-bold text-white sm:text-base">
            <BarChart3 className="h-4 w-4 text-sky-400" aria-hidden="true" />
            Manhattan Graph — Runs Per Over
          </h3>
          <p className="text-[11px] text-slate-400">
            Over-by-over scoring with boundary, extra, and wicket markers.
          </p>
        </div>
        {validInnings.length > 1 && (
          <div className="flex flex-wrap gap-1.5" role="group" aria-label="Select innings for Manhattan graph">
            {validInnings.map((inn, idx) => (
              <button
                key={inn.innings_number}
                type="button"
                onClick={() => {
                  setSelectedIdx(idx);
                  setActiveOver(null);
                }}
                className={`rounded-xl px-3 py-1 text-[11px] font-semibold cursor-pointer ${
                  idx === selectedIdx
                    ? "bg-gradient-to-r from-kb-purple to-kb-blue text-white"
                    : "border border-kb-blue-soft/20 bg-kb-bg/60 text-slate-300 hover:text-white"
                }`}
              >
                {inn.batting_team}{inn.is_super_over ? " (SO)" : ""}
              </button>
            ))}
          </div>
        )}
      </div>

      <div className="overflow-x-auto">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          className="h-auto w-full min-w-[320px]"
          role="img"
          aria-label={`Manhattan bar chart for ${current.batting_team}`}
        >
          {makeTicks(maxRuns, 3).map((t) => {
            const y = padT + plotH - (t / maxRuns) * plotH;
            return (
              <g key={t}>
                <line x1={padL} x2={width - padR} y1={y} y2={y} stroke="rgba(165,180,252,0.1)" strokeDasharray="3 4" />
                <text x={padL - 6} y={y + 3} textAnchor="end" fontSize="10" fill="#94a3b8">{t}</text>
              </g>
            );
          })}
          {current.overs_summary.map((p, idx) => {
            const x = padL + idx * (barW + barGap);
            const h = Math.max(2, (p.runs / maxRuns) * plotH);
            const y = padT + plotH - h;
            const hasBoundary = p.boundaries_fours > 0 || p.boundaries_sixes > 0;
            const fill = p.wickets > 0 ? "#ef4444" : hasBoundary ? "#a855f7" : c.bar;
            return (
              <g
                key={p.over}
                onMouseEnter={() => setActiveOver(p.over)}
                onClick={() => setActiveOver(p.over)}
                className="cursor-pointer"
              >
                <rect
                  x={x}
                  y={y}
                  width={barW}
                  height={h}
                  rx="4"
                  fill={fill}
                  fillOpacity={activeOver === p.over ? 1 : 0.82}
                />
                {p.wickets > 0 && (
                  <g>
                    <circle cx={x + barW / 2} cy={Math.max(10, y - 10)} r="7" fill="#ef4444" />
                    <text x={x + barW / 2} y={Math.max(13, y - 7)} textAnchor="middle" fontSize="8" fontWeight="700" fill="#fff">
                      {p.wickets > 1 ? `${p.wickets}W` : "W"}
                    </text>
                  </g>
                )}
                <text x={x + barW / 2} y={height - 14} textAnchor="middle" fontSize="9.5" fill="#94a3b8">
                  {p.over}
                </text>
              </g>
            );
          })}
        </svg>
      </div>

      {selectedPt && (
        <div className="flex flex-wrap items-center gap-3 rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/75 px-4 py-2 text-xs text-slate-200 tabular-nums">
          <span className="font-bold text-kb-blue-soft">Over {selectedPt.over}</span>
          <span><strong>{selectedPt.runs}</strong> runs</span>
          <span>{selectedPt.boundaries_fours} fours</span>
          <span>{selectedPt.boundaries_sixes} sixes</span>
          <span>{selectedPt.extras} extras</span>
          <span className={selectedPt.wickets > 0 ? "font-semibold text-rose-300" : "text-slate-400"}>
            {selectedPt.wickets} wkt{selectedPt.wickets === 1 ? "" : "s"}
          </span>
        </div>
      )}
    </div>
  );
}

function RunRateChart({ innings }: { innings: InningsAnalytics[] }) {
  const [hoverOver, setHoverOver] = useState<number | null>(null);
  const valid = innings.filter((i) => i.overs_summary.length > 0 && !i.is_super_over);
  const chase = valid.find((i) => i.required_run_rate !== null || i.target_runs !== null);
  const targetInn = chase ?? valid[valid.length - 1];
  if (!targetInn) return null;

  const width = 680;
  const height = 225;
  const padL = 44;
  const padR = 20;
  const padT = 18;
  const padB = 34;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const allVals = targetInn.overs_summary.flatMap((p) => [p.run_rate, ...(p.required_run_rate !== null ? [p.required_run_rate] : [])]);
  const maxRR = Math.max(6, Math.ceil(Math.max(...allVals, 1)));
  const maxOver = Math.max(1, targetInn.overs_summary[targetInn.overs_summary.length - 1]?.over ?? 1);
  const xPos = (ov: number) => padL + ((ov - 1) / Math.max(1, maxOver - 1)) * plotW;
  const yPos = (rr: number) => padT + plotH - (rr / maxRR) * plotH;

  const crrPath = targetInn.overs_summary
    .map((p, idx) => `${idx === 0 ? "M" : "L"} ${xPos(p.over)} ${yPos(p.run_rate)}`)
    .join(" ");
  const rrrPts = targetInn.overs_summary.filter((p) => p.required_run_rate !== null);
  const rrrPath = rrrPts
    .map((p, idx) => `${idx === 0 ? "M" : "L"} ${xPos(p.over)} ${yPos(p.required_run_rate ?? 0)}`)
    .join(" ");
  const activePt = hoverOver !== null ? targetInn.overs_summary.find((p) => p.over === hoverOver) ?? null : null;

  return (
    <div className="glass-panel space-y-4 rounded-3xl p-5 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-bold text-white sm:text-base">
            <Activity className="h-4 w-4 text-emerald-400" aria-hidden="true" />
            Run Rate Progression — {targetInn.batting_team}
          </h3>
          <p className="text-[11px] text-slate-400">
            Current run rate{rrrPts.length > 0 ? " vs required run rate chase pace" : ""} (hover or tap any over).
          </p>
        </div>
        <div className="flex flex-wrap gap-2 text-xs tabular-nums">
          {targetInn.run_rate !== null && (
            <span className="rounded-full border border-sky-400/40 bg-sky-500/15 px-2.5 py-0.5 font-semibold text-sky-200">
              CRR {targetInn.run_rate.toFixed(2)}
            </span>
          )}
          {targetInn.required_run_rate !== null && (
            <span className="rounded-full border border-amber-400/45 bg-amber-500/15 px-2.5 py-0.5 font-semibold text-amber-200">
              RRR {targetInn.required_run_rate.toFixed(2)}
            </span>
          )}
          {targetInn.target_runs !== null && (
            <span className="rounded-full border border-kb-purple/45 bg-kb-purple/15 px-2.5 py-0.5 text-kb-blue-soft">
              Target {targetInn.target_runs}
              {targetInn.runs_remaining !== null ? ` · Need ${targetInn.runs_remaining}` : ""}
            </span>
          )}
        </div>
      </div>

      <div className="overflow-x-auto">
        <svg viewBox={`0 0 ${width} ${height}`} className="h-auto w-full min-w-[280px]" role="img" aria-label="Run rate progression chart">
          {makeTicks(maxRR, 3).map((t) => (
            <g key={t}>
              <line x1={padL} x2={width - padR} y1={yPos(t)} y2={yPos(t)} stroke="rgba(165,180,252,0.12)" strokeDasharray="3 4" />
              <text x={padL - 6} y={yPos(t) + 3} textAnchor="end" fontSize="10" fill="#94a3b8">{t}</text>
            </g>
          ))}
          {hoverOver !== null && (
            <line
              x1={xPos(hoverOver)}
              x2={xPos(hoverOver)}
              y1={padT}
              y2={padT + plotH}
              stroke="rgba(248,250,252,0.28)"
              strokeDasharray="3 3"
            />
          )}
          <path d={crrPath} fill="none" stroke="#38bdf8" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
          {rrrPath && (
            <path d={rrrPath} fill="none" stroke="#f59e0b" strokeWidth="2.2" strokeDasharray="6 4" strokeLinecap="round" />
          )}
          {targetInn.overs_summary.map((p) => (
            <g
              key={p.over}
              onMouseEnter={() => setHoverOver(p.over)}
              onClick={() => setHoverOver(p.over)}
              className="cursor-pointer"
            >
              <circle
                cx={xPos(p.over)}
                cy={yPos(p.run_rate)}
                r={hoverOver === p.over ? 5 : 2.8}
                fill="#38bdf8"
                stroke="#08080d"
                strokeWidth="1.2"
              />
              {p.required_run_rate !== null && (
                <circle
                  cx={xPos(p.over)}
                  cy={yPos(p.required_run_rate)}
                  r={hoverOver === p.over ? 4.5 : 2.2}
                  fill="#f59e0b"
                  stroke="#08080d"
                  strokeWidth="1"
                />
              )}
              <text x={xPos(p.over)} y={height - 12} textAnchor="middle" fontSize="9.5" fill="#94a3b8">
                {p.over}
              </text>
            </g>
          ))}
        </svg>
      </div>

      {activePt && (
        <div
          role="status"
          aria-live="polite"
          className="flex flex-wrap items-center gap-3 rounded-2xl border border-kb-blue-soft/20 bg-kb-bg/75 px-4 py-2 text-xs text-slate-200 tabular-nums"
        >
          <span className="font-bold text-kb-blue-soft">Over {activePt.over}</span>
          <span><strong>CRR:</strong> {activePt.run_rate.toFixed(2)}</span>
          {activePt.required_run_rate !== null && (
            <span className="text-amber-200"><strong>RRR:</strong> {activePt.required_run_rate.toFixed(2)}</span>
          )}
          <span className="text-slate-400">
            Score {activePt.cumulative_runs}/{activePt.cumulative_wickets}
          </span>
        </div>
      )}
    </div>
  );
}

function WicketTimeline({ innings }: { innings: InningsAnalytics[] }) {
  const [selected, setSelected] = useState<{ team: string; event: WicketTimelineEvent } | null>(null);
  const withWickets = innings.filter((i) => i.wicket_timeline.length > 0);
  if (withWickets.length === 0) return null;

  return (
    <div className="glass-panel space-y-4 rounded-3xl p-5 sm:p-6">
      <h3 className="flex items-center gap-2 text-sm font-bold text-white sm:text-base">
        <Zap className="h-4 w-4 text-rose-400" aria-hidden="true" />
        Wicket Timeline
      </h3>
      <div className="space-y-4">
        {withWickets.map((inn) => (
          <div key={inn.innings_number} className="space-y-2">
            <p className="text-xs font-semibold text-kb-blue-soft">{inn.batting_team}</p>
            <div className="flex flex-wrap gap-2">
              {inn.wicket_timeline.map((ev) => {
                const isSel = selected?.team === inn.batting_team && selected.event.wicket_number === ev.wicket_number;
                return (
                  <button
                    key={`${inn.innings_number}-${ev.wicket_number}`}
                    type="button"
                    onClick={() => setSelected({ team: inn.batting_team, event: ev })}
                    className={`rounded-xl border px-3 py-1.5 text-xs font-semibold tabular-nums transition cursor-pointer ${
                      isSel
                        ? "border-rose-400 bg-rose-500/30 text-white"
                        : "border-rose-500/35 bg-rose-500/10 text-rose-200 hover:bg-rose-500/20"
                    }`}
                  >
                    W{ev.wicket_number}
                    {ev.team_score ? ` · ${ev.team_score}` : ""}
                    {ev.over_ball ? ` (${ev.over_ball})` : ""}
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </div>
      {selected && (
        <div role="status" className="rounded-2xl border border-rose-400/30 bg-kb-bg/75 p-3.5 text-xs text-slate-200">
          <strong className="text-rose-200">
            {selected.team} — Wicket {selected.event.wicket_number}
          </strong>
          {selected.event.team_score ? ` at ${selected.event.team_score}` : ""}
          {selected.event.over_ball ? ` (${selected.event.over_ball} ov)` : ""}
          {selected.event.batter ? ` · Batter: ${selected.event.batter}` : ""}
          {selected.event.bowler ? ` · Bowler: ${selected.event.bowler}` : ""}
          {selected.event.dismissal ? ` · ${selected.event.dismissal}` : ""}
        </div>
      )}
    </div>
  );
}

function PartnershipBars({ innings }: { innings: InningsAnalytics[] }) {
  const withP = innings.filter((i) => i.partnerships.length > 0);
  if (withP.length === 0) return null;

  return (
    <div className="glass-panel space-y-4 rounded-3xl p-5 sm:p-6">
      <h3 className="flex items-center gap-2 text-sm font-bold text-white sm:text-base">
        <GitBranch className="h-4 w-4 text-kb-blue-soft" aria-hidden="true" />
        Partnership Progression
      </h3>
      <div className="space-y-4">
        {withP.map((inn) => {
          const maxP = Math.max(1, ...inn.partnerships.map((p) => p.runs ?? 0));
          return (
            <div key={inn.innings_number} className="space-y-2">
              <p className="text-xs font-semibold text-kb-blue-soft">{inn.batting_team}</p>
              <div className="space-y-2">
                {inn.partnerships.map((p, idx) => (
                  <div key={`${inn.innings_number}-${idx}`} className="space-y-1 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-slate-200">
                        {p.batter_one && p.batter_two
                          ? `${p.batter_one} & ${p.batter_two}`
                          : p.label}
                      </span>
                      {p.runs !== null && (
                        <span className="font-semibold text-white tabular-nums">
                          {p.runs} runs{p.balls !== null ? ` (${p.balls}b)` : ""}
                        </span>
                      )}
                    </div>
                    {p.runs !== null && (
                      <div className="h-2.5 overflow-hidden rounded-full bg-kb-bg/80">
                        <div
                          className="h-full rounded-full bg-gradient-to-r from-kb-purple to-sky-400"
                          style={{ width: `${Math.max(4, Math.round((p.runs / maxP) * 100))}%` }}
                        />
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function CricketAnalytics({
  analytics,
  loading = false,
}: {
  analytics: MatchAnalyticsResponse | null;
  loading?: boolean;
}) {
  const maxTotal = useMemo(
    () => Math.max(1, ...(analytics?.innings.map((i) => i.total_runs ?? 0) ?? [1])),
    [analytics],
  );

  if (loading) {
    return (
      <div className="glass-panel rounded-3xl p-8 text-center text-xs text-kb-blue-soft">
        Loading match analytics...
      </div>
    );
  }

  if (!analytics || analytics.innings.length === 0) {
    return (
      <div className="glass-panel rounded-3xl p-8 text-center text-xs text-slate-300">
        Over-by-over data is not available for this match.
      </div>
    );
  }

  const inningsWithPhases = analytics.innings.filter((i) => i.phase_breakdown.length > 0);
  const inningsWithBoundaries = analytics.innings.filter((i) => i.boundary_distribution !== null);

  return (
    <div className="space-y-5">
      {/* Innings Comparison (always grounded in real totals + computed RR when overs > 0) */}
      <div className="glass-panel space-y-4 rounded-3xl p-5 sm:p-6">
        <h3 className="flex items-center gap-2 text-sm font-bold text-white sm:text-base">
          <Flame className="h-4 w-4 text-amber-400" aria-hidden="true" />
          Innings Comparison
        </h3>
        <div className="space-y-3">
          {analytics.innings.map((inn, idx) => {
            const pct = Math.max(4, Math.round(((inn.total_runs ?? 0) / maxTotal) * 100));
            const c = colorFor(idx);
            return (
              <div key={inn.innings_number} className="space-y-1.5 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold text-white">
                    {inn.label}
                    {inn.is_super_over && (
                      <span className="ml-2 rounded-full border border-amber-400/40 bg-amber-500/15 px-2 py-0.5 text-[10px] text-amber-200">
                        Super Over
                      </span>
                    )}
                  </span>
                  <span className="font-bold text-white tabular-nums">
                    {inn.total_runs ?? "–"}/{inn.wickets ?? 0}
                    {inn.overs ? ` (${inn.overs} ov)` : ""}
                    {inn.run_rate !== null && (
                      <span className="ml-2 font-normal text-kb-blue-soft">RR {inn.run_rate.toFixed(2)}</span>
                    )}
                  </span>
                </div>
                <div className="h-3 overflow-hidden rounded-full bg-kb-bg/80">
                  <div
                    className="h-full rounded-full transition-all duration-300"
                    style={{ width: `${pct}%`, background: `linear-gradient(90deg, ${c.stroke}, #2563eb)` }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Over-by-over broadcast suite (only rendered when genuine over-by-over data exists) */}
      {analytics.has_over_by_over ? (
        <>
          <WormChart innings={analytics.innings} />
          <div className="grid gap-5 lg:grid-cols-2">
            <ManhattanChart innings={analytics.innings} />
            <RunRateChart innings={analytics.innings} />
          </div>
          {inningsWithPhases.length > 0 && (
            <div className="glass-panel space-y-3 rounded-3xl p-5 sm:p-6">
              <h3 className="text-sm font-bold text-white sm:text-base">
                Phase Breakdown (Powerplay · Middle · Death)
              </h3>
              <div className="grid gap-4 md:grid-cols-2">
                {inningsWithPhases.map((inn) => (
                  <div key={inn.innings_number} className="space-y-2 rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/60 p-4">
                    <p className="text-xs font-semibold text-kb-blue-soft">{inn.batting_team}</p>
                    <div className="grid grid-cols-3 gap-2 text-center text-xs tabular-nums">
                      {inn.phase_breakdown.map((ph) => (
                        <div key={ph.phase} className="rounded-xl border border-kb-blue-soft/10 bg-kb-surface/60 p-2.5">
                          <p className="text-[10px] font-medium uppercase tracking-wider text-slate-400">
                            {ph.phase}
                          </p>
                          <p className="mt-1 text-sm font-bold text-white">
                            {ph.runs}/{ph.wickets}
                          </p>
                          <p className="text-[10px] text-kb-blue-soft">RR {ph.run_rate.toFixed(1)}</p>
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </>
      ) : (
        <div className="glass-card space-y-1.5 rounded-2xl border border-kb-blue-soft/15 px-5 py-4 text-xs text-slate-300">
          <p className="font-semibold text-kb-blue-soft">
            Worm · Manhattan · Run Rate · Phase Breakdown
          </p>
          <p className="text-slate-400">
            {analytics.unavailable_reason ?? "Over-by-over data is not available for this match."}
          </p>
        </div>
      )}

      {/* Boundary Distribution (only when real ball or batting 4s/6s exist) */}
      {inningsWithBoundaries.length > 0 && (
        <div className="glass-panel space-y-3 rounded-3xl p-5 sm:p-6">
          <h3 className="text-sm font-bold text-white sm:text-base">Boundary Distribution</h3>
          <div className="grid gap-4 md:grid-cols-2">
            {inningsWithBoundaries.map((inn) => {
              const bd = inn.boundary_distribution!;
              return (
                <div key={inn.innings_number} className="space-y-2 rounded-2xl border border-kb-blue-soft/15 bg-kb-bg/60 p-4 text-xs tabular-nums">
                  <p className="font-semibold text-kb-blue-soft">{inn.batting_team}</p>
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                    <div className="rounded-xl bg-kb-surface/60 p-2.5">
                      <p className="text-[10px] text-slate-400">Fours</p>
                      <p className="text-base font-bold text-sky-300">{bd.fours}</p>
                      <p className="text-[10px] text-slate-400">{bd.fours_runs} runs</p>
                    </div>
                    <div className="rounded-xl bg-kb-surface/60 p-2.5">
                      <p className="text-[10px] text-slate-400">Sixes</p>
                      <p className="text-base font-bold text-purple-300">{bd.sixes}</p>
                      <p className="text-[10px] text-slate-400">{bd.sixes_runs} runs</p>
                    </div>
                    {bd.dot_balls !== null && (
                      <div className="rounded-xl bg-kb-surface/60 p-2.5">
                        <p className="text-[10px] text-slate-400">Dots</p>
                        <p className="text-base font-bold text-white">{bd.dot_balls}</p>
                      </div>
                    )}
                    {bd.singles_twos_threes !== null && (
                      <div className="rounded-xl bg-kb-surface/60 p-2.5">
                        <p className="text-[10px] text-slate-400">1s / 2s / 3s</p>
                        <p className="text-base font-bold text-emerald-300">{bd.singles_twos_threes}</p>
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      <WicketTimeline innings={analytics.innings} />
      <PartnershipBars innings={analytics.innings} />

      <p className="text-center text-[11px] text-slate-500">
        Shot-zone / wagon-wheel data is not available for this match.
      </p>
    </div>
  );
}
