import { useState } from "react";
import { Link, NavLink, useLocation, useNavigate } from "react-router-dom";
import {
  BarChart3,
  Calendar,
  CheckCircle2,
  Globe2,
  Home,
  LogOut,
  Menu,
  Radio,
  Shield,
  Sparkles,
  Trophy,
  User as UserIcon,
  Users,
  X,
} from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { BrandLogo } from "./BrandLogo";

// Only genuinely supported, verified features appear in public navigation.
// Rankings, News, and Videos are intentionally hidden until licensed feeds are connected.
const PLATFORM_NAV_ITEMS = [
  { to: "/", label: "Home", icon: Home, end: true },
  { to: "/live", label: "Live Scores", icon: Radio, end: false },
  { to: "/schedule", label: "Schedule", icon: Calendar, end: false },
  { to: "/results", label: "Results", icon: CheckCircle2, end: false },
  { to: "/series", label: "Series", icon: Trophy, end: false },
  { to: "/teams", label: "Teams", icon: Users, end: false },
  { to: "/players", label: "Players", icon: UserIcon, end: false },
  { to: "/statistics", label: "Statistics", icon: BarChart3, end: false },
  { to: "/ask-ai", label: "Ask Match AI", icon: Sparkles, end: false },
  { to: "/explore", label: "Explore", icon: Globe2, end: false },
  { to: "/leaderboard", label: "Leaderboard", icon: Trophy, end: false },
] as const;

export function Navbar() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [mobileOpen, setMobileOpen] = useState(false);

  const handleLogout = () => {
    logout();
    setMobileOpen(false);
    if (location.pathname.startsWith("/matches/") || location.pathname === "/admin") {
      navigate("/", { replace: true });
    }
  };

  return (
    <header className="sticky top-0 z-40 border-b border-kb-blue-soft/15 bg-kb-bg/85 backdrop-blur-xl">
      <div className="mx-auto flex h-14 w-full max-w-7xl items-center justify-between gap-1.5 px-2.5 sm:gap-3 sm:px-6">
        <div className="flex min-w-0 items-center gap-1.5 sm:gap-2">
          <button
            type="button"
            aria-label={mobileOpen ? "Close menu" : "Open menu"}
            aria-expanded={mobileOpen}
            onClick={() => setMobileOpen((v) => !v)}
            className="inline-flex rounded-lg border border-kb-blue-soft/20 p-1.5 text-slate-200 hover:bg-kb-surface/70 md:hidden cursor-pointer"
          >
            {mobileOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
          </button>
          <Link
            to="/"
            className="group flex items-center gap-2.5 rounded-md px-1 focus:outline-none focus-visible:ring-2 focus-visible:ring-kb-purple"
          >
            <BrandLogo variant="mark" size="sm" showWordmark />
            <span className="hidden text-[11px] font-medium tracking-wide text-kb-blue-soft/75 lg:inline">
              Feel the Cricket. Live the Moment.
            </span>
          </Link>
        </div>

        <div className="flex shrink-0 items-center gap-1.5 sm:gap-2">
          {user?.role === "admin" && (
            <Link
              to="/admin"
              className="inline-flex items-center gap-1.5 rounded-xl border border-kb-purple/35 bg-kb-purple/15 px-2.5 py-1.5 text-xs font-medium text-kb-blue-soft transition hover:bg-kb-purple/25 hover:text-white"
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
                className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-xl border border-kb-blue-soft/20 bg-kb-bg/70 px-2.5 py-1.5 text-xs font-medium text-slate-200 transition hover:border-rose-400/40 hover:text-white cursor-pointer"
              >
                <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
                <span className="hidden sm:inline">Sign out</span>
              </button>
            </div>
          ) : (
            <div className="flex items-center gap-1 sm:gap-2">
              <Link
                to="/login"
                className="whitespace-nowrap rounded-xl border border-kb-blue-soft/20 bg-kb-surface/60 px-2 py-1.5 text-[11px] font-medium text-slate-100 transition hover:border-kb-purple/50 hover:text-white sm:px-3 sm:text-xs"
              >
                Sign in
              </Link>
              <Link
                to="/signup"
                className="whitespace-nowrap rounded-xl bg-gradient-to-r from-kb-purple to-kb-blue px-2.5 py-1.5 text-[11px] font-semibold text-white shadow-lg shadow-kb-purple/25 transition hover:opacity-95 sm:px-3.5 sm:text-xs"
              >
                Join Live
              </Link>
            </div>
          )}
        </div>
      </div>

      {/* Desktop cricket platform sub-navigation */}
      <nav
        aria-label="Primary cricket navigation"
        className="hidden border-t border-kb-blue-soft/10 bg-kb-bg/60 md:block"
      >
        <div className="mx-auto flex w-full max-w-7xl items-center gap-1 overflow-x-auto px-4 py-1.5 sm:px-6">
          {PLATFORM_NAV_ITEMS.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              className={({ isActive }) =>
                `inline-flex shrink-0 items-center gap-1.5 rounded-lg px-2.5 py-1 text-[11px] font-medium whitespace-nowrap transition ${
                  isActive
                    ? "bg-kb-purple/25 text-white border border-kb-purple/40"
                    : "border border-transparent text-slate-300 hover:bg-kb-surface/60 hover:text-white"
                }`
              }
            >
              <item.icon className="h-3 w-3 opacity-80" aria-hidden="true" />
              {item.label}
            </NavLink>
          ))}
        </div>
      </nav>

      {/* Mobile collapsible navigation drawer */}
      {mobileOpen && (
        <nav
          aria-label="Mobile cricket navigation"
          className="border-t border-kb-blue-soft/15 bg-kb-bg/95 px-4 py-3 md:hidden"
        >
          <div className="mb-3 flex items-center justify-between border-b border-kb-blue-soft/10 pb-2.5">
            <BrandLogo variant="mark" size="sm" showWordmark showTagline />
          </div>
          <div className="grid grid-cols-2 gap-1.5">
            {PLATFORM_NAV_ITEMS.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                onClick={() => setMobileOpen(false)}
                className={({ isActive }) =>
                  `inline-flex items-center gap-2 rounded-xl px-3 py-2 text-xs font-medium ${
                    isActive
                      ? "border border-kb-purple/40 bg-kb-purple/25 text-white"
                      : "border border-kb-blue-soft/10 bg-kb-surface/50 text-slate-200"
                  }`
                }
              >
                <item.icon className="h-3.5 w-3.5 text-kb-blue-soft" aria-hidden="true" />
                {item.label}
              </NavLink>
            ))}
          </div>
        </nav>
      )}
    </header>
  );
}
