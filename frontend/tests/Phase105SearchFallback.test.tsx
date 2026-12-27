import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import type {
  ExternalMatch,
  GlobalMatchListResponse,
  UnifiedScorecardResponse,
} from "../src/types/api";

const HEALTH_OK = {
  status: "ok",
  service: "Krikbuzz Live API",
  environment: "development",
  database: "connected",
  redis: "not_configured",
};

const COMPLETED_IND_SL_ODI: ExternalMatch = {
  id: "cricketdata:03a16c03-ea25-4b69-9a95-e99c91961310",
  provider: "cricketdata",
  provider_match_id: "03a16c03-ea25-4b69-9a95-e99c91961310",
  name: "India vs Sri Lanka, Sri Lanka tour of India, 2026",
  match_status: "completed",
  status_text: "India won by 9 wkts",
  match_format: "ODI",
  category: "international",
  is_womens: false,
  tournament_name: "Sri Lanka tour of India, 2026",
  country: "India",
  venue: "Dharamsala",
  scheduled_at: "2026-12-19T08:30:00Z",
  home_team: { name: "India", short_name: "IND", logo_url: null },
  away_team: { name: "Sri Lanka", short_name: "SL", logo_url: null },
  scores: [
    { inning: "Sri Lanka Inning 1", runs: 311, wickets: 5, overs: "50" },
    { inning: "India Inning 1", runs: 314, wickets: 1, overs: "47.2" },
  ],
  target_runs: null,
  toss_info: null,
  result_summary: "India won by 9 wkts",
  winner: "India",
  source_updated_at: "2026-12-19T16:30:00Z",
  status_confidence: "verified",
};

const UPCOMING_MATCH: ExternalMatch = {
  ...COMPLETED_IND_SL_ODI,
  id: "cricketdata:up-105",
  provider_match_id: "up-105",
  name: "India vs Sri Lanka, 2nd T20I",
  match_status: "upcoming",
  status_text: "Match scheduled",
  match_format: "T20",
  scheduled_at: "2026-12-24T13:30:00Z",
  scores: [],
  result_summary: null,
  winner: null,
};

function makeList(matches: ExternalMatch[]): GlobalMatchListResponse {
  return {
    provider_status: {
      provider: "cricketdata",
      is_configured: true,
      status: "healthy",
      attribution: "Data powered by CricketData.org",
      last_live_sync_at: "2026-12-23T15:00:00Z",
      last_fixture_sync_at: "2026-12-23T15:00:00Z",
      last_completed_sync_at: "2026-12-23T15:00:00Z",
      hits_today: 12,
      hits_limit: 100,
      error_category: null,
      cached_match_count: matches.length,
      retry_after_seconds: null,
      persistence_mode: "memory",
    },
    tournaments: ["Sri Lanka tour of India, 2026"],
    total: matches.length,
    page: 1,
    page_size: 20,
    matches,
  };
}

