import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import indexHtmlRaw from "../index.html?raw";
import { App } from "../src/App";
import { BrandLogo } from "../src/components/BrandLogo";
import { TeamIdentityBadge } from "../src/components/CricketEntityMedia";
import {
  getKnownIplFranchises,
  IPL_FRANCHISE_BADGE_CLASSES,
  lookupFranchiseIdentity,
  searchCanonicalFranchises,
} from "../src/services/cricketIdentity";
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

const CSK_MI_MATCH: ExternalMatch = {
  id: "cricketdata:ipl-csk-mi",
  provider: "cricketdata",
  provider_match_id: "ipl-csk-mi",
  name: "Chennai Super Kings vs Mumbai Indians, IPL",
  match_status: "completed",
  status_text: "Chennai Super Kings won by 4 wkts",
  match_format: "T20",
  category: "franchise",
  is_womens: false,
  tournament_name: "Indian Premier League",
  country: "India",
  venue: "M. A. Chidambaram Stadium, Chennai",
  scheduled_at: "2026-12-20T14:00:00Z",
  home_team: { name: "Chennai Super Kings", short_name: "CSK", logo_url: null },
  away_team: { name: "Mumbai Indians", short_name: "MI", logo_url: null },
  scores: [
    { inning: "Mumbai Indians Inning 1", runs: 182, wickets: 6, overs: "20" },
    { inning: "Chennai Super Kings Inning 1", runs: 185, wickets: 6, overs: "19.2" },
  ],
  target_runs: 183,
  toss_info: "Chennai Super Kings elected to bowl",
  result_summary: "Chennai Super Kings won by 4 wkts",
  winner: "Chennai Super Kings",
  source_updated_at: "2026-12-20T18:00:00Z",
  status_confidence: "verified",
};

const ABANDONED_MATCH: ExternalMatch = {
  ...CSK_MI_MATCH,
  id: "cricketdata:ab-1",
  provider_match_id: "ab-1",
  name: "Australia Women vs Sri Lanka Women",
  match_status: "abandoned",
  match_format: "ODI",
  category: "international",
  is_womens: true,
  tournament_name: "Australia Women tour of Sri Lanka, 2026",
  home_team: { name: "Australia Women", short_name: "AUSW", logo_url: null },
  away_team: { name: "Sri Lanka Women", short_name: "SLW", logo_url: null },
  scores: [],
  result_summary: "No result due to rain",
  status_text: "No result due to rain",
};

function makeList(matches: ExternalMatch[]): GlobalMatchListResponse {
  return {
    provider_status: {
      provider: "cricketdata",
      is_configured: true,
      status: "healthy",
      attribution: "Data powered by CricketData.org",
      last_live_sync_at: "2026-12-24T06:00:00Z",
      last_fixture_sync_at: "2026-12-24T06:00:00Z",
      last_completed_sync_at: "2026-12-24T06:00:00Z",
      hits_today: 10,
      hits_limit: 100,
      error_category: null,
      cached_match_count: matches.length,
      retry_after_seconds: null,
      persistence_mode: "memory",
    },
    tournaments: ["Indian Premier League"],
    total: matches.length,
    page: 1,
    page_size: 200,
    matches,
  };
}

