import type {
  AdminOverviewResponse,
  AuthResponse,
  BallEvent,
  ChatHistoryResponse,
  ChatMessageItem,
  CommentaryItem,
  ExternalMatch,
  GlobalDiagnosticsResponse,
  GlobalMatchListResponse,
  HealthResponse,
  HonestUnavailableResponse,
  LeaderboardResponse,
  ManualRefreshResponse,
  MatchDetail,
  MatchSummary,
  ModerationQueueResponse,
  ModerationQueueStatusFilter,
  PlatformAiAskResponse,
  PlatformCapabilitiesResponse,
  PlatformSearchResponse,
  PlatformStatisticsResponse,
  PlayerPhotoMeta,
  PlayerRecord,
  PredictionBucket,
  PredictionItem,
  PredictionListResponse,
  ProviderStatus,
  SeriesDetail,
  SeriesSummary,
  SimulateResponse,
  TeamListItem,
  TeamProfile,
  UnifiedScorecardResponse,
  UserProfile,
} from "../types/api";

const DEFAULT_API_BASE_URL = "http://localhost:8000";
const DEFAULT_WS_BASE_URL = "ws://localhost:8000";

function normalizeBaseUrl(raw: string): string {
  return raw.trim().replace(/\/+$/, "");
}

export function resolveServiceUrls({
  apiUrl,
  wsUrl,
  isProd,
}: {
  apiUrl?: string;
  wsUrl?: string;
  isProd: boolean;
}): { apiBaseUrl: string; wsBaseUrl: string } {
  const cleanedApi = typeof apiUrl === "string" ? normalizeBaseUrl(apiUrl) : "";
  const cleanedWs = typeof wsUrl === "string" ? normalizeBaseUrl(wsUrl) : "";

  if (!isProd) {
    return {
      apiBaseUrl: cleanedApi || DEFAULT_API_BASE_URL,
      wsBaseUrl: cleanedWs || DEFAULT_WS_BASE_URL,
    };
  }

  if (!cleanedApi) {
    throw new Error(
      "Missing required production configuration: VITE_API_BASE_URL must be set to an https:// URL.",
    );
  }
  if (!cleanedWs) {
    throw new Error(
      "Missing required production configuration: VITE_WS_BASE_URL must be set to a wss:// URL.",
    );
  }

  let parsedApi: URL;
  try {
    parsedApi = new URL(cleanedApi);
  } catch {
    throw new Error(
      "Invalid production configuration: VITE_API_BASE_URL must be a valid https:// URL.",
    );
  }
  if (parsedApi.protocol !== "https:") {
    throw new Error(
      "Invalid production configuration: VITE_API_BASE_URL must use https:// in production.",
    );
  }

  let parsedWs: URL;
  try {
    parsedWs = new URL(cleanedWs);
  } catch {
    throw new Error(
      "Invalid production configuration: VITE_WS_BASE_URL must be a valid wss:// URL.",
    );
  }
  if (parsedWs.protocol !== "wss:") {
    throw new Error(
      "Invalid production configuration: VITE_WS_BASE_URL must use wss:// in production.",
    );
  }

  return {
    apiBaseUrl: cleanedApi,
    wsBaseUrl: cleanedWs,
  };
}

const resolvedUrls = resolveServiceUrls({
  apiUrl: import.meta.env.VITE_API_BASE_URL,
  wsUrl: import.meta.env.VITE_WS_BASE_URL,
  isProd: import.meta.env.PROD,
});

export const API_BASE_URL = resolvedUrls.apiBaseUrl;
export const WS_BASE_URL = resolvedUrls.wsBaseUrl;

export class ApiError extends Error {
  status: number;
  retryAfterSeconds?: number | null;
  constructor(status: number, message: string, retryAfterSeconds?: number | null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.retryAfterSeconds = retryAfterSeconds ?? null;
  }
}

const DEFAULT_REQUEST_TIMEOUT_MS = 15_000;
const MAX_GET_RETRIES = 2;
const RETRY_BASE_DELAY_MS = 400;
const RETRY_MAX_DELAY_MS = 1_500;
const TRANSIENT_HTTP_STATUSES = new Set([408, 502, 503, 504]);
const RECOVERABLE_POLL_STATUSES = new Set([0, 408, 429, 500, 502, 503, 504]);
const inFlightGets = new Map<string, Promise<unknown>>();

