import "@testing-library/jest-dom/vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { isSafeMatchRedirect } from "../src/services/api";

describe("Krikbuzz Live landing page and auth redirects", () => {
  afterEach(() => {
    window.history.pushState({}, "", "/");
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("renders brand identity and hides public demo simulator and technical status indicators", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              provider_status: {
                provider: "cricketdata",
                is_configured: false,
                status: "not_configured",
                attribution: "Data powered by CricketData.org",
                last_live_sync_at: null,
                last_fixture_sync_at: null,
                last_completed_sync_at: null,
                hits_today: null,
                hits_limit: null,
                error_category: null,
                cached_match_count: 0,
                retry_after_seconds: null,
                persistence_mode: "memory",
              },
              tournaments: [],
              total: 0,
              page: 1,
              page_size: 24,
              matches: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    expect(screen.getByRole("heading", { name: /krikbuzz live/i })).toBeInTheDocument();
    expect(screen.getAllByText("Feel the Cricket. Live the Moment.").length).toBeGreaterThan(0);

    // Phase 10.8 & 10.9: No technical status cards, no public demo simulator, no backend env instructions.
    expect(screen.queryByTestId("backend-status")).not.toBeInTheDocument();
    expect(screen.queryByTestId("database-status")).not.toBeInTheDocument();
    expect(screen.queryByText(/Backend API/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Reachable \(/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/DEMO \/ SIMULATOR/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Interactive Demo Match Centre/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Jump to Demo Simulator/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Krikbuzz Strikers/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/CRICKET_DATA_API_KEY/i)).not.toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByText(/Live cricket matches are temporarily unavailable right now/i)).toBeInTheDocument();
    });
    expect(screen.getByText(/All times in IST \(Asia\/Kolkata\)/i)).toBeInTheDocument();
  });

  it("shows friendly error message when global feed cannot be reached without exposing DB diagnostics", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("Network error"));

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Unable to reach global cricket feed.")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("backend-status")).not.toBeInTheDocument();
    expect(screen.queryByTestId("database-status")).not.toBeInTheDocument();
  });

  it("validates relative match redirect targets against open redirects", () => {
    expect(isSafeMatchRedirect("/matches/demo")).toBe("/matches/demo");
    expect(isSafeMatchRedirect("/admin")).toBe("/admin");
    expect(isSafeMatchRedirect("https://evil.example/matches/demo")).toBeNull();
    expect(isSafeMatchRedirect("//evil.example/matches/demo")).toBeNull();
    expect(isSafeMatchRedirect("/other")).toBeNull();
  });

  it("keeps public Home free of Database disconnected diagnostics", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/api/global/matches")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              provider_status: {
                provider: "cricketdata",
                is_configured: false,
                status: "not_configured",
                attribution: "Data powered by CricketData.org",
                last_live_sync_at: null,
                last_fixture_sync_at: null,
                last_completed_sync_at: null,
                hits_today: null,
                hits_limit: null,
                error_category: null,
                cached_match_count: 0,
                retry_after_seconds: null,
                persistence_mode: "memory",
              },
              tournaments: [],
              total: 0,
              page: 1,
              page_size: 24,
              matches: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText(/Live cricket matches are temporarily unavailable right now/i)).toBeInTheDocument();
    });
    expect(screen.queryByTestId("database-status")).not.toBeInTheDocument();
    expect(screen.queryByText("Disconnected")).not.toBeInTheDocument();
    expect(screen.queryByText(/No demo matches/i)).not.toBeInTheDocument();
  });
});