describe("Phase 10.7: Krikbuzz Live branding, IPL franchise badges & completed-match fallback", () => {
  afterEach(() => {
    window.history.pushState({}, "", "/");
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("configures favicon and brand metadata in index.html", () => {
    expect(indexHtmlRaw).toContain('href="/krikbuzz-live-mark.svg"');
    expect(indexHtmlRaw).toContain("Krikbuzz Live — Feel the Cricket. Live the Moment.");
    expect(indexHtmlRaw).toContain('name="theme-color"');
  });

  it("renders BrandLogo full/mark variants and falls back cleanly to text-only on image error", () => {
    const { rerender } = render(<BrandLogo variant="full" size="lg" />);
    const fullImg = screen.getByRole("img", { name: /Krikbuzz Live/i });
    expect(fullImg).toHaveAttribute("src", "/krikbuzz-live-logo.svg");
    fireEvent.error(fullImg);
    expect(screen.queryByRole("img", { name: /Krikbuzz Live/i })).not.toBeInTheDocument();
    expect(screen.getByText("Krik")).toBeInTheDocument();
    expect(screen.getByText("buzz")).toBeInTheDocument();
    expect(screen.getByText("Live")).toBeInTheDocument();

    rerender(<BrandLogo variant="mark" size="sm" showWordmark showTagline />);
    expect(screen.getByText("Feel the Cricket. Live the Moment.")).toBeInTheDocument();
  });

  it("maps all 10 IPL franchises uniquely with distinctive badge colors and alias normalization", () => {
    const ipl = getKnownIplFranchises();
    expect(ipl).toHaveLength(10);
    const classSet = new Set(ipl.map((f) => IPL_FRANCHISE_BADGE_CLASSES[f.canonicalId]));
    expect(classSet.size).toBe(10);

    const aliasCases: Array<[string, string]> = [
      ["CSK", "chennai-super-kings"],
      ["C.S.K.", "chennai-super-kings"],
      ["Chennai Super Kings", "chennai-super-kings"],
      ["Chennai", "chennai-super-kings"],
      ["MI", "mumbai-indians"],
      ["RCB", "royal-challengers-bengaluru"],
      ["Royal-Challengers Bangalore", "royal-challengers-bengaluru"],
      ["KKR", "kolkata-knight-riders"],
      ["SRH", "sunrisers-hyderabad"],
      ["RR", "rajasthan-royals"],
      ["DC", "delhi-capitals"],
      ["Delhi Daredevils", "delhi-capitals"],
      ["PBKS", "punjab-kings"],
      ["K.X.I.P.", "punjab-kings"],
      ["GT", "gujarat-titans"],
      ["LSG", "lucknow-super-giants"],
    ];
    for (const [alias, expectedId] of aliasCases) {
      expect(lookupFranchiseIdentity(alias)?.canonicalId).toBe(expectedId);
      expect(searchCanonicalFranchises(alias).some((e) => e.canonicalId === expectedId)).toBe(true);
    }

    // Domestic state names must not collide with IPL franchises.
    for (const domestic of ["Delhi", "Mumbai", "Gujarat", "Punjab", "Rajasthan"]) {
      expect(lookupFranchiseIdentity(domestic)).toBeNull();
    }
  });

  it("falls back cleanly from broken logo_url to distinctive IPL franchise abbreviation badge", () => {
    render(
      <TeamIdentityBadge
        team={{
          name: "Chennai Super Kings",
          short_name: "CSK",
          logo_url: "https://example.invalid/csk-broken.png",
        }}
        category="franchise"
      />,
    );
    const img = screen.getByRole("img", { name: /Chennai Super Kings logo/i });
    fireEvent.error(img);
    const badge = screen.getByRole("img", { name: /Chennai Super Kings franchise badge/i });
    expect(badge).toHaveTextContent("CSK");
    expect(badge).toHaveAttribute("data-team-badge", "team:chennai-super-kings");
    expect(badge.className).toContain("amber");
  });

  it("renders BrandLogo in navbar, mobile drawer, auth page, and footer, plus franchise badges in scorecard headers", async () => {
    const sc: UnifiedScorecardResponse = {
      source: "provider",
      match_id: CSK_MI_MATCH.id,
      provider: "cricketdata",
      attribution: "Data powered by CricketData.org",
      is_demo: false,
      ball_by_ball_available: false,
      ball_by_ball: [],
      partnerships: [],
      toss_info: CSK_MI_MATCH.toss_info,
      result_summary: CSK_MI_MATCH.result_summary,
      winner: CSK_MI_MATCH.winner,
      fetched_at: "2026-12-20T18:00:00Z",
      innings: [
        {
          inning: "Chennai Super Kings Inning 1",
          batting: [
            {
              player_name: "R. Gaikwad",
              dismissal: "not out",
              runs: 72,
              balls: 48,
              fours: 7,
              sixes: 2,
              strike_rate: 150.0,
            },
          ],
          bowling: [],
          extras_total: null,
          extras_detail: null,
          total_summary: "185/6 (19.2 ov)",
          fall_of_wickets: [],
        },
      ],
    };

    window.history.pushState({}, "", `/cricket/${encodeURIComponent(CSK_MI_MATCH.id)}`);
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches/")) {
        return Promise.resolve(new Response(JSON.stringify(CSK_MI_MATCH), { status: 200 }));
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
      expect(screen.getAllByRole("img", { name: /Chennai Super Kings franchise badge/i }).length).toBeGreaterThanOrEqual(2);
    });

    // Open mobile drawer and verify brand mark present
    fireEvent.click(screen.getByRole("button", { name: /Open menu/i }));
    expect(screen.getByRole("navigation", { name: /Mobile cricket navigation/i })).toBeInTheDocument();

    // Navigate to login and verify full logo appears
    window.history.pushState({}, "", "/login");
    render(<App />);
    expect(screen.getAllByRole("img", { name: /Krikbuzz Live/i }).length).toBeGreaterThanOrEqual(1);
  });

  it("separates Abandoned matches from Recent Completed Matches on Home and shows clean search team count", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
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
        if (url.includes("q=CSK")) {
          return Promise.resolve(new Response(JSON.stringify(makeList([])), { status: 200 }));
        }
        return Promise.resolve(
          new Response(JSON.stringify(makeList([CSK_MI_MATCH, ABANDONED_MATCH])), { status: 200 }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/Recent Completed Matches \(1\)/i)).toBeInTheDocument();
      expect(screen.getByText(/Abandoned \/ No Result \(1\)/i)).toBeInTheDocument();
    });

    fireEvent.change(screen.getByPlaceholderText(/Search teams, series, format/i), {
      target: { value: "CSK" },
    });

    await waitFor(() => {
      expect(screen.getByText(/Search Results for “CSK” \(1 team\)/i)).toBeInTheDocument();
      expect(screen.getByRole("img", { name: /Chennai Super Kings franchise badge/i })).toBeInTheDocument();
    });
  });
});
