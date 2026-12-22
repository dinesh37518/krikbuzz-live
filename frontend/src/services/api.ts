import type {
  AdminOverviewResponse,
  AuthResponse,
  BallEvent,
  ChatMessageItem,
  CommentaryItem,
  HealthResponse,
  LeaderboardResponse,
  MatchDetail,
  MatchSummary,
  PredictionItem,
  PredictionListResponse,
  SimulateResponse,
  UserProfile,
} from "../types/api";

const DEFAULT_API_BASE_URL = "http://localhost:8000";
const DEFAULT_WS_BASE_URL = "ws://localhost:8000";

export const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL ?? DEFAULT_API_BASE_URL
).replace(/\/+$/, "");

export const WS_BASE_URL = (
  import.meta.env.VITE_WS_BASE_URL ?? DEFAULT_WS_BASE_URL
).replace(/\/+$/, "");

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function requestJson<T>(
  path: string,
  options: RequestInit = {},
  token?: string | null,
): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set("Accept", "application/json");
  if (options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers,
  });

  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const payload = (await response.json()) as { detail?: unknown };
      if (typeof payload.detail === "string" && payload.detail.trim()) {
        detail = payload.detail;
      } else if (Array.isArray(payload.detail) && payload.detail.length > 0) {
        const first = payload.detail[0] as { msg?: unknown };
        if (typeof first?.msg === "string") {
          detail = first.msg;
        }
      }
    } catch {
      // Keep status-based fallback message.
    }
    throw new ApiError(response.status, detail);
  }

  return (await response.json()) as T;
}

export function isSafeMatchRedirect(target: string | null): string | null {
  if (!target) {
    return null;
  }
  if (!target.startsWith("/") || target.startsWith("//")) {
    return null;
  }
  if (target.startsWith("/matches/") || target === "/admin") {
    return target;
  }
  return null;
}

export function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/api/v1/health", { method: "GET", signal });
}

export function fetchMatches(signal?: AbortSignal): Promise<MatchSummary[]> {
  return requestJson<MatchSummary[]>("/api/matches", { method: "GET", signal });
}

export function fetchMatchDetail(matchId: string, signal?: AbortSignal): Promise<MatchDetail> {
  return requestJson<MatchDetail>(`/api/matches/${encodeURIComponent(matchId)}`, {
    method: "GET",
    signal,
  });
}

export async function fetchMatchBalls(
  matchId: string,
  since = 0,
  signal?: AbortSignal,
): Promise<BallEvent[]> {
  const data = await requestJson<{ balls: BallEvent[] }>(
    `/api/matches/${encodeURIComponent(matchId)}/balls?since=${since}`,
    { method: "GET", signal },
  );
  return data.balls;
}

export async function fetchMatchCommentary(
  matchId: string,
  since = 0,
  signal?: AbortSignal,
): Promise<CommentaryItem[]> {
  const data = await requestJson<{ commentary: CommentaryItem[] }>(
    `/api/matches/${encodeURIComponent(matchId)}/commentary?since=${since}`,
    { method: "GET", signal },
  );
  return data.commentary;
}

export function loginRequest(email: string, password: string): Promise<AuthResponse> {
  return requestJson<AuthResponse>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
}

export function signupRequest(name: string, email: string, password: string): Promise<AuthResponse> {
  return requestJson<AuthResponse>("/api/auth/signup", {
    method: "POST",
    body: JSON.stringify({ name, email, password }),
  });
}

export function fetchCurrentUser(token: string, signal?: AbortSignal): Promise<UserProfile> {
  return requestJson<UserProfile>("/api/auth/me", { method: "GET", signal }, token);
}

export function issueWsTicket(
  token: string,
  matchId: string,
): Promise<{ ticket: string; expires_in: number }> {
  return requestJson<{ ticket: string; expires_in: number }>(
    "/api/auth/ws-ticket",
    { method: "POST", body: JSON.stringify({ match_id: matchId }) },
    token,
  );
}

export function askMatchQuestion(
  token: string,
  matchId: string,
  question: string,
): Promise<{ answer: string }> {
  return requestJson<{ answer: string }>(
    `/api/matches/${encodeURIComponent(matchId)}/ask`,
    { method: "POST", body: JSON.stringify({ question }) },
    token,
  );
}

export function fetchMyPredictions(
  token: string,
  matchId: string,
  signal?: AbortSignal,
): Promise<PredictionListResponse> {
  return requestJson<PredictionListResponse>(
    `/api/matches/${encodeURIComponent(matchId)}/predictions`,
    { method: "GET", signal },
    token,
  );
}

export function submitPrediction(
  token: string,
  matchId: string,
  predictedRuns: number,
  targetOverNumber?: number,
): Promise<PredictionItem> {
  const payload: Record<string, number> = { predicted_runs: predictedRuns };
  if (typeof targetOverNumber === "number") {
    payload.target_over_number = targetOverNumber;
  }
  return requestJson<PredictionItem>(
    `/api/matches/${encodeURIComponent(matchId)}/predictions`,
    { method: "POST", body: JSON.stringify(payload) },
    token,
  );
}

export function fetchLeaderboard(
  matchId?: string,
  signal?: AbortSignal,
): Promise<LeaderboardResponse> {
  const path = matchId
    ? `/api/matches/${encodeURIComponent(matchId)}/leaderboard`
    : "/api/leaderboard";
  return requestJson<LeaderboardResponse>(path, { method: "GET", signal });
}

export async function fetchChatHistory(
  token: string,
  matchId: string,
  signal?: AbortSignal,
): Promise<ChatMessageItem[]> {
  const data = await requestJson<{ messages: ChatMessageItem[] }>(
    `/api/matches/${encodeURIComponent(matchId)}/chat?limit=60`,
    { method: "GET", signal },
    token,
  );
  return data.messages;
}

export function sendChatMessage(
  token: string,
  matchId: string,
  body: string,
): Promise<ChatMessageItem> {
  return requestJson<ChatMessageItem>(
    `/api/matches/${encodeURIComponent(matchId)}/chat`,
    { method: "POST", body: JSON.stringify({ body }) },
    token,
  );
}

export function moderateChatMessage(
  token: string,
  matchId: string,
  messageId: string,
  status: "approved" | "removed",
  reason?: string,
): Promise<ChatMessageItem> {
  return requestJson<ChatMessageItem>(
    `/api/matches/${encodeURIComponent(matchId)}/chat/${encodeURIComponent(messageId)}`,
    {
      method: "PATCH",
      body: JSON.stringify({ moderation_status: status, moderation_reason: reason ?? null }),
    },
    token,
  );
}

export function controlSimulator(
  token: string,
  matchId: string,
  action: "step" | "start" | "pause" | "stop",
): Promise<SimulateResponse> {
  return requestJson<SimulateResponse>(
    `/api/matches/${encodeURIComponent(matchId)}/simulate`,
    { method: "POST", body: JSON.stringify({ action }) },
    token,
  );
}

export function fetchAdminOverview(
  token: string,
  signal?: AbortSignal,
): Promise<AdminOverviewResponse> {
  return requestJson<AdminOverviewResponse>(
    "/api/admin/overview",
    { method: "GET", signal },
    token,
  );
}
