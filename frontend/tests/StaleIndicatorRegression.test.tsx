import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { GlobalMatchCard } from "../src/components/GlobalMatchCard";
import { HomePage } from "../src/pages/HomePage";
import { mergeMatchListPreservingNewer, mergeMatchSnapshot } from "../src/utils/liveMatchMerge";
import type { ExternalMatch, GlobalMatchListResponse } from "../src/types/api";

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

  it("unfreezes 0/0 (0) placeholders on fresh empty live payload while protecting real scores and rejecting older timestamps", () => {
    const oldTs = new Date(Date.now() - 3 * 3600_000).toISOString();
    const freshTs = new Date(Date.now() - 10_000).toISOString();
    const placeholder = makeCardMatch({
      id: "sportscore:knights-vs-titans",
      scores: [
        { inning: "Knights Inning 1", runs: 0, wickets: 0, overs: "0" },
        { inning: "Titans Inning 1", runs: 0, wickets: 0, overs: "0" },
      ],
      is_stale: true,
      freshness_status: "STALE",
      last_provider_fetch_at: oldTs,
    });
    const freshEmpty = makeCardMatch({
      id: "sportscore:knights-vs-titans",
      scores: [],
      is_stale: false,
      freshness_status: "FRESH",
      last_provider_fetch_at: freshTs,
    });
    const merged = mergeMatchSnapshot(placeholder, freshEmpty);
    expect(merged.freshness_status).toBe("FRESH");
    expect(merged.is_stale).toBe(false);
    expect(merged.last_provider_fetch_at).toBe(freshTs);

    // Real scored match must NOT be wiped by empty incoming scores.
    const scored = makeCardMatch({ last_provider_fetch_at: oldTs });
    const blocked = mergeMatchSnapshot(scored, { ...freshEmpty, id: scored.id });
    expect(blocked.scores).toHaveLength(1);
    expect(blocked.last_provider_fetch_at).toBe(oldTs);

    // Older out-of-order response must never overwrite a newer snapshot.
    const newer = makeCardMatch({
      last_provider_fetch_at: freshTs,
      scores: [{ inning: "Saurashtra Inning 1", runs: 295, wickets: 8, overs: "50" }],
    });
    const older = makeCardMatch({
      last_provider_fetch_at: oldTs,
      scores: [{ inning: "Saurashtra Inning 1", runs: 210, wickets: 5, overs: "40" }],
    });
    expect(mergeMatchListPreservingNewer([newer], [older])[0]?.scores[0]?.runs).toBe(295);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("excludes stale live matches from HomePage normal live section and never renders Unconfirmed Live wall", async () => {
    const freshMatch = makeCardMatch({
      id: "sportscore:aus-nz",
      name: "Australia vs New Zealand",
      home_team: { name: "Australia", short_name: "AUS", logo_url: null, is_placeholder: false },
      away_team: { name: "New Zealand", short_name: "NZ", logo_url: null, is_placeholder: false },
      freshness_status: "FRESH",
      is_stale: false,
    });
    const staleMatch = makeCardMatch({
      id: "sportscore:odisha-vs-kerala",
      name: "Kerala vs Odisha",
      home_team: { name: "Kerala", short_name: "KER", logo_url: null, is_placeholder: false },
      away_team: { name: "Odisha", short_name: "ODI", logo_url: null, is_placeholder: false },
      freshness_status: "STALE",
      is_stale: true,
    });
    const payload: GlobalMatchListResponse = {
      provider_status: {
        provider: "sportscore",
        is_configured: true,
        status: "healthy",
        attribution: "Powered by SportScore",
        last_live_sync_at: new Date().toISOString(),
        last_fixture_sync_at: null,
        last_completed_sync_at: null,
        hits_today: null,
        hits_limit: null,
        error_category: null,
        cached_match_count: 1,
        unverified_count: 0,
        retry_after_seconds: null,
        persistence_mode: "database",
        live_match_count: 1,
        stale_match_count: 1,
      },
      tournaments: [],
      total: 1,
      page: 1,
      page_size: 200,
      matches: [freshMatch, staleMatch],
    };
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText("Live Matches (1)")).toBeTruthy();
    });
    expect(screen.queryByText(/Unconfirmed Live/i)).toBeNull();
    expect(screen.queryByText("Kerala")).toBeNull();
  });
});
