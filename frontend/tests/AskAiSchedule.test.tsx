import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { AskMatchAiPage } from "../src/pages/AskMatchAiPage";

vi.mock("../src/context/AuthContext", () => ({
  useAuth: () => ({
    token: "test-token",
    user: { id: "u1", name: "Fan", email: "fan@example.com", role: "fan" },
    loading: false,
    login: vi.fn(),
    signup: vi.fn(),
    logout: vi.fn(),
  }),
}));

describe("AskMatchAiPage schedule responses", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders selectable match cards with scores and IST times without contradictory clarification", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) => {
      const body = JSON.parse(String(init?.body ?? "{}")) as { question?: string; match_id?: string };
      if (body.match_id === "sportscore:tripura-vs-bengal") {
        return new Response(
          JSON.stringify({
            answer: "Tripura vs Bengal is LIVE: Tripura 240/8 (50 ov).",
            grounded_records_used: 1,
            attribution: "Powered by SportScore",
            response_status: "answered",
            selected_match: {
              id: "sportscore:tripura-vs-bengal",
              name: "Tripura vs Bengal",
              tournament_name: "Vijay Hazare Trophy",
              match_status: "live",
              scheduled_at: "2026-12-27T03:30:00Z",
              scheduled_has_time: true,
              scheduled_display_ist: "27 Dec 2026 · 09:00 AM IST",
              source: "provider",
              freshness_status: "FRESH",
            },
            candidate_matches: [],
            supporting_facts: ["Tripura: 240/8 (50 ov)"],
            unavailable_details: [],
            retrieval_summary: { generation_mode: "deterministic" },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          answer:
            "Found 2 matches for today (27 Dec 2026, IST) (1 live, 1 upcoming). Select any match below to view details or ask match-specific questions.",
          grounded_records_used: 2,
          attribution: "Powered by SportScore",
          response_status: "answered",
          selected_match: null,
          candidate_matches: [
            {
              id: "sportscore:tripura-vs-bengal",
              name: "Tripura vs Bengal",
              tournament_name: "Vijay Hazare Trophy",
              match_status: "live",
              scheduled_at: "2026-12-27T03:30:00Z",
              scheduled_has_time: true,
              scheduled_display_ist: "27 Dec 2026 · 09:00 AM IST",
              current_score: "Tripura 240/8 (50 ov)",
              source: "provider",
              scorecard_available: true,
              freshness_status: "FRESH",
            },
            {
              id: "sportscore:mumbai-vs-delhi",
              name: "Mumbai vs Delhi",
              tournament_name: "Vijay Hazare Trophy",
              match_status: "upcoming",
              scheduled_at: "2026-12-27T13:30:00Z",
              scheduled_has_time: true,
              scheduled_display_ist: "27 Dec 2026 · 07:00 PM IST",
              current_score: null,
              source: "provider",
              scorecard_available: false,
              freshness_status: "UNKNOWN",
            },
          ],
          supporting_facts: [
            "Tripura vs Bengal (Vijay Hazare Trophy) · 27 Dec 2026 · 09:00 AM IST · LIVE · Tripura 240/8 (50 ov)",
          ],
          unavailable_details: [],
          retrieval_summary: {
            provider_matches_searched: 2,
            db_matches_searched: 0,
            generation_mode: "deterministic",
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    render(
      <MemoryRouter>
        <AskMatchAiPage />
      </MemoryRouter>,
    );

    const input = screen.getByLabelText("Ask a cricket question");
    fireEvent.change(input, { target: { value: "What are today's matches?" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask AI" }));

    await waitFor(() => {
      expect(screen.getByText(/Found 2 matches for today/i)).toBeTruthy();
    });
    expect(screen.queryByText(/Include a date, tournament\/series name/i)).toBeNull();
    expect(screen.getByText("Tripura vs Bengal")).toBeTruthy();
    expect(screen.getByText("Tripura 240/8 (50 ov)")).toBeTruthy();
    expect(screen.getByText("Mumbai vs Delhi")).toBeTruthy();
    expect(screen.getByText(/07:00 PM IST/i)).toBeTruthy();

    // Selecting a match card focuses it and queries its overview.
    fireEvent.click(screen.getByText("Tripura vs Bengal").closest("button")!);
    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledTimes(2);
    });
    expect(screen.getByText(/Tripura vs Bengal is LIVE: Tripura 240\/8/i)).toBeTruthy();
  });
});
