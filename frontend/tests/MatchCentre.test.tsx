import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";

class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  url: string;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  close = vi.fn();

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }
}

const MATCH_DETAIL = (id: string) => ({
  id,
  competition_name: "Krikbuzz Demo Series",
  venue: "Krikbuzz Digital Arena",
  home_team: { id: "t1", name: "Krikbuzz Strikers", short_name: "KBS", logo_url: null },
  away_team: { id: "t2", name: "Neon Titans", short_name: "NTC", logo_url: null },
  batting_team: { id: "t1", name: "Krikbuzz Strikers", short_name: "KBS", logo_url: null },
  bowling_team: { id: "t2", name: "Neon Titans", short_name: "NTC", logo_url: null },
  match_status: "live",
  current_innings: 1,
  overs_limit: 20,
  score: 4,
  wickets: 0,
  legal_balls: 1,
  extras: 0,
  extras_breakdown: { wide: 0, no_ball: 0, bye: 0, leg_bye: 0, penalty: 0, other: 0, total: 0 },
  overs: "0.1",
  run_rate: 24.0,
  scheduled_at: "2026-12-22T12:00:00Z",
  created_at: "2026-12-22T12:00:00Z",
  updated_at: "2026-12-22T12:00:00Z",
  current_scorecard: null,
  innings: [],
});