export function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

export function isAuthError(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401;
}

export function isTransientError(error: unknown): boolean {
  if (isAbortError(error)) {
    return false;
  }
  if (error instanceof ApiError) {
    return error.status === 0 || TRANSIENT_HTTP_STATUSES.has(error.status);
  }
  // Browser fetch throws TypeError on connection refused, DNS errors, or backend restart drops.
  return error instanceof TypeError;
}

/**
 * True for temporary outages/throttling where bounded background recovery should continue
 * (includes 429 and 500, while keeping permanent 401/403/404 errors non-recoverable).
 */
export function isRecoverablePollingError(error: unknown): boolean {
  if (isAbortError(error)) {
    return false;
  }
  if (error instanceof ApiError) {
    return RECOVERABLE_POLL_STATUSES.has(error.status);
  }
  return error instanceof TypeError;
}

/**
 * Parse an HTTP Retry-After header (numeric delay-seconds or RFC HTTP-date) into
 * bounded future whole seconds, returning null for invalid, zero, or past values.
 */
export function parseRetryAfterSeconds(
  rawRetryAfter: string | null | undefined,
  nowMs: number = Date.now(),
): number | null {
  if (!rawRetryAfter) return null;
  const trimmed = rawRetryAfter.trim();
  if (!trimmed) return null;

  if (/^\d+(?:\.\d+)?$/.test(trimmed)) {
    const parsed = Number(trimmed);
    if (Number.isFinite(parsed) && parsed > 0) {
      return Math.min(Math.ceil(parsed), 300);
    }
    return null;
  }

  const dateMs = Date.parse(trimmed);
  if (!Number.isFinite(dateMs)) {
    return null;
  }
  const deltaSeconds = Math.ceil((dateMs - nowMs) / 1000);
  return deltaSeconds > 0 ? Math.min(deltaSeconds, 300) : null;
}

/** Compute bounded minimum retry delay (ms) honoring Retry-After for HTTP 429 responses. */
export function getRetryAfterDelayMs(error: unknown): number | null {
  if (!(error instanceof ApiError)) return null;
  if (typeof error.retryAfterSeconds === "number" && error.retryAfterSeconds > 0) {
    return Math.min(Math.max(error.retryAfterSeconds * 1000, 5_000), 120_000);
  }
  if (error.status === 429) {
    return 30_000;
  }
  return null;
}

function waitWithSignal(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = window.setTimeout(() => {
      if (signal) {
        signal.removeEventListener("abort", onAbort);
      }
      resolve();
    }, ms);
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    };
    if (signal) {
      signal.addEventListener("abort", onAbort, { once: true });
    }
  });
}

async function fetchWithTimeout(
  url: string,
  init: RequestInit,
  timeoutMs: number,
  callerSignal?: AbortSignal,
): Promise<Response> {
  const controller = new AbortController();
  let timedOut = false;

  const onCallerAbort = () => controller.abort();
  if (callerSignal) {
    if (callerSignal.aborted) {
      throw new DOMException("Aborted", "AbortError");
    }
    callerSignal.addEventListener("abort", onCallerAbort, { once: true });
  }

  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  try {
    return await fetch(url, { ...init, signal: controller.signal });
  } catch (err: unknown) {
    if (timedOut) {
      throw new ApiError(0, "Request timed out — server may be restarting.");
    }
    if (callerSignal?.aborted || isAbortError(err)) {
      throw new DOMException("Aborted", "AbortError");
    }
    throw err;
  } finally {
    window.clearTimeout(timer);
    if (callerSignal) {
      callerSignal.removeEventListener("abort", onCallerAbort);
    }
  }
}

