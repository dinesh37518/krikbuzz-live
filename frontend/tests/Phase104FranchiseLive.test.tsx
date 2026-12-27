import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { PlayerAvatar } from "../src/components/CricketEntityMedia";
import {
  getKnownIplFranchises,
  lookupVerifiedPlayerPhoto,
  resolveTeamIdentity,
} from "../src/services/cricketIdentity";

describe("Phase 10.4 IPL franchises, authentic player photos, and live status UI", () => {
  afterEach(() => {
    window.history.pushState({}, "", "/");
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("canonicalizes all 10 IPL franchises (plus aliases), BBL, ILT20, without mislabeling domestic teams", () => {
    const ipl = getKnownIplFranchises();
    expect(ipl).toHaveLength(10);
    expect(ipl.map((f) => f.shortCode).sort()).toEqual(
      ["CSK", "DC", "GT", "KKR", "LSG", "MI", "PBKS", "RCB", "RR", "SRH"].sort(),
    );

    const rcbOld = resolveTeamIdentity({ name: "Royal Challengers Bangalore" });
    const rcbNew = resolveTeamIdentity({ name: "Royal Challengers Bengaluru" });
    expect(rcbOld.canonicalId).toBe(rcbNew.canonicalId);
    expect(rcbOld.entityType).toBe("franchise_team");
    expect(rcbOld.shortCode).toBe("RCB");

    const adkr = resolveTeamIdentity({ name: "Abu Dhabi Knight Riders" });
    expect(adkr.entityType).toBe("franchise_team");
    expect(adkr.competition).toBe("ILT20");

    const strikers = resolveTeamIdentity({ name: "Adelaide Strikers" });
    expect(strikers.entityType).toBe("franchise_team");
    expect(strikers.competition).toBe("BBL");

    // Domestic state teams must remain domestic_team
    for (const dom of ["Delhi", "Mumbai", "Gujarat", "Punjab", "Rajasthan"]) {
      expect(resolveTeamIdentity({ name: dom }).entityType).toBe("domestic_team");
    }
  });

  it("renders real mapped player photograph with lazy loading and falls back to initials on error or invalid URL", async () => {
    const validPhoto = {
      url: "https://upload.wikimedia.org/wikipedia/commons/thumb/a/b/Stokes.jpg/320px-Stokes.jpg",
      source_name: "Wikimedia Commons",
      source_page_url: "https://commons.wikimedia.org/wiki/File:Stokes.jpg",
      artist: "Example Photographer",
      license_name: "CC BY-SA 4.0",
      license_url: "https://creativecommons.org/licenses/by-sa/4.0/",
    };

    const { rerender } = render(<PlayerAvatar name="Ben Stokes" photo={validPhoto} size="lg" />);
    const img = screen.getByRole("img", { name: "Ben Stokes portrait" });
    expect(img).toHaveAttribute("loading", "lazy");
    expect(img).toHaveAttribute("src", validPhoto.url);

    // Broken image falls back gracefully to neutral initials
    fireEvent.error(img);
    await waitFor(() => {
      expect(screen.getByRole("img", { name: /Ben Stokes initials avatar/i })).toBeInTheDocument();
    });

    // Insecure http:// URL is rejected before rendering <img>
    rerender(
      <PlayerAvatar
        name="Trent Boult"
        photo={{ ...validPhoto, url: "http://upload.wikimedia.org/insecure.jpg" }}
      />,
    );
    expect(screen.getByRole("img", { name: /Trent Boult initials avatar/i })).toBeInTheDocument();
  });

  it("displays prominent LIVE status without generic Updated/Fetched timestamps on ongoing matches", async () => {
    const liveMatch = {
      id: "cricketdata:live-ui-1",
      provider: "cricketdata",
      provider_match_id: "live-ui-1",
      name: "Chennai Super Kings vs Mumbai Indians, IPL",
      match_status: "live",
      status_text: "Chennai Super Kings need 18 runs in 12 balls",
      match_format: "T20",
      category: "franchise",
      is_womens: false,
      tournament_name: "Indian Premier League 2026",
      country: "India",
      venue: "MA Chidambaram Stadium, Chennai",
      scheduled_at: "2026-04-05T14:00:00Z",
      home_team: { name: "Chennai Super Kings", short_name: "CSK", logo_url: null, is_placeholder: false },
      away_team: { name: "Mumbai Indians", short_name: "MI", logo_url: null, is_placeholder: false },
      scores: [
        { inning: "Mumbai Indians Inning 1", runs: 185, wickets: 6, overs: "20" },
        { inning: "Chennai Super Kings Inning 1", runs: 168, wickets: 3, overs: "18" },
      ],
      target_runs: 186,
      toss_info: null,
      result_summary: null,
      winner: null,
      source_updated_at: "2026-04-05T17:30:00Z",
      last_provider_fetch_at: "2026-04-05T17:30:00Z",
      provider_updated_at: null,
      data_age_seconds: 90,
      freshness_status: "FRESH",
      is_stale: false,
      status_confidence: "verified",
    };

    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches/cricketdata%3Alive-ui-1")) {
        return Promise.resolve(new Response(JSON.stringify(liveMatch), { status: 200 }));
      }
      if (url.includes("/api/global/matches")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              provider_status: {
                provider: "cricketdata",
                is_configured: true,
                status: "healthy",
                attribution: "Data powered by CricketData.org",
                last_live_sync_at: "2026-04-05T17:30:00Z",
                last_fixture_sync_at: null,
                last_completed_sync_at: null,
                hits_today: 50,
                hits_limit: 100,
                error_category: null,
                cached_match_count: 1,
                live_match_count: 1,
                stale_match_count: 0,
                retry_after_seconds: null,
                persistence_mode: "memory",
              },
              tournaments: ["Indian Premier League 2026"],
              total: 1,
              page: 1,
              page_size: 200,
              matches: [liveMatch],
            }),
            { status: 200 },
          ),
        );
      }
      if (url.includes("/api/matches/cricketdata%3Alive-ui-1/scorecard")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              source: "provider",
              match_id: liveMatch.id,
              provider: "cricketdata",
              attribution: "Data powered by CricketData.org",
              is_demo: false,
              ball_by_ball_available: false,
              ball_by_ball: [],
              partnerships: [],
              innings: [],
            }),
            { status: 200 },
          ),
        );
      }
      if (url.includes("/api/platform/player-photos")) {
        return Promise.resolve(new Response(JSON.stringify({ photos: {} }), { status: 200 }));
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    window.history.pushState({}, "", "/live");
    const { unmount } = render(<App />);
    await waitFor(() => {
      expect(screen.getByText("168/3")).toBeInTheDocument();
      expect(screen.getAllByText("LIVE").length).toBeGreaterThanOrEqual(2);
      expect(screen.getByText(/In progress/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/Fetched 1m ago/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/provider time N\/A/i)).not.toBeInTheDocument();
    unmount();

    const realBen = lookupVerifiedPlayerPhoto("Ben Stokes");
    expect(realBen).not.toBeNull();
    expect(realBen?.source_name).toBe("Wikimedia Commons");
    expect(realBen?.url).toMatch(/^https:\/\/(upload|thumb)\.wikimedia\.org\//);

    window.history.pushState({}, "", "/cricket/cricketdata%3Alive-ui-1");
    render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: liveMatch.name })).toBeInTheDocument();
      expect(screen.getAllByText("LIVE").length).toBeGreaterThanOrEqual(2);
    });
    expect(screen.queryByText(/Updated 1m ago/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Updated on/i)).not.toBeInTheDocument();
  });
});
