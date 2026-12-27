import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CricketAnalytics } from "../src/components/CricketAnalytics";
import { App } from "../src/App";
import type { MatchAnalyticsResponse } from "../src/types/api";

const FULL_ANALYTICS: MatchAnalyticsResponse = {
  match_id: "demo",
  source: "simulator",
  match_format: "T20",
  is_demo: true,
  has_over_by_over: true,
  has_wickets_timeline: true,
  has_partnerships: true,
  has_boundaries: true,
  shot_zone_available: false,
  attribution: "Simulated demo data — not official cricket statistics.",
  unavailable_reason: null,
  innings: [
    {
      innings_number: 1,
      label: "Krikbuzz Strikers Inning 1",
      batting_team: "Krikbuzz Strikers",
      total_runs: 26,
      wickets: 1,
      overs: "2.0",
      run_rate: 13.0,
      target_runs: null,
      runs_remaining: null,
      required_run_rate: null,
      is_super_over: false,
      overs_summary: [
        { over: 1, runs: 14, cumulative_runs: 14, wickets: 1, cumulative_wickets: 1, boundaries_fours: 1, boundaries_sixes: 1, extras: 1, run_rate: 14.0, required_run_rate: null },
        { over: 2, runs: 12, cumulative_runs: 26, wickets: 0, cumulative_wickets: 1, boundaries_fours: 2, boundaries_sixes: 0, extras: 0, run_rate: 13.0, required_run_rate: null },
      ],
      phase_breakdown: [
        { phase: "Powerplay", overs_range: "1-6", runs: 26, wickets: 1, fours: 3, sixes: 1, run_rate: 13.0 },
      ],
      wicket_timeline: [
        { wicket_number: 1, over_ball: "0.5", batter: "A. Verma", bowler: "R. Khan", team_score: "12/1", dismissal: "caught" },
      ],
      partnerships: [
        { wicket_number: 1, label: "Wicket 1: 12 (5)", batter_one: "A. Verma", batter_two: "S. Gill", runs: 12, balls: 5, duration: null },
      ],
      boundary_distribution: { dot_balls: 2, singles_twos_threes: 5, fours: 3, sixes: 1, extras_balls: 1, fours_runs: 12, sixes_runs: 6 },
    },
    {
      innings_number: 2,
      label: "Neon Titans Inning 2",
      batting_team: "Neon Titans",
      total_runs: 11,
      wickets: 0,
      overs: "1.0",
      run_rate: 11.0,
      target_runs: 27,
      runs_remaining: 16,
      required_run_rate: 0.84,
      is_super_over: false,
      overs_summary: [
        { over: 1, runs: 11, cumulative_runs: 11, wickets: 0, cumulative_wickets: 0, boundaries_fours: 2, boundaries_sixes: 0, extras: 0, run_rate: 11.0, required_run_rate: 0.84 },
      ],
      phase_breakdown: [
        { phase: "Powerplay", overs_range: "1-6", runs: 11, wickets: 0, fours: 2, sixes: 0, run_rate: 11.0 },
      ],
      wicket_timeline: [],
      partnerships: [],
      boundary_distribution: { dot_balls: 1, singles_twos_threes: 3, fours: 2, sixes: 0, extras_balls: 0, fours_runs: 8, sixes_runs: 0 },
    },
  ],
};

const SUMMARY_ONLY_ANALYTICS: MatchAnalyticsResponse = {
  match_id: "cricketdata:03a16c03",
  source: "provider",
  match_format: "ODI",
  is_demo: false,
  has_over_by_over: false,
  has_wickets_timeline: false,
  has_partnerships: false,
  has_boundaries: false,
  shot_zone_available: false,
  attribution: "Data powered by CricketData.org",
  unavailable_reason: "Over-by-over data is not available for this match.",
  innings: [
    {
      innings_number: 1,
      label: "Sri Lanka Inning 1",
      batting_team: "Sri Lanka",
      total_runs: 311,
      wickets: 5,
      overs: "50",
      run_rate: 6.22,
      target_runs: null,
      runs_remaining: null,
      required_run_rate: null,
      is_super_over: false,
      overs_summary: [],
      phase_breakdown: [],
      wicket_timeline: [],
      partnerships: [],
      boundary_distribution: null,
    },
  ],
};