async function executeJsonRequest<T>(
  url: string,
  options: RequestInit,
  headers: Headers,
  isIdempotentGet: boolean,
): Promise<T> {
  const callerSignal = options.signal ?? undefined;
  const maxRetries = isIdempotentGet ? MAX_GET_RETRIES : 0;

  for (let attempt = 0; attempt <= maxRetries; attempt += 1) {
    try {
      const response = await fetchWithTimeout(
        url,
        {
          ...options,
          headers,
          cache: isIdempotentGet ? (options.cache ?? "no-store") : options.cache,
        },
        DEFAULT_REQUEST_TIMEOUT_MS,
        callerSignal,
      );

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
        const retryAfterSeconds = parseRetryAfterSeconds(response.headers.get("Retry-After"));
        const apiErr = new ApiError(response.status, detail, retryAfterSeconds);
        // Never retry permanent 4xx/429/500 immediately (only fast retries on 408/502/503/504 GET/HEAD).
        if (isIdempotentGet && attempt < maxRetries && isTransientError(apiErr)) {
          const delay = Math.min(
            RETRY_BASE_DELAY_MS * 2 ** attempt + Math.floor(Math.random() * 150),
            RETRY_MAX_DELAY_MS,
          );
          await waitWithSignal(delay, callerSignal);
          continue;
        }
        throw apiErr;
      }

      return (await response.json()) as T;
    } catch (err: unknown) {
      if (isAbortError(err)) {
        throw err;
      }
      if (isIdempotentGet && attempt < maxRetries && isTransientError(err)) {
        const delay = Math.min(
          RETRY_BASE_DELAY_MS * 2 ** attempt + Math.floor(Math.random() * 150),
          RETRY_MAX_DELAY_MS,
        );
        await waitWithSignal(delay, callerSignal);
        continue;
      }
      throw err;
    }
  }

  throw new ApiError(0, "Unable to reach server right now.");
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

  const method = (options.method ?? "GET").toUpperCase();
  const isIdempotentGet = method === "GET" || method === "HEAD";
  const url = `${API_BASE_URL}${path}`;

  // Deduplicate identical concurrent non-signaled GETs to avoid cancelling shared abort controllers.
  const canDedup = method === "GET" && !options.signal;
  const dedupKey = canDedup ? `${token ?? "anon"}:${url}` : null;
  if (dedupKey) {
    const existing = inFlightGets.get(dedupKey);
    if (existing) {
      return existing as Promise<T>;
    }
  }

  const promise = executeJsonRequest<T>(url, { ...options, method }, headers, isIdempotentGet);
  if (dedupKey) {
    inFlightGets.set(dedupKey, promise);
    promise.finally(() => {
      if (inFlightGets.get(dedupKey) === promise) {
        inFlightGets.delete(dedupKey);
      }
    }).catch(() => undefined);
  }
  return promise;
}

