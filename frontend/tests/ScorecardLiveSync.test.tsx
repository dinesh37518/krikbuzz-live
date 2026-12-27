import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { formatLocalTimestamp } from "../src/utils/dateTimeIst";
import { isScorecardAheadOfMatch, isScorecardRegression } from "../src/utils/scorecardSync";
import type { ExternalMatch, UnifiedScorecardResponse } from "../src/types/api";

function makeMatch(
  id: string,
  name: string,
  runs: number,
  wickets: number,
  overs: string,
  fetchedAt = "2026-12-27T14:48:00Z",
  status: ExternalMatch["match_status"] = "live",
): ExternalMatch {
  return {
    id,
    provider: "sportscore",
    provider_match_id: id.replace(/^sportscore:/, ""),
    name,
    match_status: status,
    status_text: status === "live" ? "1st innings (home)" : "Completed",
    match_format: "T20",
    category: "international",
    is_womens: false,
    tournament_name: "T20 Series",
    country: "India",
    venue: "Mumbai",
    scheduled_at: "2026-12-27T13:30:00Z",
    home_team: { name: "India", short_name: "IND", logo_url: null, is_placeholder: false },
    away_team: { name: "Sri Lanka", short_name: "SL", logo_url: null, is_placeholder: false },
    scores: [{ inning: "India Inning 1", runs, wickets, overs }],
    target_runs: null,
    toss_info: null,
    result_summary: null,
    winner: null,
    source_updated_at: null,
    last_provider_fetch_at: fetchedAt,
    is_stale: false,
    data_age_seconds: 10,
    freshness_status: "FRESH",
    status_confidence: "verified",
    raw_status: {},
  };
}

function makeSc(
  matchId: string,
  overs: string,
  runs: number,
  wickets: number,
  batterName: string,
  batterRuns: number,
  fetchedAt: string | null,
  overrides: Partial<UnifiedScorecardResponse> = {},
): UnifiedScorecardResponse {
  return {
    source: "provider",
    match_id: matchId,
    provider: "sportscore",
    attribution: "Powered by SportScore",
    is_demo: false,
    ball_by_ball_available: false,
    ball_by_ball: [],
    partnerships: [],
    toss_info: null,
    result_summary: null,
    winner: null,
    fetched_at: fetchedAt,
    global_score_fetched_at: fetchedAt,
    scorecard_behind_live: false,
    scorecard_ahead_of_live: false,
    refresh_scheduled: false,
    next_refresh_at: null,
    innings: [
      {
        inning: "India Inning 1",
        batting: [
          {
            player_name: batterName,
            dismissal: "not out",
            runs: batterRuns,
            balls: 25,
            fours: 4,
            sixes: 2,
            strike_rate: 160,
          },
        ],
        bowling: [
          {
            player_name: "Eshan Malinga",
            overs,
            maidens: 0,
            runs,
            wickets,
            economy: 12,
          },
        ],
        extras_total: 6,
        extras_detail: null,
        total_summary: `${runs} (${overs} ov)`,
        fall_of_wickets: [],
      },
    ],
    ...overrides,
  };
}

