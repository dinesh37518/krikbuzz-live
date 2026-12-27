import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GlobalMatchCard } from "../src/components/GlobalMatchCard";
import { RealMatchCentrePage } from "../src/pages/RealMatchCentrePage";
import { AuthProvider } from "../src/context/AuthContext";
import { hasValidScoreData, mergeMatchSnapshot } from "../src/utils/liveMatchMerge";
import type { ExternalMatch } from "../src/types/api";

function makeMatch(overrides: Partial<ExternalMatch> = {}): ExternalMatch {
  return {
    id: "sportscore:dolphins-vs-north-west",
    provider: "sportscore",
    provider_match_id: "dolphins-vs-north-west",
    name: "North West vs Dolphins, CSA 4-Day Franchise Series",
    match_status: "live",
    status_text: "In progress",
    match_format: "OTHER",
    category: "domestic",
    is_womens: false,
    tournament_name: "CSA 4-Day Franchise Series",
    country: "South Africa",
    venue: null,
    scheduled_at: "2026-12-27T08:00:00Z",
    home_team: { name: "North West", short_name: null, logo_url: null, is_placeholder: false },
    away_team: { name: "Dolphins", short_name: null, logo_url: null, is_placeholder: false },
    scores: [],
    target_runs: null,
    toss_info: null,
    result_summary: null,
    winner: null,
    source_updated_at: new Date().toISOString(),
    last_provider_fetch_at: new Date(Date.now() - 20_000).toISOString(),
    provider_updated_at: null,
    is_stale: false,
    data_age_seconds: 20,
    freshness_status: "FRESH",
    status_confidence: "verified",
    raw_status: { has_scores: false, coverage_mlive: false },
    ...overrides,
  };
}

