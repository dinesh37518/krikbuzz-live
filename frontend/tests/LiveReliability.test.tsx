import "@testing-library/jest-dom/vitest";
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { formatAgeLabel, getTrustBadge, isVerifiedLive } from "../src/components/GlobalMatchCard";
import { useAutoRefresh } from "../src/hooks/useAutoRefresh";
import type { ExternalMatch } from "../src/types/api";

const BBL_BASE: ExternalMatch = {
  id: "cricketdata:bbl-1",
  provider: "cricketdata",
  provider_match_id: "bbl-1",
  name: "Adelaide Strikers vs Sydney Thunder, Big Bash League 2026-27",
  match_status: "live",
  status_text: "Adelaide Strikers need 79 runs in 70 balls",
  match_format: "T20",
  category: "franchise",
  is_womens: false,
  tournament_name: "Big Bash League 2026-27",
  country: "Australia",
  venue: "Adelaide Oval",
  scheduled_at: "2026-12-23T08:15:00Z",
  home_team: { name: "Adelaide Strikers", short_name: "ADS", logo_url: null, is_placeholder: false },
  away_team: { name: "Sydney Thunder", short_name: "SYT", logo_url: null, is_placeholder: false },
  scores: [
    { inning: "Adelaide Strikers Inning 1", runs: 55, wickets: 3, overs: "8.2" },
    { inning: "Sydney Thunder Inning 1", runs: 133, wickets: 9, overs: "20" },
  ],
  target_runs: null,
  toss_info: null,
  result_summary: null,
  winner: null,
  source_updated_at: "2026-12-23T10:54:00Z",
  last_provider_fetch_at: "2026-12-23T10:54:00Z",
  provider_updated_at: null,
  data_age_seconds: 120,
  freshness_status: "FRESH",
  is_stale: false,
  status_confidence: "verified",
};

describe("Phase 10.1 live-score freshness and auto-refresh", () => {
  afterEach(() => {
    window.history.pushState({}, "", "/");
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("renders accurate Fresh, Delayed, Stale, and age indicators", () => {
    expect(formatAgeLabel(45)).toBe("45s ago");
    expect(formatAgeLabel(600)).toBe("10m ago");
    expect(formatAgeLabel(3900)).toBe("1h 5m ago");

    expect(isVerifiedLive(BBL_BASE)).toBe(true);
    expect(getTrustBadge(BBL_BASE).label).toBe("LIVE");

    const delayed: ExternalMatch = { ...BBL_BASE, freshness_status: "DELAYED", data_age_seconds: 600 };
    expect(getTrustBadge(delayed).label).toBe("LIVE · DELAYED");
    expect(getTrustBadge(delayed).pulse).toBe(false);

    const stale: ExternalMatch = { ...BBL_BASE, freshness_status: "STALE", is_stale: true, data_age_seconds: 1200 };
    expect(isVerifiedLive(stale)).toBe(false);
    expect(getTrustBadge(stale).label).toBe("DATA STALE");
  });

  it("polls without overlapping requests, pauses when tab hidden, and cleans up", async () => {
    vi.useFakeTimers();
    let resolvePending!: () => void;
    const onRefresh = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolvePending = resolve;
        }),
    );

    const { unmount } = renderHook(() =>
      useAutoRefresh({ enabled: true, intervalMs: 1000, onRefresh }),
    );

    await act(async () => {
      vi.advanceTimersByTime(1000);
    });
    expect(onRefresh).toHaveBeenCalledTimes(1);

    // Next tick while first request is still pending must NOT overlap.
    await act(async () => {
      vi.advanceTimersByTime(2000);
    });
    expect(onRefresh).toHaveBeenCalledTimes(1);

    // Finish first request cleanly.
    await act(async () => {
      resolvePending();
    });

    // Hide tab -> polling pauses.
    Object.defineProperty(document, "hidden", { value: true, configurable: true });
    await act(async () => {
      vi.advanceTimersByTime(2000);
    });
    expect(onRefresh).toHaveBeenCalledTimes(1);

    // Unmount cleans up timer.
    Object.defineProperty(document, "hidden", { value: false, configurable: true });
    unmount();
    await act(async () => {
      vi.advanceTimersByTime(5000);
    });
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it("retains last valid cached score when silent refresh fails on /live", async () => {
    let fail = false;
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches")) {
        if (fail) return Promise.reject(new Error("Temporary network drop"));
        return Promise.resolve(
          new Response(
            JSON.stringify({
              provider_status: {
                provider: "cricketdata",
                is_configured: true,
                status: "healthy",
                attribution: "Data powered by CricketData.org",
                last_live_sync_at: "2026-12-23T10:54:00Z",
                last_fixture_sync_at: null,
                last_completed_sync_at: null,
                hits_today: 59,
                hits_limit: 100,
                error_category: null,
                cached_match_count: 1,
                unverified_count: 0,
                live_match_count: 1,
                stale_match_count: 0,
                retry_after_seconds: null,
                persistence_mode: "memory",
              },
              tournaments: ["Big Bash League 2026-27"],
              total: 1,
              page: 1,
              page_size: 100,
              matches: [BBL_BASE],
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    window.history.pushState({}, "", "/live");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Adelaide Strikers")).toBeInTheDocument();
      expect(screen.getByText("55/3")).toBeInTheDocument();
      expect(screen.getByText(/In progress/i)).toBeInTheDocument();
    });
    expect(screen.queryByText(/Fetched 2m ago · provider time N\/A/i)).not.toBeInTheDocument();

    // Trigger filter fetch failure -> score stays visible with non-destructive warning!
    fail = true;
    expect(screen.getByText("55/3")).toBeInTheDocument();
    expect(screen.getByText("(8.2)")).toBeInTheDocument();
  });
});
