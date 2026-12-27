import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";

function buildMatch(idx: number, status: "live" | "upcoming" | "completed" = "completed") {
  return {
    id: `cricketdata:m-${idx}`,
    provider: "cricketdata",
    provider_match_id: `m-${idx}`,
    name: `Team ${idx} vs Rival ${idx}`,
    match_status: status,
    status_text: status === "completed" ? `Team ${idx} won by 5 runs` : status === "live" ? `Team ${idx} need 10 runs` : "Match starts soon",
    match_format: "T20",
    category: "international",
    is_womens: false,
    tournament_name: "Global Cup 2026",
    country: "India",
    venue: "Mumbai, India",
    scheduled_at: "2026-12-22T12:00:00Z",
    home_team: { name: `Team ${idx}`, short_name: `T${idx}`, logo_url: null, is_placeholder: false },
    away_team: { name: `Rival ${idx}`, short_name: `R${idx}`, logo_url: null, is_placeholder: false },
    scores: [{ inning: `Team ${idx} Inning 1`, runs: 150 + idx, wickets: 4, overs: "20" }],
    target_runs: null,
    toss_info: null,
    result_summary: status === "completed" ? `Team ${idx} won by 5 runs` : null,
    winner: status === "completed" ? `Team ${idx}` : null,
    source_updated_at: "2026-12-23T11:00:00Z",
    last_provider_fetch_at: "2026-12-23T11:00:00Z",
    last_successful_sync_at: "2026-12-23T11:00:00Z",
    provider_updated_at: null,
    data_age_seconds: 120,
    freshness_status: "FRESH",
    is_stale: false,
    status_confidence: "verified",
  };
}

function buildStatus() {
  return {
    provider: "cricketdata",
    is_configured: true,
    status: "healthy",
    attribution: "Data powered by CricketData.org",
    last_live_sync_at: "2026-12-23T11:00:00Z",
    last_fixture_sync_at: "2026-12-23T10:00:00Z",
    last_completed_sync_at: "2026-12-23T11:00:00Z",
    hits_today: 62,
    hits_limit: 100,
    error_category: null,
    cached_match_count: 205,
    unverified_count: 0,
    retry_after_seconds: null,
    persistence_mode: "memory",
    live_match_count: 1,
    stale_match_count: 0,
  };
}

