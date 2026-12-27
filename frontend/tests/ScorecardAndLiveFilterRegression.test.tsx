import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import type { ExternalMatch, GlobalMatchListResponse, UnifiedScorecardResponse } from "../src/types/api";

const staleLiveMatch: ExternalMatch = {
  id: "cricketdata:549686c8-e049-479d-8832-a253a3438830",
  provider: "cricketdata",
  provider_match_id: "549686c8-e049-479d-8832-a253a3438830",
  name: "England vs South Africa, England tour of South Africa, 2026-27",
  match_status: "live",
  status_text: "Day 1: Stumps - England trail by 239 runs",
  match_format: "TEST",
  category: "international",
  is_womens: false,
  tournament_name: "England tour of South Africa, 2026-27",
  country: "South Africa",
  venue: "Centurion",
  scheduled_at: "2026-12-26T08:00:00Z",
  home_team: { name: "England", short_name: "ENG", logo_url: null, is_placeholder: false },
  away_team: { name: "South Africa", short_name: "SA", logo_url: null, is_placeholder: false },
  scores: [
    { inning: "South Africa Inning 1", runs: 247, wickets: 10, overs: "75.4" },
    { inning: "England Inning 1", runs: 8, wickets: 0, overs: "4" },
  ],
  target_runs: null,
  toss_info: null,
  result_summary: null,
  winner: null,
  source_updated_at: null,
  last_provider_fetch_at: "2026-12-27T03:58:01Z",
  is_stale: true,
  data_age_seconds: 1200,
  freshness_status: "STALE",
  status_confidence: "verified",
  raw_status: {},
};

const upcomingMatch: ExternalMatch = {
  ...staleLiveMatch,
  id: "cricketdata:up-1",
  provider_match_id: "up-1",
  name: "India vs Australia, 1st ODI",
  tournament_name: "Australia tour of India, 2026-27",
  home_team: { name: "India", short_name: "IND", logo_url: null, is_placeholder: false },
  away_team: { name: "Australia", short_name: "AUS", logo_url: null, is_placeholder: false },
  match_status: "upcoming",
  status_text: "Match scheduled",
  match_format: "ODI",
  scores: [],
  is_stale: false,
  freshness_status: "FRESH",
  data_age_seconds: 30,
};

function makeScorecard(
  refreshScheduled: boolean | undefined,
  nextRefreshAt: string | null = null,
): UnifiedScorecardResponse {
  return {
    source: "provider",
    match_id: staleLiveMatch.id,
    provider: "cricketdata",
    attribution: "Data powered by CricketData.org",
    is_demo: false,
    ball_by_ball_available: false,
    ball_by_ball: [],
    partnerships: [],
    toss_info: null,
    result_summary: null,
    winner: null,
    fetched_at: "2026-12-26T11:59:29Z", // 26 Dec · 05:29 PM IST
    global_score_fetched_at: "2026-12-27T03:58:01Z",
    scorecard_behind_live: true,
    refresh_scheduled: refreshScheduled,
    next_refresh_at: nextRefreshAt,
    innings: [
      {
        inning: "South Africa Inning 1",
        batting: [
          {
            player_name: "Aiden Markram",
            dismissal: "c Root b Wood",
            runs: 42,
            balls: 58,
            fours: 6,
            sixes: 0,
            strike_rate: 72.4,
          },
        ],
        bowling: [
          {
            player_name: "Mark Wood",
            overs: "12",
            maidens: 2,
            runs: 38,
            wickets: 2,
            economy: 3.16,
          },
        ],
        extras_total: 4,
        extras_detail: "b 2, lb 2",
        total_summary: "117/3 (39.4)",
        fall_of_wickets: [],
      },
    ],
  };
}

