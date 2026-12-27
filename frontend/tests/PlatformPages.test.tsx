import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";

const SAMPLE_MATCH = {
  id: "cricketdata:ind-sl-1",
  provider: "cricketdata",
  provider_match_id: "ind-sl-1",
  name: "India vs Sri Lanka, Sri Lanka tour of India, 2026",
  match_status: "completed",
  status_text: "India won by 5 wkts",
  match_format: "T20",
  category: "international",
  is_womens: false,
  tournament_name: "Sri Lanka tour of India, 2026",
  country: "India",
  venue: "Niranjan Shah Stadium, Rajkot",
  scheduled_at: "2026-12-22T13:30:00Z",
  home_team: { name: "India", short_name: "IND", logo_url: null, is_placeholder: false },
  away_team: { name: "Sri Lanka", short_name: "SL", logo_url: null, is_placeholder: false },
  scores: [
    { inning: "India Inning 1", runs: 169, wickets: 5, overs: "16.3" },
    { inning: "Sri Lanka Inning 1", runs: 168, wickets: 8, overs: "20" },
  ],
  target_runs: null,
  toss_info: "India elected to bowl",
  result_summary: "India won by 5 wkts",
  winner: "India",
  source_updated_at: "2026-12-23T03:00:00Z",
  last_provider_fetch_at: "2026-12-23T03:00:00Z",
  provider_updated_at: null,
  is_stale: false,
  status_confidence: "verified",
};

const SAMPLE_LIST = {
  provider_status: {
    provider: "cricketdata",
    is_configured: true,
    status: "healthy",
    attribution: "Data powered by CricketData.org",
    last_live_sync_at: "2026-12-23T03:00:00Z",
    last_fixture_sync_at: null,
    last_completed_sync_at: null,
    hits_today: 35,
    hits_limit: 100,
    error_category: null,
    cached_match_count: 1,
    unverified_count: 0,
    retry_after_seconds: null,
    persistence_mode: "memory",
  },
  tournaments: ["Sri Lanka tour of India, 2026"],
  total: 1,
  page: 1,
  page_size: 100,
  matches: [SAMPLE_MATCH],
};

describe("Phase 10 cricket platform routes and honest states", () => {
  afterEach(() => {
    window.history.pushState({}, "", "/");
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("shows only data-backed tabs on RealMatchCentrePage and hides unsupported tabs", async () => {
    window.history.pushState({}, "", "/cricket/cricketdata%3Aind-sl-1");
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches/cricketdata%3Aind-sl-1")) {
        return Promise.resolve(new Response(JSON.stringify(SAMPLE_MATCH), { status: 200 }));
      }
      if (url.includes("/api/matches/cricketdata%3Aind-sl-1/scorecard")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              source: "provider",
              match_id: "cricketdata:ind-sl-1",
              provider: "cricketdata",
              attribution: "Data powered by CricketData.org",
              is_demo: false,
              ball_by_ball_available: false,
              ball_by_ball: [],
              partnerships: [],
              toss_info: "India elected to bowl",
              result_summary: "India won by 5 wkts",
              winner: "India",
              fetched_at: "2026-12-23T03:00:00Z",
              innings: [],
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("tab", { name: "Info" })).toBeInTheDocument();
      expect(screen.getByRole("tab", { name: "Live Score" })).toBeInTheDocument();
      expect(screen.getByRole("tab", { name: "Graphs" })).toBeInTheDocument();
    });

    // Empty / unsupported tabs must stay hidden.
    for (const hiddenTab of ["Scorecard", "Commentary", "Squads", "Overs", "Match Statistics"]) {
      expect(screen.queryByRole("tab", { name: hiddenTab })).not.toBeInTheDocument();
    }

    fireEvent.click(screen.getByRole("tab", { name: "Graphs" }));
    expect(screen.getByText("Innings Comparison")).toBeInTheDocument();
    expect(screen.getByText("Over-by-over data is not available for this match.")).toBeInTheDocument();
  });

  it("shows only supported Series Centre tabs and redirects /rankings, /news, /videos to /", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches")) {
        return Promise.resolve(new Response(JSON.stringify(SAMPLE_LIST), { status: 200 }));
      }
      if (url.endsWith("/api/v1/health")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({ status: "ok", service: "Krikbuzz Live API", environment: "test", database: "connected", redis: "not_configured" }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith("/api/matches")) {
        return Promise.resolve(new Response(JSON.stringify([]), { status: 200 }));
      }
      if (url.endsWith("/api/platform/series/sri-lanka-tour-of-india-2026")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "sri-lanka-tour-of-india-2026",
              name: "Sri Lanka tour of India, 2026",
              provider: "cricketdata",
              attribution: "Data powered by CricketData.org",
              categories: ["international"],
              formats: ["T20"],
              is_womens: false,
              match_count: 1,
              live_count: 0,
              upcoming_count: 0,
              completed_count: 1,
              teams: ["India", "Sri Lanka"],
              venues: ["Niranjan Shah Stadium, Rajkot"],
              matches: [SAMPLE_MATCH],
              points_table_available: false,
              points_table_note: "",
              squads_available: false,
              squads_note: "",
              news_available: false,
              news_note: "",
              statistics: {
                cached_scorecards_count: 0,
                top_run_scorers: [],
                top_wicket_takers: [],
                highest_scores: [],
                best_bowling_figures: [],
                disclaimer: "Match-derived figures from loaded match scorecards only.",
              },
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    window.history.pushState({}, "", "/series/sri-lanka-tour-of-india-2026");
    const { unmount } = render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Sri Lanka tour of India, 2026" })).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: "Overview" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Matches" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Venues" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Points Table" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Squads" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "News" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Statistics" })).not.toBeInTheDocument();
    unmount();

    for (const removedRoute of ["/rankings", "/news", "/videos"]) {
      window.history.pushState({}, "", removedRoute);
      const view = render(<App />);
      await waitFor(() => {
        expect(window.location.pathname).toBe("/");
      });
      view.unmount();
    }
  });

  it("prompts sign-in on /ask-ai when unauthenticated and links safely back", () => {
    window.history.pushState({}, "", "/ask-ai");
    render(<App />);
    expect(screen.getByRole("heading", { name: "Ask Match AI" })).toBeInTheDocument();
    expect(within(screen.getByRole("main")).getByRole("link", { name: "Sign in" })).toHaveAttribute(
      "href",
      "/login?redirect=%2Fask-ai",
    );
  });
});
