import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import {
  ApiError,
  fetchCurrentUser,
  isAbortError,
  isTransientError,
  loginRequest,
  logoutRequest,
  signupRequest,
} from "../services/api";
import type { UserProfile } from "../types/api";

const TOKEN_STORAGE_KEY = "krikbuzz_auth_token";
const AUTH_RETRY_MAX_ATTEMPTS = 6;
const AUTH_RETRY_BASE_MS = 2000;
const AUTH_RETRY_MAX_MS = 30_000;

interface AuthContextValue {
  user: UserProfile | null;
  token: string | null;
  loading: boolean;
  authReconnecting: boolean;
  login: (email: string, password: string) => Promise<UserProfile>;
  signup: (name: string, email: string, password: string) => Promise<UserProfile>;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(() => {
    try {
      return window.localStorage.getItem(TOKEN_STORAGE_KEY);
    } catch {
      return null;
    }
  });
  const [user, setUser] = useState<UserProfile | null>(null);
  const [loading, setLoading] = useState<boolean>(Boolean(token));
  const [authReconnecting, setAuthReconnecting] = useState<boolean>(false);

  const persistToken = useCallback((nextToken: string | null) => {
    setToken(nextToken);
    try {
      if (nextToken) {
        window.localStorage.setItem(TOKEN_STORAGE_KEY, nextToken);
      } else {
        window.localStorage.removeItem(TOKEN_STORAGE_KEY);
      }
    } catch {
      // Ignore storage quota/privacy mode failures.
    }
  }, []);

  useEffect(() => {
    if (!token) {
      setUser(null);
      setLoading(false);
      setAuthReconnecting(false);
      return;
    }

    let cancelled = false;
    let activeController: AbortController | null = null;
    let retryTimer: number | null = null;
    let attempts = 0;

    const clearTimer = () => {
      if (retryTimer !== null) {
        window.clearTimeout(retryTimer);
        retryTimer = null;
      }
    };

    const verifySession = async (isInitial: boolean) => {
      if (cancelled) return;
      activeController?.abort();
      const controller = new AbortController();
      activeController = controller;
      if (isInitial) {
        setLoading(true);
      }
      try {
        const profile = await fetchCurrentUser(token, controller.signal);
        if (cancelled) return;
        setUser(profile);
        setAuthReconnecting(false);
        attempts = 0;
      } catch (error: unknown) {
        if (cancelled || isAbortError(error)) {
          return;
        }
        // Only clear persisted session on genuine auth rejection (401/403),
        // never during transient backend restarts or network outages.
        if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
          persistToken(null);
          setUser(null);
          setAuthReconnecting(false);
          return;
        }
        if (isTransientError(error) && attempts < AUTH_RETRY_MAX_ATTEMPTS) {
          setAuthReconnecting(true);
          const delay = Math.min(AUTH_RETRY_BASE_MS * 2 ** attempts, AUTH_RETRY_MAX_MS);
          attempts += 1;
          clearTimer();
          retryTimer = window.setTimeout(() => {
            void verifySession(false);
          }, delay);
          return;
        }
        setAuthReconnecting(false);
      } finally {
        if (!cancelled && isInitial) {
          setLoading(false);
        }
      }
    };

    const handleOnline = () => {
      if (cancelled) return;
      clearTimer();
      attempts = 0;
      void verifySession(false);
    };

    window.addEventListener("online", handleOnline);
    void verifySession(true);

    return () => {
      cancelled = true;
      clearTimer();
      activeController?.abort();
      window.removeEventListener("online", handleOnline);
    };
  }, [token, persistToken]);

  const login = useCallback(
    async (email: string, password: string) => {
      const response = await loginRequest(email, password);
      persistToken(response.token);
      setUser(response.user);
      return response.user;
    },
    [persistToken],
  );

  const signup = useCallback(
    async (name: string, email: string, password: string) => {
      const response = await signupRequest(name, email, password);
      persistToken(response.token);
      setUser(response.user);
      return response.user;
    },
    [persistToken],
  );

  const logout = useCallback(() => {
    if (token) {
      logoutRequest(token).catch(() => undefined);
    }
    persistToken(null);
    setUser(null);
  }, [persistToken, token]);

    const value = useMemo<AuthContextValue>(
    () => ({ user, token, loading, authReconnecting, login, signup, logout }),
    [user, token, loading, authReconnecting, login, signup, logout],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside an AuthProvider.");
  }
  return ctx;
}
