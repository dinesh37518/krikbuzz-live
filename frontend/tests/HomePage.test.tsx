import "@testing-library/jest-dom/vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";

describe("Krikbuzz Live foundation shell", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders brand identity and honest backend status when API is reachable", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          status: "ok",
          service: "Krikbuzz Live API",
          environment: "development",
          database: "not_configured",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    render(<App />);

    expect(
      screen.getByRole("heading", { name: /krikbuzz live/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Feel the Cricket. Live the Moment."),
    ).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByTestId("backend-status")).toHaveTextContent(
        "Reachable (development)",
      );
    });
    expect(screen.getByTestId("database-status")).toHaveTextContent(
      "Not configured",
    );
  });

  it("reports offline status honestly when backend cannot be reached", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValueOnce(new Error("Network error"));

    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("backend-status")).toHaveTextContent("Offline");
    });
    expect(screen.getByTestId("database-status")).toHaveTextContent(
      "Unavailable",
    );
  });
});