describe("MatchCentre Phase 09.1 hardening", () => {
  beforeEach(() => {
    FakeWebSocket.instances = [];
    vi.stubGlobal("WebSocket", FakeWebSocket);
    Element.prototype.scrollIntoView = vi.fn();
    window.localStorage.setItem("krikbuzz_auth_token", "fake-jwt-token");
  });

  afterEach(() => {
    window.localStorage.clear();
    window.history.pushState({}, "", "/");
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("renders accessible tabs, pending/failed commentary, bucket predictions, chat auto-scroll, and refreshes predictions on new over", async () => {
    let predFetchCount = 0;
    let ticketCalls = 0;
    const submittedBodies: string[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/auth/me")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({ id: "u1", email: "fan@example.com", name: "Fan", role: "fan" }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith("/api/auth/ws-ticket")) {
        ticketCalls += 1;
        return Promise.resolve(
          new Response(JSON.stringify({ ticket: "tk1", expires_in: 30 }), { status: 200 }),
        );
      }
      if (url.endsWith("/api/matches/demo")) {
        return Promise.resolve(new Response(JSON.stringify(MATCH_DETAIL("demo")), { status: 200 }));
      }
      if (url.includes("/api/matches/demo/balls")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              balls: [
                {
                  id: "b1",
                  match_id: "demo",
                  innings_id: "i1",
                  innings_number: 1,
                  sequence_number: 1,
                  over_number: 0,
                  ball_in_over: 1,
                  striker: "Aarav Demo",
                  non_striker: "Vihaan Demo",
                  batter: "Aarav Demo",
                  bowler: "Varun Demo",
                  batsman_runs: 4,
                  extras: 0,
                  total_runs: 4,
                  extra_type: null,
                  is_wicket: false,
                  wicket_type: null,
                  is_legal_delivery: true,
                  is_simulated: true,
                  dismissal_details: null,
                  created_at: "2026-12-22T12:00:00Z",
                },
              ],
            }),
            { status: 200 },
          ),
        );
      }
      if (url.includes("/api/matches/demo/commentary")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              commentary: [
                {
                  id: "c1",
                  match_id: "demo",
                  ball_id: "b1",
                  sequence_number: 1,
                  status: "failed",
                  commentary: null,
                  model_name: null,
                  attempts: 0,
                  error_category: "unavailable",
                  created_at: "2026-12-22T12:00:00Z",
                  updated_at: "2026-12-22T12:00:00Z",
                },
              ],
            }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith("/api/matches/demo/predictions") && (!init?.method || init.method === "GET")) {
        predFetchCount += 1;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              match_id: "demo",
              current_innings: 1,
              open_over: predFetchCount === 1 ? 2 : 3,
              predictions: [],
            }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith("/api/matches/demo/predictions") && init?.method === "POST") {
        submittedBodies.push(String(init.body));
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "p1",
              match_id: "demo",
              innings_id: "i1",
              innings: 1,
              over: 2,
              user_id: "u1",
              bucket: "11+",
              actual_runs: null,
              actual_bucket: null,
              points_awarded: 0,
              status: "pending",
              scored_at: null,
              created_at: "2026-12-22T12:00:00Z",
              updated_at: "2026-12-22T12:00:00Z",
            }),
            { status: 201 },
          ),
        );
      }
      if (url.includes("/api/matches/demo/leaderboard")) {
        return Promise.resolve(new Response(JSON.stringify({ match_id: "demo", entries: [] }), { status: 200 }));
      }
      if (url.includes("/api/matches/demo/chat")) {
        return Promise.resolve(new Response(JSON.stringify({ match_id: "demo", messages: [] }), { status: 200 }));
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    window.history.pushState({}, "", "/matches/demo");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("AI commentary unavailable for this delivery.")).toBeInTheDocument();
    });

    // WS opens AFTER REST hydration with since=1 (no duplicate since=0 replay!)
    await waitFor(() => {
      expect(ticketCalls).toBe(1);
      expect(FakeWebSocket.instances[0]?.url).toContain("since=1");
    });

    // Accessible tabpanel and keyboard arrow navigation
    const feedTab = screen.getByRole("tab", { name: "Live Feed" });
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", "tab-feed");
    fireEvent.keyDown(feedTab, { key: "ArrowRight" });
    expect(screen.getByRole("tab", { name: "Scorecard" })).toHaveAttribute("aria-selected", "true");

    // Predictions tab uses exact bucket contract
    fireEvent.click(screen.getByRole("tab", { name: "Predictions" }));
    fireEvent.click(screen.getByRole("button", { name: "11+ runs" }));
    fireEvent.click(screen.getByRole("button", { name: /lock 11\+ prediction/i }));
    await waitFor(() => {
      expect(submittedBodies[0]).toBe(JSON.stringify({ innings: 1, over: 2, bucket: "11+" }));
    });

    // New-over ball triggers prediction availability refresh
    const countBefore = predFetchCount;
    FakeWebSocket.instances[0].onmessage?.({
      data: JSON.stringify({
        type: "ball",
        seq: 2,
        id: "b2",
        match_id: "demo",
        innings_id: "i1",
        innings_number: 1,
        sequence_number: 2,
        over_number: 1,
        ball_in_over: 1,
        striker: "Aarav Demo",
        non_striker: "Vihaan Demo",
        batter: "Aarav Demo",
        bowler: "Varun Demo",
        batsman_runs: 1,
        extras: 0,
        total_runs: 1,
        extra_type: null,
        is_wicket: false,
        wicket_type: null,
        is_legal_delivery: true,
        is_simulated: true,
        dismissal_details: null,
        created_at: "2026-12-22T12:00:05Z",
      }),
    });
    await waitFor(() => {
      expect(predFetchCount).toBeGreaterThan(countBefore);
    });

    // Chat auto-scroll called on incoming approved chat event
    FakeWebSocket.instances[0].onmessage?.({
      data: JSON.stringify({
        type: "chat",
        event_id: "chat:m1:approved",
        match_id: "demo",
        message: {
          id: "m1",
          match_id: "demo",
          user_id: "u2",
          user_name: "Bala",
          user_role: "fan",
          body: "Huge over!",
          moderation_status: "approved",
          moderation_reason: null,
          reviewed_by: null,
          reviewed_at: null,
          created_at: "2026-12-22T12:00:06Z",
        },
      }),
    });
    await waitFor(() => {
      expect(screen.getByText("Huge over!")).toBeInTheDocument();
      expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
    });
  });

  it("stops retrying and redirects to login when ws-ticket returns 401", async () => {
    let ticketCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith("/api/auth/me")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({ id: "u1", email: "fan@example.com", name: "Fan", role: "fan" }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith("/api/auth/ws-ticket")) {
        ticketCalls += 1;
        return Promise.resolve(new Response(JSON.stringify({ detail: "Expired" }), { status: 401 }));
      }
      if (url.endsWith("/api/matches/demo")) {
        return Promise.resolve(new Response(JSON.stringify(MATCH_DETAIL("demo")), { status: 200 }));
      }
      if (url.includes("/balls")) return Promise.resolve(new Response(JSON.stringify({ balls: [] }), { status: 200 }));
      if (url.includes("/commentary")) return Promise.resolve(new Response(JSON.stringify({ commentary: [] }), { status: 200 }));
      if (url.includes("/predictions")) return Promise.resolve(new Response(JSON.stringify({ match_id: "demo", current_innings: 1, open_over: 1, predictions: [] }), { status: 200 }));
      if (url.includes("/leaderboard")) return Promise.resolve(new Response(JSON.stringify({ match_id: "demo", entries: [] }), { status: 200 }));
      if (url.includes("/chat")) return Promise.resolve(new Response(JSON.stringify({ match_id: "demo", messages: [] }), { status: 200 }));
      return Promise.reject(new Error(`Unexpected: ${url}`));
    });

    window.history.pushState({}, "", "/matches/demo");
    render(<App />);

    await waitFor(() => {
      expect(window.location.pathname).toBe("/login");
      expect(window.location.search).toBe("?redirect=%2Fmatches%2Fdemo");
    });
    expect(ticketCalls).toBe(1);
    expect(window.localStorage.getItem("krikbuzz_auth_token")).toBeNull();
  });

  it("clears Ask AI history and transient state when switching matchId", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/api/auth/me")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({ id: "u1", email: "fan@example.com", name: "Fan", role: "fan" }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith("/api/auth/ws-ticket")) {
        return Promise.resolve(
          new Response(JSON.stringify({ ticket: "tk", expires_in: 30 }), { status: 200 }),
        );
      }
      if (url.includes("/api/matches/demo/ask") && init?.method === "POST") {
        return Promise.resolve(
          new Response(JSON.stringify({ answer: "Demo score is 4/0." }), { status: 200 }),
        );
      }
      if (url.endsWith("/api/matches/demo")) {
        return Promise.resolve(new Response(JSON.stringify(MATCH_DETAIL("demo")), { status: 200 }));
      }
      if (url.endsWith("/api/matches/other")) {
        return Promise.resolve(new Response(JSON.stringify(MATCH_DETAIL("other")), { status: 200 }));
      }
      if (url.includes("/balls")) return Promise.resolve(new Response(JSON.stringify({ balls: [] }), { status: 200 }));
      if (url.includes("/commentary")) return Promise.resolve(new Response(JSON.stringify({ commentary: [] }), { status: 200 }));
      if (url.includes("/predictions")) return Promise.resolve(new Response(JSON.stringify({ match_id: "demo", current_innings: 1, open_over: 1, predictions: [] }), { status: 200 }));
      if (url.includes("/leaderboard")) return Promise.resolve(new Response(JSON.stringify({ match_id: "demo", entries: [] }), { status: 200 }));
      if (url.includes("/chat")) return Promise.resolve(new Response(JSON.stringify({ match_id: "demo", messages: [] }), { status: 200 }));
      return Promise.reject(new Error(`Unexpected: ${url}`));
    });

    window.history.pushState({}, "", "/matches/demo");
    const { rerender } = render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Ask the Match AI" })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: "Ask the Match AI" }));
    fireEvent.click(screen.getByRole("button", { name: "What is the current score?" }));
    await waitFor(() => {
      expect(screen.getByText("Demo score is 4/0.")).toBeInTheDocument();
    });

    // Navigate to a different matchId and confirm prior Ask AI answer is cleared
    window.history.pushState({}, "", "/matches/other");
    window.dispatchEvent(new PopStateEvent("popstate"));
    rerender(<App />);

    await waitFor(() => {
      expect(screen.queryByText("Demo score is 4/0.")).not.toBeInTheDocument();
    });
  });
});
