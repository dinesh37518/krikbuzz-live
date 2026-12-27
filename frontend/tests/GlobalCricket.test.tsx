import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { getTrustBadge, isVerifiedLive, resolveTeamScores } from "../src/components/GlobalMatchCard";
import type { ExternalMatch, GlobalMatchListResponse, UnifiedScorecardResponse } from "../src/types/api";

const HEALTH_OK = {
  status: "ok",
  service: "Krikbuzz Live API",
  environment: "development",
  database: "connected",
  redis: "not_configured",
};

const REAL_MATCHES: ExternalMatch[] = [
  {
    id: "cricketdata:live-1",
    provider: "cricketdata",
    provider_match_id: "live-1",
    name: "India vs England, 1st T20I",
    match_status: "live",
    status_text: "India need 14 off 10",
    match_format: "T20",
    category: "international",
    is_womens: false,
    tournament_name: "England Tour of India",
    country: "India",
    venue: "Eden Gardens, Kolkata",
    scheduled_at: "2026-12-23T13:30:00Z",
    home_team: { name: "India", short_name: "IND", logo_url: null },
    away_team: { name: "England", short_name: "ENG", logo_url: null },
    scores: [
      { inning: "England 1st", runs: 175, wickets: 6, overs: "20" },
      { inning: "India 1st", runs: 162, wickets: 3, overs: "18.2" },
    ],
    target_runs: 176,
    toss_info: "India elected to bowl",
    result_summary: null,
    winner: null,
    source_updated_at: "2026-12-23T15:00:00Z",
  },
  {
    id: "cricketdata:up-1",
    provider: "cricketdata",
    provider_match_id: "up-1",
    name: "Mumbai Women vs Delhi Women, WPL",
    match_status: "upcoming",
    status_text: "Match scheduled",
    match_format: "T20",
    category: "franchise",
    is_womens: true,
    tournament_name: "WPL 2026",
    country: "India",
    venue: "Brabourne Stadium",
    scheduled_at: "2026-12-26T14:00:00Z",
    home_team: { name: "Mumbai Women", short_name: "MIW", logo_url: null },
    away_team: { name: "Delhi Women", short_name: "DCW", logo_url: null },
    scores: [],
    target_runs: null,
    toss_info: null,
    result_summary: null,
    winner: null,
    source_updated_at: "2026-12-23T15:00:00Z",
  },
  {
    id: "cricketdata:done-1",
    provider: "cricketdata",
    provider_match_id: "done-1",
    name: "Australia vs South Africa, 2nd Test",
    match_status: "completed",
    status_text: "Australia won by 4 wickets",
    match_format: "TEST",
    category: "international",
    is_womens: false,
    tournament_name: "Test Championship",
    country: "Australia",
    venue: "MCG, Melbourne",
    scheduled_at: "2026-12-18T00:00:00Z",
    home_team: { name: "Australia", short_name: "AUS", logo_url: null },
    away_team: { name: "South Africa", short_name: "SA", logo_url: null },
    scores: [{ inning: "Australia 1st", runs: 320, wickets: 10, overs: "98.4" }],
    target_runs: null,
    toss_info: "Australia elected to bat",
    result_summary: "Australia won by 4 wickets",
    winner: "Australia",
    source_updated_at: "2026-12-22T06:00:00Z",
  },
];

function makeGlobalList(
  matches: ExternalMatch[],
  status: GlobalMatchListResponse["provider_status"]["status"] = "healthy",
): GlobalMatchListResponse {
  return {
    provider_status: {
      provider: "cricketdata",
      is_configured: status !== "not_configured",
      status,
      attribution: "Data powered by CricketData.org",
      last_live_sync_at: status === "healthy" ? "2026-12-23T15:00:00Z" : null,
      last_fixture_sync_at: null,
      last_completed_sync_at: null,
      hits_today: status === "healthy" ? 4 : null,
      hits_limit: status === "healthy" ? 100 : null,
      error_category: null,
      cached_match_count: matches.length,
      retry_after_seconds: null,
      persistence_mode: "memory",
    },
    tournaments: matches.length > 0 ? ["England Tour of India", "WPL 2026", "Test Championship"] : [],
    total: matches.length,
    page: 1,
    page_size: 12,
    matches,
  };
}

const REAL_SCORECARD: UnifiedScorecardResponse = {
  source: "provider",
  match_id: "cricketdata:live-1",
  provider: "cricketdata",
  attribution: "Data powered by CricketData.org",
  is_demo: false,
  ball_by_ball_available: false,
  ball_by_ball: [],
  partnerships: [],
  toss_info: "India elected to bowl",
  result_summary: null,
  winner: null,
  fetched_at: "2026-12-23T15:00:00Z",
  innings: [
    {
      inning: "England 1st",
      batting: [
        {
          player_name: "J. Root",
          dismissal: "c Pant b Bumrah",
          runs: 64,
          balls: 42,
          fours: 7,
          sixes: 2,
          strike_rate: 152.38,
        },
      ],
      bowling: [
        {
          player_name: "J. Bumrah",
          overs: "4",
          maidens: 0,
          runs: 26,
          wickets: 3,
          economy: 6.5,
        },
      ],
      extras_total: 4,
      extras_detail: "wd 4",
      total_summary: "175/6 (20 ov)",
      fall_of_wickets: [{ label: "1-42 (Salt)" }],
    },
  ],
};

