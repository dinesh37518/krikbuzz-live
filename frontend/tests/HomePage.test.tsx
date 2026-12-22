import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { isSafeMatchRedirect } from "../src/services/api";

const DEMO_MATCH = {
  id: "demo",
  competition_name: "Krikbuzz Demo Series",
  venue: "Krikbuzz Digital Arena",
  home_team: { id: "t1", name: "Krikbuzz Strikers", short_name: "KBS", logo_url: null },
  away_team: { id: "t2", name: "Neon Titans", short_name: "NTC", logo_url: null },
  batting_team: { id: "t1", name: "Krikbuzz Strikers", short_name: "KBS", logo_url: null },
  match_status: "live",
  current_innings: 1,
  score: 12,
  wickets: 1,
  legal_balls: 3,
  extras: 0,
  extras_breakdown: { wide: 0, no_ball: 0, bye: 0, leg_bye: 0, penalty: 0, other: 0, total: 0 },
  overs: "0.3",
  run_rate: 24.0,
  scheduled_at: "2026-12-22T12:00:00Z",
};

describe("Krikbuzz Live landing page and auth redirects", () => {
  afterEach(() => {
    window.history.pushState({}, "", "/");
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("renders brand identity, live match card, and backend status", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/health")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              status: "ok",
              service: "Krikbuzz Live API",
              environment: "development",
              database: "connected",
              redis: "not_configured",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/matches")) {
        return Promise.resolve(
          new Response(JSON.stringify([DEMO_MATCH]), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    expect(screen.getByRole("heading", { name: /krikbuzz live/i })).toBeInTheDocument();
    expect(screen.getAllByText("Feel the Cricket. Live the Moment.").length).toBeGreaterThan(0);

    await waitFor(() => {
      expect(screen.getByTestId("backend-status")).toHaveTextContent("Reachable (development)");
    });
    expect(screen.getByTestId("database-status")).toHaveTextContent("Connected");

    await waitFor(() => {
      expect(screen.getByText("Krikbuzz Strikers")).toBeInTheDocument();
      expect(screen.getByText("12/1")).toBeInTheDocument();
    });

    // Clicking match while unauthenticated redirects to login preserving match ID
    fireEvent.click(screen.getByRole("button", { name: /krikbuzz strikers/i }));
    await waitFor(() => {
      expect(window.location.pathname).toBe("/login");
      expect(window.location.search).toBe("?redirect=%2Fmatches%2Fdemo");
    });
  });

  it("reports offline status honestly when backend cannot be reached", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("Network error"));

    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("backend-status")).toHaveTextContent("Offline");
    });
    expect(screen.getByTestId("database-status")).toHaveTextContent("Unavailable");
    expect(screen.getByText("Unable to load live matches right now.")).toBeInTheDocument();
  });

  it("validates relative match redirect targets against open redirects", () => {
    expect(isSafeMatchRedirect("/matches/demo")).toBe("/matches/demo");
    expect(isSafeMatchRedirect("/admin")).toBe("/admin");
    expect(isSafeMatchRedirect("https://evil.example/matches/demo")).toBeNull();
    expect(isSafeMatchRedirect("//evil.example/matches/demo")).toBeNull();
    expect(isSafeMatchRedirect("/other")).toBeNull();
  });
});