function listResponse(matches: ExternalMatch[]): GlobalMatchListResponse {
  return {
    provider_status: {
      provider: "cricketdata",
      is_configured: true,
      status: "healthy",
      attribution: "Data powered by CricketData.org",
      last_live_sync_at: "2026-12-27T03:58:01Z",
      last_fixture_sync_at: null,
      last_completed_sync_at: null,
      hits_today: 100,
      hits_limit: 100,
      error_category: null,
      cached_match_count: matches.length,
      unverified_count: 0,
      retry_after_seconds: null,
      persistence_mode: "database",
      live_match_count: 0,
      stale_match_count: matches.filter((m) => m.is_stale).length,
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

describe("Bug 1 & Bug 2 regression: scorecard honesty and Live filter consistency", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("omits scorecard freshness banners across Full Scorecard, Batting, and Bowling tabs", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/scorecard")) return mockJson(makeScorecard(true, "2026-12-27T04:10:00Z"));
      if (url.includes("/updates")) {
        return mockJson({
          match_id: staleLiveMatch.id,
          source: "current_snapshot",
          persistence_ready: true,
          is_ball_by_ball: false,
          updates: [],
        });
      }
      if (url.includes("/analytics")) return mockJson({ innings: [], has_data: false });
      if (url.includes("/player-photos")) return mockJson({ photos: {} });
      if (url.includes("/chat")) return mockJson({ match_id: staleLiveMatch.id, messages: [] });
      if (url.includes("/api/global/matches/")) return mockJson(staleLiveMatch);
      return mockJson(listResponse([]));
    });

    window.history.pushState({}, "", `/cricket/${encodeURIComponent(staleLiveMatch.id)}`);
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Aiden Markram")).toBeTruthy();
    });
    expect(screen.queryByText(/Scorecard last updated/i)).toBeNull();
    expect(screen.queryByText(/Behind live score/i)).toBeNull();
    expect(screen.queryByText(/Next update:/i)).toBeNull();
    expect(screen.queryByText(/Detailed batting and bowling figures shown below/i)).toBeNull();

    fireEvent.click(screen.getByRole("tab", { name: "Batting" }));
    expect(screen.getByText("Aiden Markram")).toBeTruthy();
    expect(screen.queryByText(/Scorecard last updated/i)).toBeNull();
    expect(screen.queryByText(/Behind live score/i)).toBeNull();
    expect(screen.queryByText(/Next update:/i)).toBeNull();

    fireEvent.click(screen.getByRole("tab", { name: "Bowling" }));
    expect(screen.getByText("Mark Wood")).toBeTruthy();
    expect(screen.queryByText(/Scorecard last updated/i)).toBeNull();
    expect(screen.queryByText(/Behind live score/i)).toBeNull();
    expect(screen.queryByText(/Next update:/i)).toBeNull();
  });

  it("updates batting/bowling figures automatically without reload, rejects stale responses, and retains data on failure", async () => {
    const newerSc: UnifiedScorecardResponse = {
      ...makeScorecard(true, null),
      fetched_at: "2026-12-27T06:00:00Z",
      innings: [
        {
          ...makeScorecard(true, null).innings[0]!,
          batting: [
            {
              player_name: "Aiden Markram",
              dismissal: "batting",
              runs: 78,
              balls: 91,
              fours: 10,
              sixes: 0,
              strike_rate: 85.7,
            },
          ],
          bowling: [
            {
              player_name: "Mark Wood",
              overs: "15",
              maidens: 2,
              runs: 52,
              wickets: 3,
              economy: 3.46,
            },
          ],
        },
      ],
    };
    let scCalls = 0;
    const scSequence: Array<UnifiedScorecardResponse | "fail"> = [
      makeScorecard(true, null), // initial: 42 runs, 2 wkts
      newerSc, // refresh: 78 runs, 3 wkts
      makeScorecard(true, null), // stale regression response (older fetched_at): must be ignored
      "fail", // provider/network error: must keep 78 runs visible
    ];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/scorecard")) {
        const next = scSequence[Math.min(scCalls, scSequence.length - 1)]!;
        scCalls += 1;
        if (next === "fail") {
          return mockJson({ detail: "temporarily unavailable" }, 503);
        }
        return mockJson(next);
      }
      if (url.includes("/updates")) {
        return mockJson({
          match_id: staleLiveMatch.id,
          source: "current_snapshot",
          persistence_ready: true,
          is_ball_by_ball: false,
          updates: [],
        });
      }
      if (url.includes("/analytics")) return mockJson({ innings: [], has_data: false });
      if (url.includes("/player-photos")) return mockJson({ photos: {} });
      if (url.includes("/chat")) return mockJson({ match_id: staleLiveMatch.id, messages: [] });
      if (url.includes("/api/global/matches/")) return mockJson(staleLiveMatch);
      return mockJson(listResponse([]));
    });

    window.history.pushState({}, "", `/cricket/${encodeURIComponent(staleLiveMatch.id)}`);
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("42")).toBeTruthy();
    });

    // Trigger silent in-place refresh (no page reload).
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => {
      expect(screen.getByText("78")).toBeTruthy();
    });
    expect(screen.getByText("3")).toBeTruthy();

    // Next refresh returns an older scorecard — must keep 78 runs.
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => {
      expect(scCalls).toBeGreaterThanOrEqual(3);
    });
    expect(screen.getByText("78")).toBeTruthy();
    expect(screen.queryByText("42")).toBeNull();

    // Next refresh fails with 503 — must keep valid 78-run scorecard visible.
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => {
      expect(scCalls).toBeGreaterThanOrEqual(4);
    });
    expect(screen.getByText("78")).toBeTruthy();
  });

  it("omits 'Provider time unavailable' when provider_updated_at is missing and preserves valid provider times", async () => {
    const matchMissingProviderTime: ExternalMatch = {
      ...staleLiveMatch,
      provider_updated_at: null,
    };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/scorecard")) return mockJson(makeScorecard(false, null));
      if (url.includes("/updates")) {
        return mockJson({
          match_id: matchMissingProviderTime.id,
          source: "current_snapshot",
          persistence_ready: true,
          is_ball_by_ball: false,
          updates: [],
        });
      }
      if (url.includes("/analytics")) return mockJson({ innings: [], has_data: false });
      if (url.includes("/player-photos")) return mockJson({ photos: {} });
      if (url.includes("/chat")) return mockJson({ match_id: matchMissingProviderTime.id, messages: [] });
      if (url.includes("/api/global/matches/")) return mockJson(matchMissingProviderTime);
      return mockJson(listResponse([]));
    });

    window.history.pushState({}, "", `/cricket/${encodeURIComponent(matchMissingProviderTime.id)}`);
    const { unmount } = render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/Fetched/i)).toBeTruthy();
    });
    expect(screen.queryByText(/Provider time unavailable/i)).toBeNull();
    unmount();

    const validProviderIso = new Date(Date.now() - 120_000).toISOString();
    const matchWithProviderTime: ExternalMatch = {
      ...staleLiveMatch,
      provider_updated_at: validProviderIso,
    };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/scorecard")) return mockJson(makeScorecard(false, null));
      if (url.includes("/updates")) {
        return mockJson({
          match_id: matchWithProviderTime.id,
          source: "current_snapshot",
          persistence_ready: true,
          is_ball_by_ball: false,
          updates: [],
        });
      }
      if (url.includes("/analytics")) return mockJson({ innings: [], has_data: false });
      if (url.includes("/player-photos")) return mockJson({ photos: {} });
      if (url.includes("/chat")) return mockJson({ match_id: matchWithProviderTime.id, messages: [] });
      if (url.includes("/api/global/matches/")) return mockJson(matchWithProviderTime);
      return mockJson(listResponse([]));
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText(/Provider \d+[smh]/i)).toBeTruthy();
    });
  });

  it("omits stale live matches from normal Live filter on /explore and refreshes cleanly across filter switches", async () => {
    const freshLiveMatch: ExternalMatch = {
      ...staleLiveMatch,
      id: "sportscore:aus-nz",
      provider: "sportscore",
      provider_match_id: "aus-nz",
      name: "Australia vs New Zealand, Test Series",
      tournament_name: "Test Series Australia vs New Zealand",
      is_stale: false,
      freshness_status: "FRESH",
      data_age_seconds: 20,
      last_provider_fetch_at: new Date().toISOString(),
    };
    const requestedUrls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      requestedUrls.push(url);
      if (url.includes("status=live")) {
        expect(url).not.toContain("include_stale_live=true");
        return mockJson(listResponse([freshLiveMatch]));
      }
      if (url.includes("status=upcoming")) {
        return mockJson(listResponse([upcomingMatch]));
      }
      return mockJson(listResponse([freshLiveMatch, upcomingMatch]));
    });

    window.history.pushState({}, "", "/explore?status=live");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Live Matches (1)")).toBeTruthy();
    });
    expect(screen.queryByText(/Unconfirmed Live/i)).toBeNull();
    expect(screen.queryByText("STALE")).toBeNull();

    // Switch to Upcoming then back to Live — must restore the live match cleanly.
    fireEvent.click(screen.getByRole("button", { name: "Upcoming" }));
    await waitFor(() => {
      expect(screen.getByText("Australia tour of India, 2026-27")).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: "Live" }));
    await waitFor(() => {
      expect(screen.getByText("Live Matches (1)")).toBeTruthy();
    });
    expect(requestedUrls.filter((u) => u.includes("status=live")).length).toBeGreaterThanOrEqual(2);
  });

  it("shows empty live state on /live without displaying stale matches as live", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      mockJson(listResponse([staleLiveMatch])),
    );

    window.history.pushState({}, "", "/live");
    render(<App />);

    await waitFor(() => {
      expect(
        screen.getByText(/No fresh, verified live matches are currently active for this filter\./i),
      ).toBeTruthy();
    });
    expect(screen.queryByText(/Unconfirmed Live/i)).toBeNull();
    expect(screen.queryByText("STALE")).toBeNull();
  });
});