describe("Global real cricket views without public DEMO / SIMULATOR clutter", () => {
  afterEach(() => {
    window.history.pushState({}, "", "/");
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("renders live, upcoming, and completed real matches cleanly without demo simulator", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/health")) {
        return Promise.resolve(new Response(JSON.stringify(HEALTH_OK), { status: 200 }));
      }
      if (url.includes("/api/global/matches")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeGlobalList(REAL_MATCHES)), { status: 200 }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/Live Matches \(1\)/i)).toBeInTheDocument();
      expect(screen.getByText(/Upcoming Matches \(1\)/i)).toBeInTheDocument();
      expect(screen.getByText(/Recent Matches \(1\)/i)).toBeInTheDocument();
    });

    expect(screen.getByText("India")).toBeInTheDocument();
    expect(screen.getByText("Mumbai Women")).toBeInTheDocument();
    expect(screen.getByText("Australia won by 4 wickets")).toBeInTheDocument();
    expect(screen.queryByText("DEMO / SIMULATOR")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Interactive Demo Match Centre" })).not.toBeInTheDocument();
    expect(screen.getByText(/Data powered by CricketData\.org/i)).toBeInTheDocument();
  });

  it("supports debounced homepage search and hides unverified/stale records from Live", async () => {
    const staleMatch: ExternalMatch = {
      ...REAL_MATCHES[0],
      id: "cricketdata:stale-aus",
      name: "Sri Lanka Women vs Australia Women, 1st ODI",
      match_status: "unknown",
      is_stale: true,
      status_confidence: "unverified",
      status_reason: "contradictory_scores_with_not_started",
      home_team: { name: "Australia Women", short_name: "AUSW", logo_url: null },
      away_team: { name: "Sri Lanka Women", short_name: "SLW", logo_url: null },
    };
    expect(isVerifiedLive(staleMatch)).toBe(false);
    expect(getTrustBadge(staleMatch).label).toBe("DATA STALE");
    expect(getTrustBadge({ ...staleMatch, is_stale: false }).label).toBe("STATUS UNVERIFIED");

    const indSl: ExternalMatch = {
      ...REAL_MATCHES[2],
      id: "cricketdata:ind-sl-1",
      name: "India vs Sri Lanka, Sri Lanka tour of India, 2026",
      match_format: "T20",
      tournament_name: "Sri Lanka tour of India, 2026",
      home_team: { name: "India", short_name: "IND", logo_url: null },
      away_team: { name: "Sri Lanka", short_name: "SL", logo_url: null },
      scores: [
        { inning: "India Inning 1", runs: 169, wickets: 5, overs: "16.3" },
        { inning: "Sri Lanka Inning 1", runs: 168, wickets: 8, overs: "20" },
      ],
      scheduled_at: "2026-12-22T13:30:00Z",
      result_summary: "India won by 5 wkts",
      status_confidence: "verified",
    };

    const seenUrls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      seenUrls.push(url);
      if (url.endsWith("/api/v1/health")) {
        return Promise.resolve(new Response(JSON.stringify(HEALTH_OK), { status: 200 }));
      }
      if (url.endsWith("/api/matches")) {
        return Promise.resolve(new Response(JSON.stringify([]), { status: 200 }));
      }
      if (url.includes("/api/platform/search")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              query: "India vs Sri Lanka",
              matches_total: 1,
              matches: [indSl],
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
        if (url.includes("q=India+vs+Sri+Lanka") || url.includes("q=India%20vs%20Sri%20Lanka")) {
          return Promise.resolve(
            new Response(JSON.stringify(makeGlobalList([indSl])), { status: 200 }),
          );
        }
        return Promise.resolve(
          new Response(JSON.stringify(makeGlobalList([staleMatch, indSl])), { status: 200 }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/Recent Completed Matches \(1\)/i)).toBeInTheDocument();
      expect(screen.queryByText(/Live Matches \(0\)/i)).not.toBeInTheDocument();
      expect(screen.queryByText(/STATUS UNVERIFIED \/ DATA STALE/i)).not.toBeInTheDocument();
      expect(screen.getByRole("link", { name: /View Scorecard/i })).toBeInTheDocument();
    });

    // Search India vs Sri Lanka on homepage
    fireEvent.change(screen.getByPlaceholderText(/Search teams, series, format/i), {
      target: { value: "India vs Sri Lanka" },
    });

    await waitFor(() => {
      expect(screen.getByText(/Search Results for “India vs Sri Lanka” \(1\)/i)).toBeInTheDocument();
      expect(screen.getByText("India won by 5 wkts")).toBeInTheDocument();
      expect(screen.getByText("Sri Lanka tour of India, 2026")).toBeInTheDocument();
    });
    expect(seenUrls.some((u) => u.includes("q=India"))).toBe(true);
  });

  it("shows honest not_configured notice on /explore without fake matches", async () => {
    window.history.pushState({}, "", "/explore");
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeGlobalList([], "not_configured")), { status: 200 }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/Real cricket data feed is temporarily unavailable right now/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/CRICKET_DATA_API_KEY/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/DEMO \/ SIMULATOR/i)).not.toBeInTheDocument();
    expect(screen.getByText(/No real matches matched your current filters/i)).toBeInTheDocument();
  });

  it("handles explorer error state with working retry and filter queries", async () => {
    window.history.pushState({}, "", "/explore");
    const calls: string[] = [];
    let failOnce = true;

    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      calls.push(url);
      if (url.includes("/api/platform/search")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              query: "Mumbai",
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
        if (failOnce) {
          failOnce = false;
          return Promise.reject(new Error("Upstream failure"));
        }
        return Promise.resolve(
          new Response(JSON.stringify(makeGlobalList(REAL_MATCHES)), { status: 200 }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Unable to load global cricket matches right now.")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    await waitFor(() => {
      expect(screen.getByText("India")).toBeInTheDocument();
    });

    // Apply Women's category and search query
    fireEvent.change(screen.getByLabelText("Category filter"), { target: { value: "women" } });
    fireEvent.change(screen.getByPlaceholderText(/Search team, tournament, or venue/i), {
      target: { value: "Mumbai" },
    });

    await waitFor(() => {
      expect(calls.some((u) => u.includes("category=women") && u.includes("q=Mumbai"))).toBe(true);
    });
  });

  it("navigates to real match centre and shows scorecard plus BBB unavailable notice", async () => {
    window.history.pushState({}, "", "/cricket/cricketdata%3Alive-1");
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches/cricketdata%3Alive-1")) {
        return Promise.resolve(new Response(JSON.stringify(REAL_MATCHES[0]), { status: 200 }));
      }
      if (url.includes("/api/matches/cricketdata%3Alive-1/scorecard")) {
        return Promise.resolve(new Response(JSON.stringify(REAL_SCORECARD), { status: 200 }));
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "India vs England, 1st T20I" })).toBeInTheDocument();
      expect(screen.getByText("J. Root")).toBeInTheDocument();
      expect(screen.getByText("J. Bumrah")).toBeInTheDocument();
    });
    // Unsupported tabs (Commentary, Squads, Overs) are hidden rather than showing technical excuses.
    expect(screen.queryByRole("tab", { name: "Commentary" })).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "Squads" })).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "Overs" })).not.toBeInTheDocument();
    expect(screen.queryByText(/free provider tier/i)).not.toBeInTheDocument();
  });

  it("maps scores to teams by inning label instead of positional array index", () => {
    const ausSl = resolveTeamScores(
      { name: "Australia Women", short_name: "AUSW", logo_url: null },
      { name: "Sri Lanka Women", short_name: "SLW", logo_url: null },
      [{ inning: "Sri Lanka Women Inning 1", runs: 92, wickets: 5, overs: "21" }],
    );
    expect(ausSl.homeScores).toEqual([]);
    expect(ausSl.awayScores).toEqual([
      { inning: "Sri Lanka Women Inning 1", runs: 92, wickets: 5, overs: "21" },
    ]);

    const phSg = resolveTeamScores(
      { name: "Philippines", short_name: "PHL", logo_url: null },
      { name: "Singapore", short_name: "SIN", logo_url: null },
      [
        { inning: "singapore Inning 1", runs: 165, wickets: 5, overs: "20" },
        { inning: "Philippines,Singapore Inning 1", runs: 167, wickets: 4, overs: "19" },
      ],
    );
    expect(phSg.homeScores[0]?.runs).toBe(167);
    expect(phSg.awayScores[0]?.runs).toBe(165);

    // Flipped comma-joined 2nd-inning label: Gujarat already scored 289, so 265 belongs to Hyderabad.
    const gujHyd = resolveTeamScores(
      { name: "Gujarat", short_name: "GUJ", logo_url: null },
      { name: "Hyderabad", short_name: "HYD", logo_url: null },
      [
        { inning: "gujarat Inning 1", runs: 289, wickets: 10, overs: "49.5" },
        { inning: "Gujarat,Hyderabad Inning 1", runs: 265, wickets: 10, overs: "47.3" },
      ],
    );
    expect(gujHyd.homeScores).toHaveLength(1);
    expect(gujHyd.homeScores[0]?.runs).toBe(289);
    expect(gujHyd.awayScores).toHaveLength(1);
    expect(gujHyd.awayScores[0]?.runs).toBe(265);
  });
});
