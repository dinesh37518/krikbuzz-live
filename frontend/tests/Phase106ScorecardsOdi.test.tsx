import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import type {
  ExternalMatch,
  GlobalMatchListResponse,
  UnifiedScorecardResponse,
} from "../src/types/api";

const ODI_MATCH: ExternalMatch = {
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

const WODI_MATCH: ExternalMatch = {
  ...ODI_MATCH,
  id: "cricketdata:5fc6291a-72fd-4022-84cc-7e2c9410cc34",
  provider_match_id: "5fc6291a-72fd-4022-84cc-7e2c9410cc34",
  name: "India Women vs South Africa Women, India Women tour of South Africa, 2026",
  tournament_name: "India Women tour of South Africa, 2026",
  is_womens: true,
  home_team: { name: "India Women", short_name: "INDW", logo_url: null },
  away_team: { name: "South Africa Women", short_name: "SAW", logo_url: null },
  result_summary: "India Women won by 154 runs",
  status_text: "India Women won by 154 runs",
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
      hits_today: 95,
      hits_limit: 100,
      error_category: null,
      cached_match_count: matches.length,
      retry_after_seconds: null,
      persistence_mode: "memory",
    },
    tournaments: ["Sri Lanka tour of India, 2026"],
    total: matches.length,
    page: 1,
    page_size: 200,
    matches,
  };
}

describe("Phase 10.6: Individual player scorecards & ODI discovery", () => {
  afterEach(() => {
    window.history.pushState({}, "", "/");
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("renders full batting & bowling tables with not-out marker, bowler links, WD/NB, extras, FOW, partnerships & POTM", async () => {
    const sc: UnifiedScorecardResponse = {
      source: "provider",
      match_id: ODI_MATCH.id,
      provider: "cricketdata",
      attribution: "Data powered by CricketData.org",
      is_demo: false,
      ball_by_ball_available: false,
      ball_by_ball: [],
      partnerships: ["Wkt 2: 112 (120) — Asalanka & Mendis"],
      toss_info: "Sri Lanka elected to bat",
      result_summary: "India won by 9 wkts",
      winner: "India",
      player_of_the_match: "Rohit Sharma",
      fetched_at: "2026-12-19T16:30:00Z",
      innings: [
        {
          inning: "Sri Lanka Inning 1",
          batting: [
            {
              player_name: "Pathum Nissanka",
              dismissal: "c Gill b Bumrah",
              runs: 54,
              balls: 61,
              fours: 6,
              sixes: 1,
              strike_rate: 88.5,
              provider_player_id: "p-1",
            },
            {
              player_name: "Charith Asalanka",
              dismissal: "not out",
              runs: 88,
              balls: 92,
              fours: 9,
              sixes: 2,
              strike_rate: 95.7,
              provider_player_id: "p-2",
            },
          ],
          bowling: [
            {
              player_name: "Jasprit Bumrah",
              overs: "10",
              maidens: 1,
              runs: 42,
              wickets: 3,
              economy: 4.2,
              wides: 2,
              no_balls: 1,
              provider_player_id: "p-3",
            },
          ],
          extras_total: 12,
          extras_detail: "wd 7, nb 1, lb 4",
          total_summary: "311/5 (50 ov)",
          fall_of_wickets: [{ label: "1-98 Pathum Nissanka 19.2 ov" }],
        },
        {
          // Empty second innings should NOT render an empty card
          inning: "Empty Inning 2",
          batting: [],
          bowling: [],
          extras_total: null,
          extras_detail: null,
          total_summary: null,
          fall_of_wickets: [],
        },
      ],
    };

    window.history.pushState({}, "", `/cricket/${encodeURIComponent(ODI_MATCH.id)}`);
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches/")) {
        return Promise.resolve(new Response(JSON.stringify(ODI_MATCH), { status: 200 }));
      }
      if (url.includes("/scorecard")) {
        return Promise.resolve(new Response(JSON.stringify(sc), { status: 200 }));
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
      expect(screen.getByText("Pathum Nissanka")).toBeInTheDocument();
      expect(screen.getByText("Charith Asalanka*")).toBeInTheDocument();
      expect(screen.getByRole("link", { name: /Jasprit Bumrah/i })).toHaveAttribute(
        "href",
        "/players/jasprit-bumrah",
      );
      expect(screen.getByText("WD")).toBeInTheDocument();
      expect(screen.getByText("NB")).toBeInTheDocument();
      expect(screen.getByText(/wd 7, nb 1, lb 4/i)).toBeInTheDocument();
      expect(screen.getByText(/1-98 Pathum Nissanka 19.2 ov/i)).toBeInTheDocument();
      expect(screen.getByText(/Wkt 2: 112 \(120\)/i)).toBeInTheDocument();
      expect(screen.getByText(/Rohit Sharma/i)).toBeInTheDocument();
    });
    expect(screen.queryByRole("heading", { name: "Empty Inning 2" })).not.toBeInTheDocument();
  });

  it("shows honest unavailable message with zero empty tables when scorecard is unavailable", async () => {
    window.history.pushState({}, "", `/cricket/${encodeURIComponent(ODI_MATCH.id)}`);
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches/")) {
        return Promise.resolve(new Response(JSON.stringify(ODI_MATCH), { status: 200 }));
      }
      if (url.includes("/scorecard")) {
        return Promise.resolve(
          new Response(JSON.stringify({ detail: "Unavailable" }), { status: 429 }),
        );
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
      expect(
        screen.getByText("Detailed player scorecard is not available for this match yet."),
      ).toBeInTheDocument();
    });
    expect(screen.queryByRole("tab", { name: "Scorecard" })).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByText(/quota|free[- ]tier|10-hit/i)).not.toBeInTheDocument();
  });

  it("supports combined ODI and Women's Cricket filters on /results", async () => {
    window.history.pushState({}, "", "/results");
    const calls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      calls.push(url);
      if (url.includes("/api/global/matches")) {
        if (url.includes("category=women") && url.includes("format=ODI")) {
          return Promise.resolve(new Response(JSON.stringify(makeList([WODI_MATCH])), { status: 200 }));
        }
        return Promise.resolve(
          new Response(JSON.stringify(makeList([ODI_MATCH, WODI_MATCH])), { status: 200 }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("India won by 9 wkts")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "Women's Cricket" }));
    fireEvent.click(screen.getByRole("button", { name: "ODI" }));

    await waitFor(() => {
      expect(calls.some((u) => u.includes("category=women") && u.includes("format=ODI"))).toBe(true);
      expect(screen.getByText("India Women won by 154 runs")).toBeInTheDocument();
      expect(screen.queryByText("India won by 9 wkts")).not.toBeInTheDocument();
    });
  });
});
