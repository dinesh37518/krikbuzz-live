import { useState } from "react";
import type { FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Eye, EyeOff, Lock, Mail, User as UserIcon } from "lucide-react";
import { BrandLogo } from "../components/BrandLogo";
import { useAuth } from "../context/AuthContext";
import { ApiError, isSafeMatchRedirect } from "../services/api";

export function AuthPage({ mode }: { mode: "login" | "signup" }) {
  const { login, signup } = useAuth();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const redirectParam = searchParams.get("redirect");
  const safeRedirect = isSafeMatchRedirect(redirectParam) ?? "/";

  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isSignup = mode === "signup";
  const alternatePath = redirectParam
    ? `/${isSignup ? "login" : "signup"}?redirect=${encodeURIComponent(redirectParam)}`
    : `/${isSignup ? "login" : "signup"}`;

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      if (isSignup) {
        await signup(name.trim(), email.trim(), password);
      } else {
        await login(email.trim(), password);
      }
      navigate(safeRedirect, { replace: true });
    } catch (err: unknown) {
      if (err instanceof ApiError) {
        setError(err.message);
      } else {
        setError("Authentication failed. Please try again.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main className="mx-auto flex min-h-[calc(100vh-4rem)] max-w-md flex-col justify-center px-4 py-12">
      <section className="glass-panel rounded-3xl p-7 sm:p-9">
        <div className="space-y-3 text-center">
          <div className="flex justify-center">
            <BrandLogo variant="full" size="md" className="items-center" />
          </div>
          <h1 className="text-2xl font-bold tracking-tight text-white">
            {isSignup ? "Create your fan account" : "Welcome back"}
          </h1>
          <p className="text-xs text-kb-blue-soft/85">
            {safeRedirect.startsWith("/matches/")
              ? `Sign in to continue directly to ${safeRedirect.replace("/matches/", "match ")}.`
              : "Feel the Cricket. Live the Moment."}
          </p>
        </div>

        <form onSubmit={handleSubmit} className="mt-7 space-y-4">
          {isSignup && (
            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-slate-300">Display name</span>
              <div className="relative">
                <UserIcon
                  className="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-slate-400"
                  aria-hidden="true"
                />
                <input
                  id="auth-display-name"
                  name="display_name"
                  type="text"
                  required
                  minLength={2}
                  maxLength={80}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Cricket Fan"
                  autoComplete="name"
                  className="glass-input w-full rounded-xl py-2.5 pr-3.5 pl-10 text-sm"
                />
              </div>
            </label>
          )}

          <label className="block space-y-1.5">
            <span className="text-xs font-medium text-slate-300">Email address</span>
            <div className="relative">
              <Mail
                className="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-slate-400"
                aria-hidden="true"
              />
              <input
                id="auth-email"
                name="email"
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="fan@example.com"
                autoComplete="email"
                className="glass-input w-full rounded-xl py-2.5 pr-3.5 pl-10 text-sm"
              />
            </div>
          </label>

          <label className="block space-y-1.5">
            <span className="text-xs font-medium text-slate-300">Password</span>
            <div className="relative">
              <Lock
                className="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-slate-400"
                aria-hidden="true"
              />
              <input
                id="auth-password"
                name="password"
                type={showPassword ? "text" : "password"}
                required
                minLength={8}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="At least 8 characters"
                autoComplete={isSignup ? "new-password" : "current-password"}
                className="glass-input w-full rounded-xl py-2.5 pr-10 pl-10 text-sm"
              />
              <button
                type="button"
                onClick={() => setShowPassword((prev) => !prev)}
                aria-label={showPassword ? "Hide password" : "Show password"}
                aria-pressed={showPassword}
                className="absolute top-1/2 right-2.5 -translate-y-1/2 rounded-lg p-1 text-slate-400 transition hover:bg-kb-surface hover:text-white cursor-pointer"
              >
                {showPassword ? (
                  <EyeOff className="h-4 w-4" aria-hidden="true" />
                ) : (
                  <Eye className="h-4 w-4" aria-hidden="true" />
                )}
              </button>
            </div>
          </label>

          {error && (
            <p
              role="alert"
              className="rounded-xl border border-rose-500/35 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200"
            >
              {error}
            </p>
          )}

          <button
            type="submit"
            disabled={submitting}
            className="w-full rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue py-2.5 text-sm font-semibold text-white shadow-lg shadow-kb-purple/25 transition hover:opacity-95 disabled:opacity-60 cursor-pointer"
          >
            {submitting
              ? isSignup
                ? "Creating account..."
                : "Signing in..."
              : isSignup
                ? "Create account"
                : "Sign in"}
          </button>
        </form>

        <p className="mt-6 text-center text-xs text-slate-400">
          {isSignup ? "Already have an account? " : "New to Krikbuzz Live? "}
          <Link to={alternatePath} className="font-semibold text-kb-blue-soft hover:text-white">
            {isSignup ? "Sign in" : "Create one"}
          </Link>
        </p>
      </section>
    </main>
  );
}
