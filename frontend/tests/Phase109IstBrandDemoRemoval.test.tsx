import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BrandLogo } from "../src/components/BrandLogo";
import { CricketAnalytics } from "../src/components/CricketAnalytics";
import { GlobalMatchCard } from "../src/components/GlobalMatchCard";
import { AuthProvider } from "../src/context/AuthContext";
import { AuthPage } from "../src/pages/AuthPage";
import {
  formatMatchDateIst,
  formatMatchTimeIst,
  formatTossText,
  getIstDateKey,
  isMatchTodayIst,
} from "../src/utils/dateTimeIst";
import type { ExternalMatch, MatchAnalyticsResponse } from "../src/types/api";

describe("Phase 10.9 — IST timezone, branding, auth eye toggle, and analytics refinements", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("converts UTC timestamps accurately to Asia/Kolkata including midnight boundaries", () => {
    expect(getIstDateKey("2026-12-23T18:29:59Z")).toBe("2026-12-23");
    expect(getIstDateKey("2026-12-23T18:30:00Z")).toBe("2026-12-24");

    // Reference time: 24 Dec 2026 09:00 IST (03:30 UTC)
    const now = new Date("2026-12-24T03:30:00Z");

    expect(isMatchTodayIst("2026-12-23T18:30:00Z", now)).toBe(true);
    expect(isMatchTodayIst("2026-12-23T18:29:59Z", now)).toBe(false);

    expect(formatMatchTimeIst("2026-12-24T13:30:00Z", now)).toMatch(/^Today · 7:00 PM IST$/i);
    expect(formatMatchTimeIst("2026-12-25T09:30:00Z", now)).toMatch(/^Tomorrow · 3:00 PM IST$/i);
    expect(formatMatchTimeIst("2026-12-26T09:00:00Z", now)).toMatch(/26 Dec · 2:30 PM IST/i);
    expect(formatMatchTimeIst(null, now)).toBeNull();
    expect(formatMatchDateIst("2026-12-19T08:00:00Z")).toMatch(/19 Dec 2026/);
  });

  it("capitalizes leading lowercase team names in upstream toss strings", () => {
    expect(formatTossText("india elected to bowl")).toBe("India elected to bowl");
    expect(formatTossText("sri lanka opted to bat first")).toBe("Sri Lanka opted to bat first");
    expect(formatTossText("Australia won the toss and elected to bat")).toBe(
      "Australia won the toss and elected to bat",
    );
    expect(formatTossText(null)).toBeNull();
  });

  it("shows TODAY badge and Time unavailable honestly on GlobalMatchCard", () => {
    const todayIso = new Date().toISOString();
    const todayMatch: ExternalMatch = {
      id: "cricketdata:today-1",
      provider: "cricketdata",
      provider_match_id: "today-1",
      name: "India vs Australia",
      match_status: "upcoming",
      status_text: "Match starts at Dec 24, 08:15 GMT",
      match_format: "T20",
      category: "international",
      is_womens: false,
      tournament_name: "Bilateral Series",
      country: "India",
      venue: "Bengaluru",
      scheduled_at: todayIso,
      home_team: { name: "India", short_name: "IND", logo_url: null },
      away_team: { name: "Australia", short_name: "AUS", logo_url: null },
      scores: [],
      target_runs: null,
      toss_info: null,
      result_summary: null,
      winner: null,
      source_updated_at: todayIso,
    };
    const missingTimeMatch: ExternalMatch = {
      ...todayMatch,
      id: "cricketdata:no-time",
      scheduled_at: null,
    };

    render(
      <MemoryRouter>
        <GlobalMatchCard match={todayMatch} />
        <GlobalMatchCard match={missingTimeMatch} />
      </MemoryRouter>,
    );

    expect(screen.getByText("TODAY")).toBeInTheDocument();
    expect(screen.getByText(/Today · .*IST/i)).toBeInTheDocument();
    expect(screen.getByText("Time unavailable")).toBeInTheDocument();
    expect(screen.queryByText(/GMT/i)).not.toBeInTheDocument();
  });

  it("keeps login inputs empty with no demo credentials and toggles password visibility", () => {
    render(
      <MemoryRouter>
        <AuthProvider>
          <AuthPage mode="login" />
        </AuthProvider>
      </MemoryRouter>,
    );

    const emailInput = screen.getByLabelText(/Email address/i) as HTMLInputElement;
    const passwordInput = screen.getByLabelText(/^Password$/i) as HTMLInputElement;
    expect(emailInput.value).toBe("");
    expect(passwordInput.value).toBe("");
    expect(passwordInput.type).toBe("password");
    expect(screen.queryByText(/demo@/i)).not.toBeInTheDocument();

    const toggle = screen.getByRole("button", { name: "Show password" });
    fireEvent.click(toggle);
    expect(passwordInput.type).toBe("text");
    expect(screen.getByRole("button", { name: "Hide password" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Hide password" }));
    expect(passwordInput.type).toBe("password");
  });

  it("renders centralized brand logo SVG assets", () => {
    render(<BrandLogo variant="full" size="lg" />);
    const img = screen.getByRole("img", { name: /Krikbuzz Live/i });
    expect(img).toHaveAttribute("src", "/krikbuzz-live-logo.svg");
  });

  it("shows interactive Run Rate tooltip on hover/tap and distinct honest unavailable notices", () => {
    const withOvers: MatchAnalyticsResponse = {
      match_id: "test-1",
      source: "provider",
      match_format: "T20",
      is_demo: false,
      has_over_by_over: true,
      has_wickets_timeline: false,
      has_partnerships: false,
      has_boundaries: false,
      shot_zone_available: false,
      unavailable_reason: null,
      attribution: "Data powered by CricketData.org",
      innings: [
        {
          innings_number: 1,
          label: "India 1st",
          batting_team: "India",
          total_runs: 18,
          wickets: 1,
          overs: "2",
          run_rate: 9.0,
          required_run_rate: 10.5,
          target_runs: 40,
          runs_remaining: 22,
          is_super_over: false,
          overs_summary: [
            { over: 1, runs: 8, cumulative_runs: 8, wickets: 0, cumulative_wickets: 0, boundaries_fours: 1, boundaries_sixes: 0, extras: 0, run_rate: 8.0, required_run_rate: 10.67 },
            { over: 2, runs: 10, cumulative_runs: 18, wickets: 1, cumulative_wickets: 1, boundaries_fours: 1, boundaries_sixes: 1, extras: 0, run_rate: 9.0, required_run_rate: 11.0 },
          ],
          phase_breakdown: [],
          wicket_timeline: [],
          partnerships: [],
          boundary_distribution: null,
        },
      ],
    };

    const { rerender } = render(<CricketAnalytics analytics={withOvers} />);
    const rrChart = screen.getByRole("img", { name: "Run rate progression chart" });
    const circles = rrChart.querySelectorAll("g.cursor-pointer");
    expect(circles.length).toBe(2);
    fireEvent.click(circles[1]!);
    const rrStatus = screen.getByRole("status");
    expect(rrStatus).toHaveTextContent(/Over 2/);
    expect(rrStatus).toHaveTextContent(/9\.00/);
    expect(rrStatus).toHaveTextContent(/11\.00/);

    rerender(
      <CricketAnalytics
        analytics={{
          ...withOvers,
          has_over_by_over: false,
          unavailable_reason: "Over-by-over data is not available for this match.",
        }}
      />,
    );
    expect(screen.getByText(/Worm · Manhattan · Run Rate · Phase Breakdown/)).toBeInTheDocument();
    expect(screen.getByText(/Shot-zone \/ wagon-wheel data is not available for this match\./)).toBeInTheDocument();
  });
});
