import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import type { ExternalMatch, GlobalMatchListResponse, UnifiedScorecardResponse } from "../src/types/api";

function makeLiveMatch(id: string, name: string, runs: number, wickets: number, overs: string): ExternalMatch {
  return {
    id,
    provider: "cricketdata",
    provider_match_id: id.replace("cricketdata:", ""),
    name,
    match_status: "live",
    status_text: "In progress",
    match_format: "T20",
    category: "international",
    is_womens: false,
    tournament_name: name,
    country: null,
    venue: null,
    scheduled_at: "2026-12-27T04:00:00Z",
    home_team: { name: "Team A", short_name: "TA", logo_url: null, is_placeholder: false },
    away_team: { name: "Team B", short_name: "TB", logo_url: null, is_placeholder: false },
    scores: [{ inning: "Team A Inning 1", runs, wickets, overs }],
    target_runs: null,
    toss_info: null,
    result_summary: null,
    winner: null,
    source_updated_at: null,
    last_provider_fetch_at: new Date().toISOString(),
    provider_updated_at: null,
    is_stale: false,
    data_age_seconds: 15,
    freshness_status: "FRESH",
    status_confidence: "verified",
    raw_status: {},
  };
}

function listResponse(matches: ExternalMatch[]): GlobalMatchListResponse {
  return {
    provider_status: {
      provider: "cricketdata",
      is_configured: true,
      status: "healthy",
      attribution: "Data powered by CricketData.org",
      last_live_sync_at: new Date().toISOString(),
      last_fixture_sync_at: null,
      last_completed_sync_at: null,
      hits_today: 20,
      hits_limit: 100,
      error_category: null,
      cached_match_count: matches.length,
      unverified_count: 0,
      retry_after_seconds: null,
      persistence_mode: "database",
      live_match_count: matches.length,
      stale_match_count: 0,
    },
    tournaments: [],
    total: matches.length,
    page: 1,
    page_size: 200,
    matches,
  };
}

function mockJson(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Scenario P: Day 1 to Day 4 return and scorecard discrepancy notice", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("replaces Day 1 live matches with Day 4 live matches using cache: no-store", async () => {
    const day1 = makeLiveMatch("cricketdata:day1", "Day 1 Old Fixture", 80, 2, "10.1");
    const day4 = makeLiveMatch("cricketdata:day4", "Day 4 Active Fixture", 44, 1, "5.3");
    let callCount = 0;
    const seenCaches: Array<RequestCache | undefined> = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) => {
      seenCaches.push(init?.cache);
      callCount += 1;
      return mockJson(listResponse(callCount === 1 ? [day1] : [day4]));
    });

    window.history.pushState({}, "", "/live");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Day 1 Old Fixture")).toBeTruthy();
    });
    expect(seenCaches.every((c) => c === "no-store")).toBe(true);

    // Simulate returning later (tab becomes visible again): Day 1 disappears, Day 4 appears.
    Object.defineProperty(document, "hidden", { value: false, configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));

    await waitFor(() => {
      expect(screen.getByText("Day 4 Active Fixture")).toBeTruthy();
    });
    expect(screen.queryByText("Day 1 Old Fixture")).toBeNull();
  });

  it("shows honest player-behind-total notice with optional IST update time and updates cleanly on refresh", async () => {
    const match = makeLiveMatch("cricketdata:aus-nz", "Australia vs New Zealand", 61, 1, "28");
    const makeSc = (
      behind: boolean,
      fetchedAt: string | null = "2026-12-27T06:46:12Z",
      runs = 12,
    ): UnifiedScorecardResponse => ({
      source: "provider",
      match_id: match.id,
      provider: "cricketdata",
      attribution: "Data powered by CricketData.org",
      is_demo: false,
      ball_by_ball_available: false,
      ball_by_ball: [],
      partnerships: [],
      toss_info: null,
      result_summary: null,
      winner: null,
      fetched_at: fetchedAt,
      scorecard_behind_live: behind,
      refresh_scheduled: false,
      next_refresh_at: null,
      innings: [
        {
          inning: "New Zealand Inning 1",
          batting: [{ player_name: "Tom Latham", dismissal: "batting", runs, balls: 27, fours: 1, sixes: 0, strike_rate: 44.4 }],
          bowling: [{ player_name: "Pat Cummins", overs: "1.1", maidens: 0, runs: 2, wickets: 0, economy: 1.7 }],
          extras_total: null,
          extras_detail: null,
          total_summary: null,
          fall_of_wickets: [],
        },
      ],
    });

    let scCall = 0;
    const scSequence: UnifiedScorecardResponse[] = [
      makeSc(true, "2026-12-27T06:46:12Z", 12),
      makeSc(false, "2026-12-27T06:55:23Z", 29),
    ];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/scorecard")) {
        const res = scSequence[Math.min(scCall, scSequence.length - 1)]!;
        scCall += 1;
        return mockJson(res);
      }
      if (url.includes("/updates")) return mockJson({ match_id: match.id, source: "current_snapshot", persistence_ready: true, is_ball_by_ball: false, updates: [] });
      if (url.includes("/analytics")) return mockJson({ innings: [], has_data: false });
      if (url.includes("/player-photos")) return mockJson({ photos: {} });
      if (url.includes("/chat")) return mockJson({ match_id: match.id, messages: [] });
      if (url.includes("/api/global/matches/")) return mockJson(match);
      return mockJson(listResponse([]));
    });

    window.history.pushState({}, "", `/cricket/${encodeURIComponent(match.id)}`);
    const { unmount } = render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Tom Latham")).toBeTruthy();
    });
    expect(screen.getByText(/Player figures are currently behind the latest team total\./i)).toBeTruthy();
    expect(screen.getByText(/Scorecard updated .*IST/i)).toBeTruthy();

    fireEvent.click(screen.getByRole("tab", { name: "Bowling" }));
    expect(screen.getByText(/Scorecard updated .*IST/i)).toBeTruthy();

    // Refresh updates player figures and clears the lag notice once caught up.
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => {
      expect(screen.queryByText(/Player figures are currently behind the latest team total\./i)).toBeNull();
    });
    fireEvent.click(screen.getByRole("tab", { name: "Full Scorecard" }));
    expect(screen.getByText("29")).toBeTruthy();
    unmount();

    // Missing fetched_at omits timestamp honestly while preserving the lag notice.
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/scorecard")) return mockJson(makeSc(true, null, 12));
      if (url.includes("/updates")) return mockJson({ match_id: match.id, source: "current_snapshot", persistence_ready: true, is_ball_by_ball: false, updates: [] });
      if (url.includes("/analytics")) return mockJson({ innings: [], has_data: false });
      if (url.includes("/player-photos")) return mockJson({ photos: {} });
      if (url.includes("/chat")) return mockJson({ match_id: match.id, messages: [] });
      if (url.includes("/api/global/matches/")) return mockJson(match);
      return mockJson(listResponse([]));
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText("Tom Latham")).toBeTruthy();
    });
    expect(screen.getByText("Player figures are currently behind the latest team total.")).toBeTruthy();
    expect(screen.queryByText(/Scorecard updated/i)).toBeNull();
  });
});
