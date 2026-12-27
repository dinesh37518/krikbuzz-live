import { describe, expect, it } from "vitest";
import { resolveServiceUrls } from "../src/services/api";

describe("resolveServiceUrls production safeguards", () => {
  it("throws when VITE_API_BASE_URL is missing in production", () => {
    expect(() =>
      resolveServiceUrls({ apiUrl: undefined, wsUrl: "wss://api.example", isProd: true }),
    ).toThrow(/VITE_API_BASE_URL/);
    expect(() =>
      resolveServiceUrls({ apiUrl: "   ", wsUrl: "wss://api.example", isProd: true }),
    ).toThrow(/VITE_API_BASE_URL/);
  });

  it("throws when VITE_WS_BASE_URL is missing in production", () => {
    expect(() =>
      resolveServiceUrls({ apiUrl: "https://api.example", wsUrl: undefined, isProd: true }),
    ).toThrow(/VITE_WS_BASE_URL/);
    expect(() =>
      resolveServiceUrls({ apiUrl: "https://api.example", wsUrl: "", isProd: true }),
    ).toThrow(/VITE_WS_BASE_URL/);
  });

  it("rejects non-HTTPS API URLs in production", () => {
    expect(() =>
      resolveServiceUrls({
        apiUrl: "http://api.example",
        wsUrl: "wss://api.example",
        isProd: true,
      }),
    ).toThrow(/https:\/\//);
    expect(() =>
      resolveServiceUrls({ apiUrl: "not-a-url", wsUrl: "wss://api.example", isProd: true }),
    ).toThrow(/VITE_API_BASE_URL/);
  });

  it("rejects non-WSS WebSocket URLs in production", () => {
    expect(() =>
      resolveServiceUrls({
        apiUrl: "https://api.example",
        wsUrl: "ws://api.example",
        isProd: true,
      }),
    ).toThrow(/wss:\/\//);
    expect(() =>
      resolveServiceUrls({
        apiUrl: "https://api.example",
        wsUrl: "https://api.example",
        isProd: true,
      }),
    ).toThrow(/wss:\/\//);
  });

  it("accepts valid HTTPS and WSS URLs in production and trims trailing slashes", () => {
    expect(
      resolveServiceUrls({
        apiUrl: "https://api.example///",
        wsUrl: "wss://api.example/ws/",
        isProd: true,
      }),
    ).toEqual({
      apiBaseUrl: "https://api.example",
      wsBaseUrl: "wss://api.example/ws",
    });
  });

  it("preserves localhost defaults and custom overrides in development", () => {
    expect(resolveServiceUrls({ apiUrl: undefined, wsUrl: undefined, isProd: false })).toEqual({
      apiBaseUrl: "http://localhost:8000",
      wsBaseUrl: "ws://localhost:8000",
    });
    expect(
      resolveServiceUrls({
        apiUrl: "http://127.0.0.1:9000/",
        wsUrl: "ws://127.0.0.1:9000/",
        isProd: false,
      }),
    ).toEqual({
      apiBaseUrl: "http://127.0.0.1:9000",
      wsBaseUrl: "ws://127.0.0.1:9000",
    });
  });
});