function mockJson(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("scorecardSync pure guards", () => {
  it("detects live score at 15.2 vs scorecard at 15.3 and handles innings transitions", () => {
    const live15_2 = makeMatch("sportscore:ind-sl", "India vs Sri Lanka", 200, 4, "15.2");
    const sc15_3 = makeSc("sportscore:ind-sl", "15.3", 200, 4, "Tilak Varma", 54, "2026-12-27T14:48:00Z");
    const sc15_2 = makeSc("sportscore:ind-sl", "15.2", 200, 4, "Tilak Varma", 54, "2026-12-27T14:48:00Z");

    expect(isScorecardAheadOfMatch(sc15_3, live15_2)).toBe(true);
    expect(isScorecardAheadOfMatch(sc15_2, live15_2)).toBe(false);

    // Completed matches are never blocked.
    const completed = makeMatch("sportscore:ind-sl", "India vs Sri Lanka", 200, 4, "15.2", "2026-12-27T14:48:00Z", "completed");
    expect(isScorecardAheadOfMatch(sc15_3, completed)).toBe(false);

    // Second innings appearing in scorecard before live summary lists 2 innings is detected ahead.
    const scTwoInns: UnifiedScorecardResponse = {
      ...sc15_2,
      innings: [
        ...sc15_2.innings,
        {
          ...sc15_2.innings[0]!,
          inning: "Sri Lanka Inning 1",
          total_summary: "10 (1.0 ov)",
          batting: [
            {
              player_name: "Pathum Nissanka",
              dismissal: "not out",
              runs: 10,
              balls: 6,
              fours: 1,
              sixes: 0,
              strike_rate: 166.7,
            },
          ],
          bowling: [
            {
              player_name: "Jasprit Bumrah",
              overs: "1.0",
              maidens: 0,
              runs: 10,
              wickets: 0,
              economy: 10,
            },
          ],
        },
      ],
    };
    expect(isScorecardAheadOfMatch(scTwoInns, live15_2)).toBe(true);

    // Once live summary also lists 2 innings, transition is accepted cleanly.
    const liveTwoInns: ExternalMatch = {
      ...live15_2,
      scores: [
        ...live15_2.scores,
        { inning: "Sri Lanka Inning 1", runs: 10, wickets: 0, overs: "1.0" },
      ],
    };
    expect(isScorecardAheadOfMatch(scTwoInns, liveTwoInns)).toBe(false);
  });

  it("rejects older, regressive, and incomplete scorecard responses", () => {
    const newer = makeSc("sportscore:ind-sl", "15.4", 204, 5, "Tilak Varma", 58, "2026-12-27T14:50:00Z");
    const olderTime = makeSc("sportscore:ind-sl", "15.2", 200, 4, "Tilak Varma", 54, "2026-12-27T14:48:00Z");
    const newerTimeFewerBalls = makeSc("sportscore:ind-sl", "15.2", 200, 4, "Tilak Varma", 54, "2026-12-27T14:51:00Z");
    const incomplete: UnifiedScorecardResponse = {
      ...newer,
      innings: [],
      fetched_at: "2026-12-27T14:52:00Z",
    };

    expect(isScorecardRegression(newer, olderTime)).toBe(true);
    expect(isScorecardRegression(newer, newerTimeFewerBalls)).toBe(true);
    expect(isScorecardRegression(newer, incomplete)).toBe(true);
    expect(isScorecardRegression(olderTime, newer)).toBe(false);
  });

  it("formats local timezone timestamps honestly and omits missing timestamps", () => {
    expect(formatLocalTimestamp(null)).toBeNull();
    expect(formatLocalTimestamp("not-a-date")).toBeNull();
    const formatted = formatLocalTimestamp("2026-12-27T14:48:00Z", new Date("2026-12-27T14:50:00Z"));
    expect(formatted).toBeTruthy();
    expect(formatted).toMatch(/Today\s*·/i);
  });
});

describe("RealMatchCentrePage live scorecard synchronization", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("re-syncs match header when scorecard is ahead (15.3 vs 15.2) and withholds mismatch until aligned", async () => {
    let matchCalls = 0;
    const match15_2 = makeMatch("sportscore:ind-sl", "India vs Sri Lanka", 200, 4, "15.2", "2026-12-27T14:48:00Z");
    const sc15_3 = makeSc("sportscore:ind-sl", "15.3", 201, 4, "Tilak Varma", 55, "2026-12-27T14:48:30Z", {
      scorecard_ahead_of_live: true,
    });

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/scorecard")) return mockJson(sc15_3);
      if (url.includes("/updates")) return mockJson({ match_id: match15_2.id, source: "current_snapshot", persistence_ready: true, is_ball_by_ball: false, updates: [] });
      if (url.includes("/analytics")) return mockJson({ innings: [], has_data: false });
      if (url.includes("/player-photos")) return mockJson({ photos: {} });
      if (url.includes("/chat")) return mockJson({ match_id: match15_2.id, messages: [] });
      if (url.includes("/api/global/matches/")) {
        matchCalls += 1;
        return mockJson(match15_2);
      }
      return mockJson({ provider_status: { provider: "sportscore", is_configured: true, status: "healthy", attribution: "Powered by SportScore", last_live_sync_at: null, last_fixture_sync_at: null, last_completed_sync_at: null, hits_today: null, hits_limit: null, error_category: null, cached_match_count: 0, retry_after_seconds: null, persistence_mode: "database" }, tournaments: [], total: 0, page: 1, page_size: 200, matches: [] });
    });

    window.history.pushState({}, "", "/cricket/sportscore%3Aind-sl");
    render(<App />);

    await waitFor(() => {
      expect(matchCalls).toBeGreaterThanOrEqual(2);
    });
    // Scorecard tab shows honest syncing message rather than displaying 15.3 ahead of 15.2 live header.
    fireEvent.click(screen.getByRole("tab", { name: "Full Scorecard" }));
    await waitFor(() => {
      expect(screen.getByText(/Syncing player scorecard with the latest live score/i)).toBeTruthy();
    });
    expect(screen.queryByText("Tilak Varma")).toBeNull();
  });

  it("polls live score and scorecard automatically every 15s, displays local timestamp, and recovers after transient 503", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let scCalls = 0;
    const match1 = makeMatch("sportscore:ind-sl", "India vs Sri Lanka", 200, 4, "15.2", "2026-12-27T14:48:00Z");
    const match2 = makeMatch("sportscore:ind-sl", "India vs Sri Lanka", 208, 4, "16.0", "2026-12-27T14:49:00Z");
    const sc1 = makeSc("sportscore:ind-sl", "15.2", 200, 4, "Tilak Varma", 54, "2026-12-27T14:48:00Z");
    const sc2 = makeSc("sportscore:ind-sl", "16.0", 208, 4, "Tilak Varma", 62, "2026-12-27T14:49:00Z");

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/scorecard")) {
        scCalls += 1;
        if (scCalls === 1) return mockJson(sc1);
        // Fail initial poll + api.ts's 2 automatic transient GET retries (503) so recovery poll engages.
        if (scCalls >= 2 && scCalls <= 4) return mockJson({ detail: "temporary outage" }, 503);
        return mockJson(sc2);
      }
      if (url.includes("/updates")) return mockJson({ match_id: match1.id, source: "current_snapshot", persistence_ready: true, is_ball_by_ball: false, updates: [] });
      if (url.includes("/analytics")) return mockJson({ innings: [], has_data: false });
      if (url.includes("/player-photos")) return mockJson({ photos: {} });
      if (url.includes("/chat")) return mockJson({ match_id: match1.id, messages: [] });
      if (url.includes("/api/global/matches/")) return mockJson(scCalls >= 2 ? match2 : match1);
      return mockJson({ provider_status: { provider: "sportscore", is_configured: true, status: "healthy", attribution: "Powered by SportScore", last_live_sync_at: null, last_fixture_sync_at: null, last_completed_sync_at: null, hits_today: null, hits_limit: null, error_category: null, cached_match_count: 0, retry_after_seconds: null, persistence_mode: "database" }, tournaments: [], total: 0, page: 1, page_size: 200, matches: [] });
    });

    window.history.pushState({}, "", "/cricket/sportscore%3Aind-sl");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Tilak Varma*")).toBeTruthy();
      expect(screen.getByText(/^Updated /i)).toBeTruthy();
    });

    // Next 15s auto-refresh hits transient 503 (including GET retries): valid scorecard remains visible and retry notice appears.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(17_000);
    });
    await waitFor(() => {
      expect(screen.getByText(/Unable to refresh scorecard right now/i)).toBeTruthy();
    });
    expect(screen.getByText("Tilak Varma*")).toBeTruthy();

    // Recovery poll automatically recovers without full-page reload and updates batter runs to 62.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000);
    });
    await waitFor(() => {
      expect(screen.getByText("62")).toBeTruthy();
    });
    expect(screen.queryByText(/Unable to refresh scorecard right now/i)).toBeNull();
  });

  it("clears previous match scorecard immediately when switching matches", async () => {
    const matchA = makeMatch("sportscore:ind-sl", "India vs Sri Lanka", 200, 4, "15.2");
    const matchB = makeMatch("sportscore:aus-nz", "Australia vs New Zealand", 150, 3, "40.0");
    const scA = makeSc("sportscore:ind-sl", "15.2", 200, 4, "Tilak Varma", 54, "2026-12-27T14:48:00Z");

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("ind-sl/scorecard")) return mockJson(scA);
      if (url.includes("aus-nz/scorecard")) return mockJson({ detail: "not cached" }, 404);
      if (url.includes("/updates")) return mockJson({ match_id: "sportscore:ind-sl", source: "current_snapshot", persistence_ready: true, is_ball_by_ball: false, updates: [] });
      if (url.includes("/analytics")) return mockJson({ innings: [], has_data: false });
      if (url.includes("/player-photos")) return mockJson({ photos: {} });
      if (url.includes("/chat")) return mockJson({ match_id: "sportscore:ind-sl", messages: [] });
      if (url.includes("/api/global/matches/sportscore%3Aind-sl")) return mockJson(matchA);
      if (url.includes("/api/global/matches/sportscore%3Aaus-nz")) return mockJson(matchB);
      return mockJson({ provider_status: { provider: "sportscore", is_configured: true, status: "healthy", attribution: "Powered by SportScore", last_live_sync_at: null, last_fixture_sync_at: null, last_completed_sync_at: null, hits_today: null, hits_limit: null, error_category: null, cached_match_count: 0, retry_after_seconds: null, persistence_mode: "database" }, tournaments: [], total: 0, page: 1, page_size: 200, matches: [] });
    });

    window.history.pushState({}, "", "/cricket/sportscore%3Aind-sl");
    const { rerender } = render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Tilak Varma*")).toBeTruthy();
    });

    // Simulate SPA route navigation to a second match without a cached scorecard.
    act(() => {
      window.history.pushState({}, "", "/cricket/sportscore%3Aaus-nz");
      window.dispatchEvent(new PopStateEvent("popstate"));
      rerender(<App />);
    });

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /Australia vs New Zealand/i })).toBeTruthy();
    });
    expect(screen.queryByText("Tilak Varma*")).toBeNull();
  });

  it("transitions persistent ahead mismatch to honest sync_stalled state after 60s without double-fetching identical match", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let matchCalls = 0;
    const match15_2 = makeMatch("sportscore:ind-sl", "India vs Sri Lanka", 200, 4, "15.2", "2026-12-27T14:48:00Z");
    const sc15_3 = makeSc("sportscore:ind-sl", "15.3", 201, 4, "Tilak Varma", 55, "2026-12-27T14:48:30Z", {
      global_score_fetched_at: "2026-12-27T14:48:00Z", // same timestamp as match15_2
      scorecard_ahead_of_live: true,
    });

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/scorecard")) return mockJson(sc15_3);
      if (url.includes("/updates")) return mockJson({ match_id: match15_2.id, source: "current_snapshot", persistence_ready: true, is_ball_by_ball: false, updates: [] });
      if (url.includes("/analytics")) return mockJson({ innings: [], has_data: false });
      if (url.includes("/player-photos")) return mockJson({ photos: {} });
      if (url.includes("/chat")) return mockJson({ match_id: match15_2.id, messages: [] });
      if (url.includes("/api/global/matches/")) {
        matchCalls += 1;
        return mockJson(match15_2);
      }
      return mockJson({ provider_status: { provider: "sportscore", is_configured: true, status: "healthy", attribution: "Powered by SportScore", last_live_sync_at: null, last_fixture_sync_at: null, last_completed_sync_at: null, hits_today: null, hits_limit: null, error_category: null, cached_match_count: 0, retry_after_seconds: null, persistence_mode: "database" }, tournaments: [], total: 0, page: 1, page_size: 200, matches: [] });
    });

    window.history.pushState({}, "", "/cricket/sportscore%3Aind-sl");
    render(<App />);

    await waitFor(() => {
      expect(matchCalls).toBe(1);
    });
    fireEvent.click(screen.getByRole("tab", { name: "Full Scorecard" }));
    await waitFor(() => {
      expect(screen.getByText(/Syncing player scorecard with the latest live score/i)).toBeTruthy();
    });
    // Because global_score_fetched_at matched local last_provider_fetch_at, no redundant second fetch happened.
    expect(matchCalls).toBe(1);

    // After 61s of persistent provider disagreement, UI stops spinning and shows honest sync_stalled message.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(61_000);
    });
    await waitFor(() => {
      expect(screen.getByText(/Player Scorecard Temporarily Out of Sync/i)).toBeTruthy();
    });
  });
});