describe("Phase 10.2 pagination, empty states, series grouping, nav & freshness", () => {
  afterEach(() => {
    window.history.pushState({}, "", "/");
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("paginates /results with page_size=200, preserves filters, and hides empty Abandoned/Postponed section", async () => {
    window.history.pushState({}, "", "/results");
    const calls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      calls.push(url);
      if (url.includes("/api/global/matches")) {
        const isPage2 = url.includes("page=2");
        return Promise.resolve(
          new Response(
            JSON.stringify({
              provider_status: buildStatus(),
              tournaments: ["Global Cup 2026"],
              total: 205,
              page: isPage2 ? 2 : 1,
              page_size: 200,
              matches: isPage2 ? [buildMatch(201, "completed")] : [buildMatch(1, "completed")],
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText(/Page 1 of 2/i)).toBeInTheDocument();
    });
    expect(calls.some((u) => u.includes("status=recent") && u.includes("page_size=200"))).toBe(true);
    expect(screen.queryByText(/Abandoned \/ Postponed/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "International" }));
    await waitFor(() => {
      expect(calls.some((u) => u.includes("category=international"))).toBe(true);
    });

    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => {
      expect(screen.getByText(/Page 2 of 2/i)).toBeInTheDocument();
      expect(calls.some((u) => u.includes("category=international") && u.includes("page=2"))).toBe(true);
    });
    expect(window.location.search).toContain("category=international");
    expect(window.location.search).toContain("page=2");
  });

  it("hides empty Abandoned/Postponed on /schedule and requests upcoming fixtures", async () => {
    window.history.pushState({}, "", "/schedule");
    const calls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      calls.push(url);
      if (url.includes("/api/global/matches")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              provider_status: buildStatus(),
              tournaments: ["Global Cup 2026"],
              total: 1,
              page: 1,
              page_size: 200,
              matches: [buildMatch(10, "upcoming")],
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText("Upcoming Fixtures (1)")).toBeInTheDocument();
    });
    expect(calls.some((u) => u.includes("status=upcoming") && u.includes("page_size=200"))).toBe(true);
    expect(screen.queryByText(/Abandoned \/ Postponed/i)).not.toBeInTheDocument();
  });

  it("displays unified series counts and opens mobile drawer without clipping", async () => {
    window.history.pushState({}, "", "/series");
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/platform/series")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              total: 2,
              series: [
                {
                  id: "vijay-hazare-trophy-elite-2026-27",
                  name: "Vijay Hazare Trophy Elite 2026-27",
                  provider: "cricketdata",
                  attribution: "Data powered by CricketData.org",
                  categories: ["domestic"],
                  formats: ["LIST_A"],
                  is_womens: false,
                  match_count: 87,
                  live_count: 0,
                  upcoming_count: 6,
                  completed_count: 81,
                  teams: ["Gujarat", "Hyderabad"],
                  venues: [],
                },
                {
                  id: "vijay-hazare-trophy-plate-2026",
                  name: "Vijay Hazare Trophy Plate 2026",
                  provider: "cricketdata",
                  attribution: "Data powered by CricketData.org",
                  categories: ["domestic"],
                  formats: ["LIST_A"],
                  is_womens: false,
                  match_count: 9,
                  live_count: 0,
                  upcoming_count: 0,
                  completed_count: 9,
                  teams: ["Goa"],
                  venues: [],
                },
              ],
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText("Vijay Hazare Trophy Elite 2026-27")).toBeInTheDocument();
      expect(screen.getByText("87 matches")).toBeInTheDocument();
      expect(screen.getByText("Vijay Hazare Trophy Plate 2026")).toBeInTheDocument();
      expect(screen.getByText("9 matches")).toBeInTheDocument();
    });

    // Mobile drawer toggle exposes all navigation links without duplicate desktop utility links
    const menuBtn = screen.getByRole("button", { name: "Open menu" });
    fireEvent.click(menuBtn);
    expect(screen.getByRole("navigation", { name: "Mobile cricket navigation" })).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: "Explore" }).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByRole("link", { name: "Explore matches" })).not.toBeInTheDocument();
  });

  it("preserves live freshness badge and provider timestamp honesty on /live", async () => {
    window.history.pushState({}, "", "/live");
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              provider_status: buildStatus(),
              tournaments: ["Big Bash League 2026-27"],
              total: 1,
              page: 1,
              page_size: 200,
              matches: [
                {
                  ...buildMatch(99, "live"),
                  name: "Adelaide Strikers vs Sydney Thunder",
                  home_team: { name: "Adelaide Strikers", short_name: "ADS", logo_url: null, is_placeholder: false },
                  away_team: { name: "Sydney Thunder", short_name: "SYT", logo_url: null, is_placeholder: false },
                  status_text: "Adelaide Strikers need 44 runs in 47 balls",
                  scores: [
                    { inning: "Adelaide Strikers Inning 1", runs: 90, wickets: 3, overs: "12.1" },
                    { inning: "Sydney Thunder Inning 1", runs: 133, wickets: 9, overs: "20" },
                  ],
                  provider_updated_at: null,
                  data_age_seconds: 127,
                  freshness_status: "FRESH",
                  is_stale: false,
                },
              ],
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText("Live Matches (1)")).toBeInTheDocument();
      expect(screen.getAllByText("LIVE").length).toBeGreaterThanOrEqual(1);
      expect(screen.getByText("90/3")).toBeInTheDocument();
      expect(screen.getByText("(12.1)")).toBeInTheDocument();
      expect(screen.getByText(/In progress/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/Fetched 2m ago · provider time N\/A/i)).not.toBeInTheDocument();
  });
});