export function isSafeMatchRedirect(target: string | null): string | null {
  if (!target) {
    return null;
  }
  if (!target.startsWith("/") || target.startsWith("//")) {
    return null;
  }
  if (target.startsWith("/matches/") || target === "/admin" || target === "/ask-ai") {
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

export function logoutRequest(token: string): Promise<{ status: string }> {
  return requestJson<{ status: string }>("/api/auth/logout", { method: "POST" }, token);
}

export function fetchInningsSummary(
  matchId: string,
  inningsNumber: number,
  signal?: AbortSignal,
): Promise<import("../types/api").InningsSummaryResponse> {
  return requestJson<import("../types/api").InningsSummaryResponse>(
    `/api/matches/${encodeURIComponent(matchId)}/innings/${inningsNumber}/summary`,
    { method: "GET", signal },
  );
}

export function generateInningsSummary(
  token: string,
  matchId: string,
  inningsNumber: number,
): Promise<import("../types/api").InningsSummaryResponse> {
  return requestJson<import("../types/api").InningsSummaryResponse>(
    `/api/matches/${encodeURIComponent(matchId)}/innings/${inningsNumber}/summary`,
    { method: "POST" },
    token,
  );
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
  innings: number,
  over: number,
  bucket: PredictionBucket,
): Promise<PredictionItem> {
  return requestJson<PredictionItem>(
    `/api/matches/${encodeURIComponent(matchId)}/predictions`,
    { method: "POST", body: JSON.stringify({ innings, over, bucket }) },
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

export interface ChatHistoryParams {
  limit?: number;
  after_seq?: number | null;
  before_seq?: number | null;
  after_mod_rev?: number | null;
}

export function fetchChatHistoryPage(
  token: string | null,
  matchId: string,
  params: ChatHistoryParams = {},
  signal?: AbortSignal,
): Promise<ChatHistoryResponse> {
  const sp = new URLSearchParams();
  sp.set("limit", String(params.limit ?? 60));
  if (params.after_seq !== null && params.after_seq !== undefined) {
    sp.set("after_seq", String(params.after_seq));
  }
  if (params.before_seq !== null && params.before_seq !== undefined) {
    sp.set("before_seq", String(params.before_seq));
  }
  if (params.after_mod_rev !== null && params.after_mod_rev !== undefined) {
    sp.set("after_mod_rev", String(params.after_mod_rev));
  }
  return requestJson<ChatHistoryResponse>(
    `/api/matches/${encodeURIComponent(matchId)}/chat?${sp.toString()}`,
    { method: "GET", signal },
    token,
  );
}

export async function fetchChatHistory(
  token: string,
  matchId: string,
  signal?: AbortSignal,
): Promise<ChatMessageItem[]> {
  const data = await fetchChatHistoryPage(token, matchId, { limit: 60 }, signal);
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
  status: "approved" | "rejected" | "removed",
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

export function fetchModerationQueue(
  token: string,
  params: {
    status?: ModerationQueueStatusFilter;
    page?: number;
    page_size?: number;
    match_id?: string;
  } = {},
  signal?: AbortSignal,
): Promise<ModerationQueueResponse> {
  const sp = new URLSearchParams();
  if (params.status) sp.set("status", params.status);
  if (params.page) sp.set("page", String(params.page));
  if (params.page_size) sp.set("page_size", String(params.page_size));
  if (params.match_id) sp.set("match_id", params.match_id);
  const qs = sp.toString();
  return requestJson<ModerationQueueResponse>(
    `/api/admin/moderation/queue${qs ? `?${qs}` : ""}`,
    { method: "GET", signal },
    token,
  );
}

export interface GlobalMatchFilters {
  status?: string;
  include_stale_live?: boolean;
  category?: string;
  format?: string;
  country?: string;
  tournament?: string;
  date?: string;
  date_from?: string;
  date_to?: string;
  q?: string;
  page?: number;
  page_size?: number;
}

export function fetchGlobalMatches(
  filters: GlobalMatchFilters = {},
  signal?: AbortSignal,
): Promise<GlobalMatchListResponse> {
  const params = new URLSearchParams();
  if (filters.status && filters.status !== "all") params.set("status", filters.status);
  if (filters.include_stale_live) params.set("include_stale_live", "true");
  if (filters.category && filters.category !== "all") params.set("category", filters.category);
  if (filters.format && filters.format !== "all") params.set("format", filters.format);
  if (filters.country) params.set("country", filters.country);
  if (filters.tournament) params.set("tournament", filters.tournament);
  if (filters.date) params.set("date", filters.date);
  if (filters.date_from) params.set("date_from", filters.date_from);
  if (filters.date_to) params.set("date_to", filters.date_to);
  if (filters.q) params.set("q", filters.q);
  if (filters.page) params.set("page", String(filters.page));
  if (filters.page_size) params.set("page_size", String(filters.page_size));
  const qs = params.toString();
  return requestJson<GlobalMatchListResponse>(
    `/api/global/matches${qs ? `?${qs}` : ""}`,
    { method: "GET", signal },
  );
}

export function fetchGlobalMatchDetail(
  matchId: string,
  signal?: AbortSignal,
): Promise<ExternalMatch> {
  return requestJson<ExternalMatch>(
    `/api/global/matches/${encodeURIComponent(matchId)}`,
    { method: "GET", signal },
  );
}

export function fetchExternalMatchUpdates(
  matchId: string,
  limit = 50,
  signal?: AbortSignal,
): Promise<import("../types/api").ExternalMatchUpdatesResponse> {
  const sp = new URLSearchParams({ limit: String(limit) });
  return requestJson<import("../types/api").ExternalMatchUpdatesResponse>(
    `/api/global/matches/${encodeURIComponent(matchId)}/updates?${sp.toString()}`,
    { method: "GET", signal },
  );
}

export function fetchExternalChatHistoryPage(
  token: string | null,
  matchId: string,
  params: ChatHistoryParams = {},
  signal?: AbortSignal,
): Promise<ChatHistoryResponse> {
  const sp = new URLSearchParams();
  sp.set("limit", String(params.limit ?? 60));
  if (params.after_seq !== null && params.after_seq !== undefined) {
    sp.set("after_seq", String(params.after_seq));
  }
  if (params.before_seq !== null && params.before_seq !== undefined) {
    sp.set("before_seq", String(params.before_seq));
  }
  if (params.after_mod_rev !== null && params.after_mod_rev !== undefined) {
    sp.set("after_mod_rev", String(params.after_mod_rev));
  }
  return requestJson<ChatHistoryResponse>(
    `/api/global/matches/${encodeURIComponent(matchId)}/chat?${sp.toString()}`,
    { method: "GET", signal },
    token,
  );
}

export function sendExternalChatMessage(
  token: string,
  matchId: string,
  body: string,
): Promise<ChatMessageItem> {
  return requestJson<ChatMessageItem>(
    `/api/global/matches/${encodeURIComponent(matchId)}/chat`,
    { method: "POST", body: JSON.stringify({ body }) },
    token,
  );
}

export function moderateExternalChatMessage(
  token: string,
  matchId: string,
  messageId: string,
  status: "approved" | "rejected" | "removed",
  reason?: string,
): Promise<ChatMessageItem> {
  return requestJson<ChatMessageItem>(
    `/api/global/matches/${encodeURIComponent(matchId)}/chat/${encodeURIComponent(messageId)}`,
    {
      method: "PATCH",
      body: JSON.stringify({ moderation_status: status, moderation_reason: reason ?? null }),
    },
    token,
  );
}

export function fetchUnifiedScorecard(
  matchId: string,
  signal?: AbortSignal,
): Promise<UnifiedScorecardResponse> {
  return requestJson<UnifiedScorecardResponse>(
    `/api/matches/${encodeURIComponent(matchId)}/scorecard`,
    { method: "GET", signal },
  );
}

/** Explicit admin-only quota-guarded provider scorecard fetch (never called on public reads). */
export function fetchAdminProviderScorecard(
  token: string,
  matchId: string,
  signal?: AbortSignal,
): Promise<UnifiedScorecardResponse> {
  return requestJson<UnifiedScorecardResponse>(
    `/api/matches/${encodeURIComponent(matchId)}/scorecard/fetch`,
    { method: "POST", signal },
    token,
  );
}

export function fetchMatchAnalytics(
  matchId: string,
  signal?: AbortSignal,
): Promise<import("../types/api").MatchAnalyticsResponse> {
  return requestJson<import("../types/api").MatchAnalyticsResponse>(
    `/api/matches/${encodeURIComponent(matchId)}/analytics`,
    { method: "GET", signal },
  );
}

export function fetchProviderStatus(signal?: AbortSignal): Promise<ProviderStatus> {
  return requestJson<ProviderStatus>("/api/global/status", { method: "GET", signal });
}

export function fetchGlobalDiagnostics(
  signal?: AbortSignal,
): Promise<GlobalDiagnosticsResponse> {
  return requestJson<GlobalDiagnosticsResponse>("/api/global/diagnostics", {
    method: "GET",
    signal,
  });
}

export function triggerManualRefresh(): Promise<ManualRefreshResponse> {
  return requestJson<ManualRefreshResponse>("/api/global/refresh", { method: "POST" });
}

export function fetchPlatformCapabilities(
  signal?: AbortSignal,
): Promise<PlatformCapabilitiesResponse> {
  return requestJson<PlatformCapabilitiesResponse>("/api/platform/capabilities", {
    method: "GET",
    signal,
  });
}

export function fetchSeriesList(
  params: { category?: string; format?: string; q?: string } = {},
  signal?: AbortSignal,
): Promise<{ total: number; series: SeriesSummary[] }> {
  const sp = new URLSearchParams();
  if (params.category && params.category !== "all") sp.set("category", params.category);
  if (params.format && params.format !== "all") sp.set("format", params.format);
  if (params.q?.trim()) sp.set("q", params.q.trim());
  const qs = sp.toString();
  return requestJson<{ total: number; series: SeriesSummary[] }>(
    `/api/platform/series${qs ? `?${qs}` : ""}`,
    { method: "GET", signal },
  );
}

export function fetchSeriesDetail(seriesId: string, signal?: AbortSignal): Promise<SeriesDetail> {
  return requestJson<SeriesDetail>(`/api/platform/series/${encodeURIComponent(seriesId)}`, {
    method: "GET",
    signal,
  });
}

export function fetchTeamsList(
  q?: string,
  signal?: AbortSignal,
  includeDirectory = false,
): Promise<{ total: number; teams: TeamListItem[]; scope_note: string }> {
  const sp = new URLSearchParams();
  if (q?.trim()) sp.set("q", q.trim());
  if (includeDirectory) sp.set("include_directory", "true");
  const qs = sp.toString();
  return requestJson<{ total: number; teams: TeamListItem[]; scope_note: string }>(
    `/api/platform/teams${qs ? `?${qs}` : ""}`,
    { method: "GET", signal },
  );
}

export function fetchTeamProfile(teamId: string, signal?: AbortSignal): Promise<TeamProfile> {
  return requestJson<TeamProfile>(`/api/platform/teams/${encodeURIComponent(teamId)}`, {
    method: "GET",
    signal,
  });
}

export function fetchPlayersList(
  q?: string,
  signal?: AbortSignal,
): Promise<{
  total: number;
  cached_scorecards_count: number;
  players: PlayerRecord[];
  note: string;
}> {
  const qs = q?.trim() ? `?q=${encodeURIComponent(q.trim())}` : "";
  return requestJson(`/api/platform/players${qs}`, { method: "GET", signal });
}

export function fetchPlayerPhotos(
  signal?: AbortSignal,
): Promise<{ source: string; count: number; photos: Record<string, PlayerPhotoMeta> }> {
  return requestJson("/api/platform/player-photos", { method: "GET", signal });
}

export function fetchPlayerProfile(playerId: string, signal?: AbortSignal): Promise<PlayerRecord> {
  return requestJson<PlayerRecord>(`/api/platform/players/${encodeURIComponent(playerId)}`, {
    method: "GET",
    signal,
  });
}

export function fetchPlatformStatistics(
  format?: string,
  signal?: AbortSignal,
): Promise<PlatformStatisticsResponse> {
  const qs = format && format !== "all" ? `?format=${encodeURIComponent(format)}` : "";
  return requestJson<PlatformStatisticsResponse>(`/api/platform/statistics${qs}`, {
    method: "GET",
    signal,
  });
}

export function fetchPlatformRankings(signal?: AbortSignal): Promise<HonestUnavailableResponse> {
  return requestJson<HonestUnavailableResponse>("/api/platform/rankings", {
    method: "GET",
    signal,
  });
}

export function fetchPlatformNews(signal?: AbortSignal): Promise<HonestUnavailableResponse> {
  return requestJson<HonestUnavailableResponse>("/api/platform/news", {
    method: "GET",
    signal,
  });
}

export function fetchPlatformVideos(signal?: AbortSignal): Promise<HonestUnavailableResponse> {
  return requestJson<HonestUnavailableResponse>("/api/platform/videos", {
    method: "GET",
    signal,
  });
}

export function fetchPlatformSearch(
  params: { q: string; format?: string; category?: string; status?: string },
  signal?: AbortSignal,
): Promise<PlatformSearchResponse> {
  const sp = new URLSearchParams({ q: params.q });
  if (params.format && params.format !== "all") sp.set("format", params.format);
  if (params.category && params.category !== "all") sp.set("category", params.category);
  if (params.status && params.status !== "all") sp.set("status", params.status);
  return requestJson<PlatformSearchResponse>(`/api/platform/search?${sp.toString()}`, {
    method: "GET",
    signal,
  });
}

export function askPlatformAi(
  token: string,
  payload: { question: string; match_id?: string; series_id?: string },
): Promise<PlatformAiAskResponse> {
  return requestJson<PlatformAiAskResponse>(
    "/api/platform/ai/ask",
    { method: "POST", body: JSON.stringify(payload) },
    token,
  );
}