describe("Score availability states and honest missing-score UI", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders State A (LIVE + valid score) with actual score, CRR, and no unavailable notice", () => {
    const m = makeMatch({
      scores: [{ inning: "North West Inning 1", runs: 112, wickets: 3, overs: "28" }],
      raw_status: { has_scores: true },
    });
    render(
      <MemoryRouter>
        <GlobalMatchCard match={m} />
      </MemoryRouter>,
    );
    expect(screen.getAllByText("LIVE").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/112\/3/)).toBeTruthy();
    expect(screen.getByText(/CRR 4\.00/)).toBeTruthy();
    expect(screen.queryByText(/SCORE NOT AVAILABLE/i)).toBeNull();
    expect(screen.queryByText(/Provider time n\/a/i)).toBeNull();
  });

  it("renders State B (LIVE + no score) clearly for both empty scores and legacy 0/0 placeholder rows", () => {
    const emptyLive = makeMatch({ scores: [], raw_status: { has_scores: false } });
    const { rerender } = render(
      <MemoryRouter>
        <GlobalMatchCard match={emptyLive} />
      </MemoryRouter>,
    );
    expect(screen.getByText("LIVE · NO SCORE")).toBeTruthy();
    expect(screen.getByText("LIVE · SCORE NOT AVAILABLE")).toBeTruthy();
    expect(screen.getByText(/Feed checked .* Score data pending/i)).toBeTruthy();
    expect(screen.queryByText(/0\/0/)).toBeNull();
    expect(screen.queryByText(/Provider time n\/a/i)).toBeNull();
    expect(screen.queryByText(/CRR/)).toBeNull();

    // Legacy PostgreSQL 0/0 (0) placeholders flagged has_scores: false must NOT render fake 0/0.
    const legacyZero = makeMatch({
      scores: [
        { inning: "North West Inning 1", runs: 0, wickets: 0, overs: "0" },
        { inning: "Dolphins Inning 1", runs: 0, wickets: 0, overs: "0" },
      ],
      raw_status: { has_scores: false },
    });
    expect(hasValidScoreData(legacyZero)).toBe(false);
    rerender(
      <MemoryRouter>
        <GlobalMatchCard match={legacyZero} />
      </MemoryRouter>,
    );
    expect(screen.getByText("LIVE · SCORE NOT AVAILABLE")).toBeTruthy();
    expect(screen.queryByText(/0\/0/)).toBeNull();

    // Genuinely started zero-score innings (0.2 ov bowled) MUST display 0/0 (0.2) and CRR 0.00.
    const genuineZero = makeMatch({
      scores: [{ inning: "North West Inning 1", runs: 0, wickets: 0, overs: "0.2" }],
      raw_status: { has_scores: true },
    });
    expect(hasValidScoreData(genuineZero)).toBe(true);
    rerender(
      <MemoryRouter>
        <GlobalMatchCard match={genuineZero} />
      </MemoryRouter>,
    );
    expect(screen.getByText(/0\/0/)).toBeTruthy();
    expect(screen.queryByText("LIVE · SCORE NOT AVAILABLE")).toBeNull();
  });

  it("renders States C (UPCOMING), D (STALE w/o score), and E (COMPLETED) accurately", () => {
    const upcoming = makeMatch({ match_status: "upcoming", status_text: "Not started" });
    const { rerender } = render(
      <MemoryRouter>
        <GlobalMatchCard match={upcoming} />
      </MemoryRouter>,
    );
    expect(screen.getByText("UPCOMING")).toBeTruthy();
    expect(screen.queryByText(/SCORE NOT AVAILABLE/i)).toBeNull();

    const staleNoScore = makeMatch({
      is_stale: true,
      freshness_status: "STALE",
      data_age_seconds: 1200,
    });
    rerender(
      <MemoryRouter>
        <GlobalMatchCard match={staleNoScore} />
      </MemoryRouter>,
    );
    expect(screen.getByText("STALE")).toBeTruthy();
    expect(screen.getByText(/No score data received before updates stopped/i)).toBeTruthy();

    const completed = makeMatch({
      match_status: "completed",
      status_text: "Finished",
      result_summary: "Dolphins won by 5 wickets",
      scores: [{ inning: "North West Inning 1", runs: 210, wickets: 10, overs: "62" }],
      raw_status: { has_scores: true },
    });
    rerender(
      <MemoryRouter>
        <GlobalMatchCard match={completed} />
      </MemoryRouter>,
    );
    expect(screen.getByText("COMPLETED")).toBeTruthy();
    expect(screen.getByText("Dolphins won by 5 wickets")).toBeTruthy();
    expect(screen.getByText("View Scorecard")).toBeTruthy();
  });

  it("renders LIVE · SCORE NOT AVAILABLE on RealMatchCentrePage and preserves genuine scores on empty snapshot merge", async () => {
    const existing = makeMatch({
      scores: [{ inning: "North West Inning 1", runs: 95, wickets: 2, overs: "25" }],
      raw_status: { has_scores: true },
      last_provider_fetch_at: new Date(Date.now() - 60_000).toISOString(),
    });
    const incomplete = makeMatch({
      scores: [],
      raw_status: { has_scores: false },
      last_provider_fetch_at: new Date().toISOString(),
    });
    expect(mergeMatchSnapshot(existing, incomplete).scores[0]?.runs).toBe(95);

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/scorecard")) {
        return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
      }
      if (url.includes("/updates")) {
        return new Response(
          JSON.stringify({ match_id: incomplete.id, source: "persisted_snapshots", persistence_ready: true, is_ball_by_ball: false, updates: [] }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/analytics")) {
        return new Response(JSON.stringify({ innings: [], has_data: false }), { status: 200, headers: { "Content-Type": "application/json" } });
      }
      if (url.includes("/player-photos")) {
        return new Response(JSON.stringify({ photos: {} }), { status: 200, headers: { "Content-Type": "application/json" } });
      }
      if (url.includes("/chat")) {
        return new Response(JSON.stringify({ match_id: incomplete.id, messages: [] }), { status: 200, headers: { "Content-Type": "application/json" } });
      }
      return new Response(JSON.stringify(incomplete), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    render(
      <AuthProvider>
        <MemoryRouter initialEntries={[`/cricket/${encodeURIComponent(incomplete.id)}`]}>
          <Routes>
            <Route path="/cricket/:matchId" element={<RealMatchCentrePage />} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("LIVE · SCORE NOT AVAILABLE")).toBeTruthy();
    });
    expect(screen.getByText(/Feed checked .* Score data pending/i)).toBeTruthy();
    expect(screen.queryByText(/0\/0/)).toBeNull();
  });
});
