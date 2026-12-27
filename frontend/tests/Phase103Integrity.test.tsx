import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { TeamIdentityBadge } from "../src/components/CricketEntityMedia";
import {
  isSafeHttpsImageUrl,
  resolvePlayerIdentity,
  resolveTeamIdentity,
  resolveTournamentIdentity,
} from "../src/services/cricketIdentity";

describe("Phase 10.3 navigation cleanup, identity/media layer, and content integrity", () => {
  afterEach(() => {
    window.history.pushState({}, "", "/");
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("removes Rankings, News, and Videos from desktop and mobile navigation", () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify([]), { status: 200 }));
    render(<App />);

    const desktopNav = screen.getByRole("navigation", { name: "Primary cricket navigation" });
    for (const label of ["Home", "Live Scores", "Schedule", "Results", "Series", "Teams", "Players", "Statistics", "Ask Match AI", "Explore", "Leaderboard"]) {
      expect(within(desktopNav).getByRole("link", { name: label })).toBeInTheDocument();
    }
    for (const removed of ["Rankings", "News", "Videos"]) {
      expect(within(desktopNav).queryByRole("link", { name: removed })).not.toBeInTheDocument();
    }

    fireEvent.click(screen.getByRole("button", { name: "Open menu" }));
    const mobileNav = screen.getByRole("navigation", { name: "Mobile cricket navigation" });
    for (const removed of ["Rankings", "News", "Videos"]) {
      expect(within(mobileNav).queryByRole("link", { name: removed })).not.toBeInTheDocument();
    }
  });

  it("resolves national vs domestic vs franchise identities accurately without fake portraits or insecure images", () => {
    const indiaW = resolveTeamIdentity(
      { name: "India Women U19", short_name: "INDW-U19", logo_url: "https://cdn.example.com/ind.webp" },
      { category: "international", sourceAttribution: "CricketData.org" },
    );
    expect(indiaW.entityType).toBe("national_team");
    expect(indiaW.country).toBe("India");
    expect(indiaW.isoCode).toBe("IN");
    expect(indiaW.imageUrl).toBe("https://cdn.example.com/ind.webp");

    const canada = resolveTeamIdentity({ name: "Canada", short_name: "CAN" });
    const canterbury = resolveTeamIdentity({ name: "Canterbury", short_name: "CAN" }, { category: "domestic" });
    expect(canada.entityType).toBe("national_team");
    expect(canada.country).toBe("Canada");
    expect(canterbury.entityType).toBe("domestic_team");
    expect(canterbury.country).toBeNull();

    const thunder = resolveTeamIdentity(
      { name: "Sydney Thunder", short_name: "SYT", logo_url: "http://insecure.example.com/syt.png" },
      { category: "franchise" },
    );
    expect(thunder.entityType).toBe("franchise_team");
    expect(thunder.imageUrl).toBeNull();

    expect(isSafeHttpsImageUrl("https://cdn.example.com/a.png")).toBe(true);
    expect(isSafeHttpsImageUrl("http://cdn.example.com/a.png")).toBe(false);
    expect(isSafeHttpsImageUrl("javascript:alert(1)")).toBe(false);

    const player = resolvePlayerIdentity("Chris Lynn", "CricketData.org");
    expect(player.imageUrl).toBeNull();
    expect(player.shortCode).toBe("CL");

    const tour = resolveTournamentIdentity("Big Bash League 2026-27", "CricketData.org");
    expect(tour.imageUrl).toBeNull();
    expect(tour.entityType).toBe("tournament");
  });

  it("falls back cleanly to monogram badge when a team image fails to load", async () => {
    render(
      <TeamIdentityBadge
        team={{ name: "Australia Women", short_name: "AUSW", logo_url: "https://cdn.example.com/broken.webp" }}
        category="international"
      />,
    );
    const img = screen.getByRole("img", { name: "Australia Women emblem" });
    fireEvent.error(img);
    await waitFor(() => {
      expect(screen.getByRole("img", { name: "Australia Women monogram" })).toBeInTheDocument();
    });
  });

  it("hides Unverified tab on /explore and surfaces series/teams/players search results", async () => {
    window.history.pushState({}, "", "/explore?status=unverified");
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              provider_status: {
                provider: "cricketdata",
                is_configured: true,
                status: "healthy",
                attribution: "Data powered by CricketData.org",
                last_live_sync_at: "2026-12-23T11:00:00Z",
                last_fixture_sync_at: null,
                last_completed_sync_at: null,
                hits_today: 70,
                hits_limit: 100,
                error_category: null,
                cached_match_count: 0,
                retry_after_seconds: null,
                persistence_mode: "memory",
              },
              tournaments: [],
              total: 0,
              page: 1,
              page_size: 12,
              matches: [],
            }),
            { status: 200 },
          ),
        );
      }
      if (url.includes("/api/platform/search")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              query: "Canada",
              matches_total: 0,
              matches: [],
              series: [],
              teams: [
                {
                  id: "canada",
                  name: "Canada",
                  short_name: "CAN",
                  logo_url: null,
                  entity_type: "national_team",
                  country: "Canada",
                  is_womens: false,
                  categories: ["international"],
                  formats: ["ODI"],
                  series: [],
                  match_count: 2,
                  live_count: 0,
                  upcoming_count: 1,
                  completed_count: 1,
                  wins_in_synced: 1,
                  provider: "cricketdata",
                  attribution: "Data powered by CricketData.org",
                },
              ],
              players: [],
              cached_scorecards_count: 0,
              attribution: "Data powered by CricketData.org",
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Explore Cricket" })).toBeInTheDocument();
    });
    expect(screen.queryByRole("button", { name: "Unverified" })).not.toBeInTheDocument();
    expect(screen.queryByText(/free tier/i)).not.toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText(/Search team, tournament, or venue/i), {
      target: { value: "Canada" },
    });
    await waitFor(() => {
      expect(screen.getByText("Teams (1)")).toBeInTheDocument();
      expect(screen.getByText("Canada")).toBeInTheDocument();
    });
  });
});
