import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { GlobalMatchCard } from "../src/components/GlobalMatchCard";
import type { ExternalMatch } from "../src/types/api";

function makeCardMatch(overrides: Partial<ExternalMatch>): ExternalMatch {
  return {
    id: "sportscore:haryana-vs-saurashtra",
    provider: "sportscore",
    provider_match_id: "haryana-vs-saurashtra",
    name: "Saurashtra vs Haryana, Vijay Hazare Trophy",
    match_status: "live",
    status_text: "Innings break",
    match_format: "OTHER",
    category: "domestic",
    is_womens: false,
    tournament_name: "Vijay Hazare Trophy",
    country: "India",
    venue: null,
    scheduled_at: "2026-12-27T03:30:00Z",
    home_team: { name: "Saurashtra", short_name: "SAU", logo_url: null, is_placeholder: false },
    away_team: { name: "Haryana", short_name: "HAR", logo_url: null, is_placeholder: false },
    scores: [{ inning: "Saurashtra Inning 1", runs: 289, wickets: 8, overs: "50" }],
    target_runs: null,
    toss_info: null,
    result_summary: null,
    winner: null,
    source_updated_at: null,
    last_provider_fetch_at: new Date(Date.now() - 30_000).toISOString(),
    provider_updated_at: null,
    is_stale: false,
    data_age_seconds: 30,
    freshness_status: "FRESH",
    status_confidence: "verified",
    raw_status: {},
    ...overrides,
  };
}

describe("GlobalMatchCard stale vs fresh indicator accuracy", () => {
  it("shows LIVE (not STALE) when fetch is fresh even with missing or old provider_updated_at", () => {
    const oldProviderIso = new Date(Date.now() - 2 * 3600_000).toISOString();
    const { rerender } = render(
      <MemoryRouter>
        <GlobalMatchCard match={makeCardMatch({ provider_updated_at: null })} />
      </MemoryRouter>,
    );
    expect(screen.getAllByText("LIVE").length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("STALE")).toBeNull();

    rerender(
      <MemoryRouter>
        <GlobalMatchCard match={makeCardMatch({ provider_updated_at: oldProviderIso })} />
      </MemoryRouter>,
    );
    expect(screen.getAllByText("LIVE").length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("STALE")).toBeNull();
  });

  it("shows STALE warning honestly when backend reports genuinely stale live data", () => {
    render(
      <MemoryRouter>
        <GlobalMatchCard
          match={makeCardMatch({
            is_stale: true,
            freshness_status: "STALE",
            data_age_seconds: 1050,
            last_provider_fetch_at: new Date(Date.now() - 1050_000).toISOString(),
          })}
        />
      </MemoryRouter>,
    );
    expect(screen.getByText("STALE")).toBeTruthy();
    expect(screen.getByText(/Data status: STALE/i)).toBeTruthy();
  });
});
