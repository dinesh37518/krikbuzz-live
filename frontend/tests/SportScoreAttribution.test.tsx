import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import type { ExternalMatch, GlobalMatchListResponse, UnifiedScorecardResponse } from "../src/types/api";

const ssMatch: ExternalMatch = {
  id: "sportscore:australia-vs-new-zealand",
  provider: "sportscore",
  provider_match_id: "australia-vs-new-zealand",
  name: "Australia vs New Zealand, Test Series Australia vs New Zealand",
  match_status: "live",
  status_text: "1st innings (away)",
  match_format: "TEST",
  category: "international",
  is_womens: false,
  tournament_name: "Test Series Australia vs New Zealand",
  country: null,
  venue: "Melbourne Cricket Ground (MCG), Melbourne",
  scheduled_at: "2026-12-25T23:30:00Z",
  home_team: { name: "Australia", short_name: null, logo_url: null, is_placeholder: false },
  away_team: { name: "New Zealand", short_name: null, logo_url: null, is_placeholder: false },
  scores: [
    { inning: "Australia Inning 1", runs: 228, wickets: 10, overs: "75.4" },
    { inning: "New Zealand Inning 1", runs: 98, wickets: 2, overs: "39.4" },
  ],
  target_runs: null,
  toss_info: null,
  result_summary: null,
  winner: null,
  source_updated_at: "2026-12-27T06:35:17Z",
  last_provider_fetch_at: new Date().toISOString(),
  provider_updated_at: "2026-12-27T06:35:17Z",
  is_stale: false,
  data_age_seconds: 15,
  freshness_status: "FRESH",
  status_confidence: "verified",
  raw_status: {},
};

const ssScorecard: UnifiedScorecardResponse = {
  source: "provider",
  match_id: ssMatch.id,
  provider: "sportscore",
  attribution: "Powered by SportScore",
  is_demo: false,
  ball_by_ball_available: false,
  ball_by_ball: [],
  partnerships: [],
  toss_info: null,
  result_summary: null,
  winner: null,
  fetched_at: new Date().toISOString(),
  scorecard_behind_live: false,
  refresh_scheduled: false,
  next_refresh_at: null,
  innings: [
    {
      inning: "New Zealand Inning 1",
      batting: [{ player_name: "Tom Latham", dismissal: "not out", runs: 29, balls: 77, fours: 3, sixes: 0, strike_rate: 37.66 }],
      bowling: [{ player_name: "Josh Hazlewood", overs: "9", maidens: 1, runs: 29, wickets: 1, economy: 3.22 }],
      extras_total: 0,
      extras_detail: null,
      total_summary: "98 (39.4 ov)",
      fall_of_wickets: [],
    },
  ],
};

function mockList(): GlobalMatchListResponse {
  return {
    provider_status: {
      provider: "sportscore",
      is_configured: true,
      status: "healthy",
      attribution: "Powered by SportScore",
      last_live_sync_at: new Date().toISOString(),
      last_fixture_sync_at: null,
      last_completed_sync_at: null,
      hits_today: null,
      hits_limit: null,
      error_category: null,
      cached_match_count: 1,
      unverified_count: 0,
      retry_after_seconds: null,
      persistence_mode: "database",
      live_match_count: 1,
      stale_match_count: 0,
    },
    tournaments: [],
    total: 1,
    page: 1,
    page_size: 200,
    matches: [ssMatch],
  };
}

function mockJson(payload: unknown): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

describe("SportScore attribution hyperlink compliance", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("renders a working 'Powered by SportScore' link to https://sportscore.com/ on Home, Live, and Match Centre", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/scorecard")) return mockJson(ssScorecard);
      if (url.includes("/updates")) return mockJson({ match_id: ssMatch.id, source: "current_snapshot", persistence_ready: true, is_ball_by_ball: false, updates: [] });
      if (url.includes("/analytics")) return mockJson({ innings: [], has_data: false });
      if (url.includes("/player-photos")) return mockJson({ photos: {} });
      if (url.includes("/chat")) return mockJson({ match_id: ssMatch.id, messages: [] });
      if (url.includes("/api/global/matches/")) return mockJson(ssMatch);
      return mockJson(mockList());
    });

    // Home
    const rHome = render(<App />);
    await waitFor(() => {
      const link = screen.getByRole("link", { name: "Powered by SportScore" });
      expect(link.getAttribute("href")).toBe("https://sportscore.com/");
    });
    rHome.unmount();

    // Live Scores
    window.history.pushState({}, "", "/live");
    const rLive = render(<App />);
    await waitFor(() => {
      const link = screen.getByRole("link", { name: "Powered by SportScore" });
      expect(link.getAttribute("href")).toBe("https://sportscore.com/");
    });
    rLive.unmount();

    // Match Centre
    window.history.pushState({}, "", `/cricket/${encodeURIComponent(ssMatch.id)}`);
    render(<App />);
    await waitFor(() => {
      const links = screen.getAllByRole("link", { name: "Powered by SportScore" });
      expect(links.length).toBeGreaterThanOrEqual(1);
      expect(links.every((l) => l.getAttribute("href") === "https://sportscore.com/")).toBe(true);
    });
  });
});