describe("Phase 10.8: Broadcast cricket analytics & public UI cleanup", () => {
  afterEach(() => {
    window.history.pushState({}, "", "/");
    vi.restoreAllMocks();
  });

  it("renders Worm, Manhattan (with innings switcher), Run Rate (CRR/RRR), Phase Breakdown, clickable Wicket Timeline, Partnerships & Boundary Distribution", () => {
    render(<CricketAnalytics analytics={FULL_ANALYTICS} />);

    expect(screen.getByText(/Worm Graph — Innings Run Progression/i)).toBeInTheDocument();
    expect(screen.getByText(/Manhattan Graph — Runs Per Over/i)).toBeInTheDocument();
    expect(screen.getByText(/Run Rate Progression — Neon Titans/i)).toBeInTheDocument();
    expect(screen.getByText("CRR 11.00")).toBeInTheDocument();
    expect(screen.getByText("RRR 0.84")).toBeInTheDocument();
    expect(screen.getByText(/Target 27 · Need 16/i)).toBeInTheDocument();
    expect(screen.getByText(/Phase Breakdown/i)).toBeInTheDocument();
    expect(screen.getByText(/Partnership Progression/i)).toBeInTheDocument();
    expect(screen.getByText(/A\. Verma & S\. Gill/i)).toBeInTheDocument();
    expect(screen.getByText(/Shot-zone \/ wagon-wheel data is not available/i)).toBeInTheDocument();

    // Switch Manhattan innings
    fireEvent.click(screen.getByRole("button", { name: "Neon Titans" }));
    expect(screen.getByRole("img", { name: /Manhattan bar chart for Neon Titans/i })).toBeInTheDocument();

    // Click wicket milestone marker to reveal details
    fireEvent.click(screen.getByRole("button", { name: /W1 · 12\/1/i }));
    expect(screen.getByText(/Batter: A\. Verma/i)).toBeInTheDocument();
    expect(screen.getByText(/Bowler: R\. Khan/i)).toBeInTheDocument();
  });

  it("honestly shows unavailable state instead of fabricating over-by-over curves", () => {
    render(<CricketAnalytics analytics={SUMMARY_ONLY_ANALYTICS} />);

    expect(screen.getByText("Innings Comparison")).toBeInTheDocument();
    expect(screen.getByText("Over-by-over data is not available for this match.")).toBeInTheDocument();
    expect(screen.queryByText(/Worm Graph/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Manhattan Graph/i)).not.toBeInTheDocument();
  });

  it("hides provider quota / hit count badges from /explore and /results public views", async () => {
    window.history.pushState({}, "", "/explore");
    vi.spyOn(globalThis, "fetch").mockImplementation(() =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            provider_status: {
              provider: "cricketdata",
              is_configured: true,
              status: "healthy",
              attribution: "Data powered by CricketData.org",
              last_live_sync_at: null,
              last_fixture_sync_at: null,
              last_completed_sync_at: null,
              hits_today: 95,
              hits_limit: 100,
              error_category: null,
              cached_match_count: 0,
              retry_after_seconds: null,
              persistence_mode: "memory",
            },
            tournaments: [],
            total: 0,
            page: 1,
            page_size: 12,
            matches: [],
          }),
          { status: 200 },
        ),
      ),
    );

    render(<App />);
    await screen.findByRole("heading", { name: "Explore Cricket" });
    expect(screen.queryByText(/95\/100 hits/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Provider: healthy/i)).not.toBeInTheDocument();
  });
});
