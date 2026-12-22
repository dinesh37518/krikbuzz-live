import { Link, useLocation, useNavigate } from "react-router-dom";
import { LogOut, Shield, Trophy, User as UserIcon } from "lucide-react";
import { useAuth } from "../context/AuthContext";

export function Navbar() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();

  const handleLogout = () => {
    logout();
    if (location.pathname.startsWith("/matches/") || location.pathname === "/admin") {
      navigate("/", { replace: true });
    }
  };

  return (
    <header className="sticky top-0 z-40 border-b border-kb-blue-soft/15 bg-kb-bg/75 backdrop-blur-xl">
      <div className="mx-auto flex h-16 w-full max-w-7xl items-center justify-between gap-4 px-4 sm:px-6">
        <Link
          to="/"
          className="group flex items-baseline gap-1.5 text-lg font-bold tracking-tight text-white focus:outline-none focus-visible:ring-2 focus-visible:ring-kb-purple rounded-md px-1"
        >
          <span>Krikbuzz</span>
          <span className="bg-gradient-to-r from-kb-purple via-kb-blue-soft to-kb-blue bg-clip-text text-transparent">
            Live
          </span>
          <span className="ml-2 hidden text-[11px] font-medium tracking-wide text-kb-blue-soft/75 sm:inline">
            Feel the Cricket. Live the Moment.
          </span>
        </Link>

        <nav className="flex items-center gap-2 sm:gap-3" aria-label="Primary navigation">
          <Link
            to="/leaderboard"
            className="inline-flex items-center gap-1.5 rounded-xl border border-transparent px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-kb-blue-soft/20 hover:bg-kb-surface/70 hover:text-white"
          >
            <Trophy className="h-3.5 w-3.5 text-kb-blue-soft" aria-hidden="true" />
            <span className="hidden sm:inline">Leaderboard</span>
          </Link>

          {user?.role === "admin" && (
            <Link
              to="/admin"
              className="inline-flex items-center gap-1.5 rounded-xl border border-kb-purple/35 bg-kb-purple/15 px-3 py-1.5 text-xs font-medium text-kb-blue-soft transition hover:bg-kb-purple/25 hover:text-white"
            >
              <Shield className="h-3.5 w-3.5" aria-hidden="true" />
              <span className="hidden sm:inline">Admin</span>
            </Link>
          )}

          {user ? (
            <div className="flex items-center gap-2">
              <span className="hidden items-center gap-1.5 rounded-xl border border-kb-blue-soft/15 bg-kb-surface/70 px-3 py-1.5 text-xs text-slate-200 md:inline-flex">
                <UserIcon className="h-3.5 w-3.5 text-kb-purple" aria-hidden="true" />
                {user.name}
              </span>
              <button
                type="button"
                onClick={handleLogout}
                className="inline-flex items-center gap-1.5 rounded-xl border border-kb-blue-soft/20 bg-kb-bg/70 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-rose-400/40 hover:text-white cursor-pointer"
              >
                <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
                <span className="hidden sm:inline">Sign out</span>
              </button>
            </div>
          ) : (
            <div className="flex items-center gap-2">
              <Link
                to="/login"
                className="rounded-xl border border-kb-blue-soft/20 bg-kb-surface/60 px-3 py-1.5 text-xs font-medium text-slate-100 transition hover:border-kb-purple/50 hover:text-white"
              >
                Sign in
              </Link>
              <Link
                to="/signup"
                className="rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue px-3.5 py-1.5 text-xs font-semibold text-white shadow-lg shadow-kb-purple/25 transition hover:opacity-95"
              >
                Join Live
              </Link>
            </div>
          )}
        </nav>
      </div>
    </header>
  );
}