describe("Phase 10.5: CSK/IPL franchise search, completed fallback, date filters & scorecard metadata", () => {
  afterEach(() => {
    window.history.pushState({}, "", "/");
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("promotes Recent Completed Matches with View Scorecard on Home when 0 matches are live", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/health")) {
        return Promise.resolve(new Response(JSON.stringify(HEALTH_OK), { status: 200 }));
      }
      if (url.endsWith("/api/matches")) {
        return Promise.resolve(new Response(JSON.stringify([]), { status: 200 }));
      }
      if (url.includes("/api/global/matches")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeList([COMPLETED_IND_SL_ODI, UPCOMING_MATCH])), {
            status: 200,
          }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/Recent Completed Matches \(1\)/i)).toBeInTheDocument();
      expect(screen.getByText(/Upcoming Matches \(1\)/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/Live Matches \(0\)/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/No verified live matches/i)).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /View Scorecard/i })).toBeInTheDocument();
  });

  it("resolves Chennai Super Kings and CSK on /explore even with zero IPL matches in feed", async () => {
    window.history.pushState({}, "", "/explore");
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/platform/search")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              query: "CSK",
              matches_total: 0,
              matches: [],
              series: [],
              teams: [],
              players: [],
              cached_scorecards_count: 0,
              attribution: "Data powered by CricketData.org",
            }),
            { status: 200 },
          ),
        );
      }
      if (url.includes("/api/global/matches")) {
        return Promise.resolve(new Response(JSON.stringify(makeList([])), { status: 200 }));
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    const input = await screen.findByPlaceholderText(/Search team, tournament, or venue/i);
    fireEvent.change(input, { target: { value: "CSK" } });

    await waitFor(() => {
      expect(screen.getByRole("link", { name: /Chennai Super Kings/i })).toHaveAttribute(
        "href",
        "/teams/chennai-super-kings",
      );
      expect(
        screen.getByText(/No current matches found — browse matching teams, series, or players above/i),
      ).toBeInTheDocument();
    });
  });

  it("finds Chennai Super Kings and Mumbai Indians in /teams directory without fabricating matches", async () => {
    window.history.pushState({}, "", "/teams");
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/platform/teams")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              total: 0,
              teams: [],
              scope_note: "Derived from synced matches.",
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    const search = await screen.findByPlaceholderText(/Search team name or code/i);
    fireEvent.change(search, { target: { value: "Chennai Super Kings" } });

    await waitFor(() => {
      expect(screen.getByText("Chennai Super Kings")).toBeInTheDocument();
      expect(screen.getByText(/IPL Franchise · India · Franchise profile/i)).toBeInTheDocument();
    });

    fireEvent.change(search, { target: { value: "Mumbai Indians" } });
    await waitFor(() => {
      expect(screen.getByText("Mumbai Indians")).toBeInTheDocument();
      expect(screen.queryByText("Chennai Super Kings")).not.toBeInTheDocument();
    });
  });

  it("renders honest directory-only team profile for /teams/chennai-super-kings on backend 404", async () => {
    window.history.pushState({}, "", "/teams/chennai-super-kings");
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/platform/teams/chennai-super-kings")) {
        return Promise.resolve(new Response(JSON.stringify({ detail: "Not found" }), { status: 404 }));
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Chennai Super Kings" })).toBeInTheDocument();
      expect(screen.getByText(/IPL Franchise · India/i)).toBeInTheDocument();
      expect(
        screen.getByText(/No matches for this franchise are in the current synced feed\./i),
      ).toBeInTheDocument();
    });
    expect(screen.queryByText(/Upcoming Matches \(/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Recent \/ Live Matches \(/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Players Observed/i)).not.toBeInTheDocument();
  });

  it("passes date_from and date_to filters on /results", async () => {
    window.history.pushState({}, "", "/results");
    const calls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      calls.push(url);
      if (url.includes("/api/global/matches")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeList([COMPLETED_IND_SL_ODI])), { status: 200 }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    const fromInput = await screen.findByLabelText("Results from date");
    const toInput = screen.getByLabelText("Results to date");
    fireEvent.change(fromInput, { target: { value: "2026-12-15" } });
    fireEvent.change(toInput, { target: { value: "2026-12-20" } });

    await waitFor(() => {
      expect(
        calls.some((u) => u.includes("date_from=2026-12-15") && u.includes("date_to=2026-12-20")),
      ).toBe(true);
    });
  });

  it("renders Player of the Match and Partnerships when supplied in scorecard", async () => {
    const scorecardWithExtras: UnifiedScorecardResponse = {
      source: "provider",
      match_id: COMPLETED_IND_SL_ODI.id,
      provider: "cricketdata",
      attribution: "Data powered by CricketData.org",
      is_demo: false,
      ball_by_ball_available: false,
      ball_by_ball: [],
      partnerships: ["1st wkt: 112 (86) — V. Kohli & R. Sharma"],
      toss_info: "Sri Lanka won the toss",
      result_summary: "India won by 9 wkts",
      winner: "India",
      player_of_the_match: "V. Kohli",
      fetched_at: "2026-12-19T16:30:00Z",
      innings: [
        {
          inning: "India Inning 1",
          batting: [
            {
              player_name: "V. Kohli",
              dismissal: "not out",
              runs: 142,
              balls: 118,
              fours: 14,
              sixes: 3,
              strike_rate: 120.3,
            },
          ],
          bowling: [],
          extras_total: 8,
          extras_detail: "wd 8",
          total_summary: "314/1 (47.2 ov)",
          fall_of_wickets: [],
        },
      ],
    };

    window.history.pushState(
      {},
      "",
      `/cricket/${encodeURIComponent(COMPLETED_IND_SL_ODI.id)}`,
    );
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches/")) {
        return Promise.resolve(new Response(JSON.stringify(COMPLETED_IND_SL_ODI), { status: 200 }));
      }
      if (url.includes("/scorecard")) {
        return Promise.resolve(new Response(JSON.stringify(scorecardWithExtras), { status: 200 }));
      }
      if (url.includes("/api/platform/player-photos")) {
        return Promise.resolve(
          new Response(JSON.stringify({ source: "wikimedia_commons", count: 0, photos: {} }), {
            status: 200,
          }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/Player of the Match:/i)).toBeInTheDocument();
      expect(screen.getByRole("heading", { name: "Partnerships" })).toBeInTheDocument();
      expect(screen.getByText(/1st wkt: 112 \(86\)/i)).toBeInTheDocument();
    });
  });

  it("hides Scorecard tab cleanly when provider returns empty/no scorecard", async () => {
    window.history.pushState(
      {},
      "",
      `/cricket/${encodeURIComponent(COMPLETED_IND_SL_ODI.id)}`,
    );
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches/")) {
        return Promise.resolve(new Response(JSON.stringify(COMPLETED_IND_SL_ODI), { status: 200 }));
      }
      if (url.includes("/scorecard")) {
        return Promise.resolve(new Response(JSON.stringify({ detail: "Unavailable" }), { status: 429 }));
      }
      if (url.includes("/api/platform/player-photos")) {
        return Promise.resolve(
          new Response(JSON.stringify({ source: "wikimedia_commons", count: 0, photos: {} }), {
            status: 200,
          }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: COMPLETED_IND_SL_ODI.name })).toBeInTheDocument();
    });
    expect(screen.queryByRole("tab", { name: "Scorecard" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Player of the Match/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/quota|free[- ]tier|10-hit/i)).not.toBeInTheDocument();
  });
});
