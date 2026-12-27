# Phase 10.0 — Krikbuzz Live Platform Gap Analysis

**Audit Date:** 2026-12-23  
**Baseline:** Phases 01–09.5.3 (uncommitted working tree on `main` at `c458edb`; `0001`–`0006` applied on Supabase; `0007` drafted and **not applied**).  
**Connected External Provider:** CricketData.org Lifetime Free Tier (`100 hits/day`, `/cricScore` + `/matches` + quota-guarded `/match_scorecard` @ `10 hits/call`).

## 1. Capability Comparison Matrix

| Phase 10 Capability | Existing Status (End of 09.5.3) | Target in Phase 10 | Honest Free-Tier Data Availability |
| --- | --- | --- | --- |
| **10.1 Full Navigation** | Only Home, Explore, Leaderboard, Sign in/Join, Admin | Home, Live Scores, Schedule, Results, Series, Teams, Players, Rankings, Statistics, News, Videos, Ask Match AI + category & format filters | **Full UI + functional routes**; every link backed by a live API endpoint |
| **10.2 Live Scores** | `/` & `/explore` with `isVerifiedLive()`, `DATA STALE`, `STATUS UNVERIFIED` | Dedicated `/live`, `/schedule`, `/results` views with separate Live / Upcoming / Recent / Abandoned-Postponed sections, run rate/target where supplied | **Available** (run rate derived strictly when runs + overs supplied; target/RRR only when supplied) |
| **10.3 Full Match Centre** | 1-page `RealMatchCentrePage` (header + batting/bowling tables + BBB notice) | 8 tabs: Info, Live Score, Scorecard, Commentary, Squads, Overs, Match Statistics, Graphs | **Scorecard available** (when cached/fetched within quota); **BBB, wides/no-balls split, partnerships, squads** often absent on free tier → explicit honest unavailable notices |
| **10.4 Series Centre** | Tournament chips only | `/series` directory + `/series/:seriesId` with 7 tabs: Overview, Matches, Points Table, Squads, Statistics, News, Venues | **Matches, venues, overview derived from synced matches**; Points Table / Squads / News honestly flagged unavailable on free tier |
| **10.5 Search Engine** | Backend multi-token cached search across matches only | Global cached search across **matches, series, teams, and cached players** (`0` provider hits per keystroke) | **Available** (zero external quota per keystroke) |
| **10.6 Teams & Players** | None | `/teams`, `/teams/:teamId`, `/players`, `/players/:playerId` | **Teams derived from synced matches**; **Players derived strictly from already-cached scorecards** (never auto-fetching 10-hit scorecards; zero fictional career stats) |
| **10.7 Statistics & Rankings** | Prediction leaderboard only | `/statistics` (top runs, wickets, highest score, best bowling, SR, economy) & `/rankings` (team/player rankings) | **Synced-sample stats labeled explicitly as non-career**; **Official ICC/team/player rankings unavailable** on connected free tier → honest empty state |
| **10.8 News & Videos** | None | Dedicated `/news` and `/videos` experiences with attribution & publisher-link policy | **Unavailable** — no licensed news/video API configured; zero scraping or copying |
| **10.9 Multi-Provider Architecture** | Single `CricketDataProvider` protocol + `CricketDataOrgClient` | `ProviderRegistry` exposing capability matrix, provenance, conflict detection, identity mapping, health, quota | **Implemented** (architecture ready for future licensed providers; only CricketData.org connected) |
| **10.10 Persistent Data & Migration Runner** | `0007` drafted (not applied); `migrations.py:114` `psycopg2` `%` bug open | Fix `migrations.py` raw DBAPI execution; update `0007` draft with provenance/freshness columns; review rollback/RLS/FKs/indexes | **Code fixed & draft updated; NOT applied to live Supabase** |
| **10.11 Extended AI Features** | `POST /api/matches/{id}/ask` (demo match only) + async ball commentary | `POST /api/platform/ai/ask` grounded in real synced matches/series/cached scorecards (summaries, results, player explanations, stats) | **Available** (uses existing backend-only Gemini `gemini-3.5-flash-lite`; refuses to invent missing data) |
| **10.12 Design System** | Locked dark glassmorphism (`#08080D`, `#171021`, `#8B5CF6`, `#2563EB`, `#A5B4FC`) | Cohesive responsive cricket platform shell across desktop & `390px` mobile | **Preserved** (zero Cricbuzz logos/assets/artwork) |
| **10.13 Testing & Verification** | 130 backend + 19 frontend passing | Full unit, API, component, responsive, and browser verification | **Targeted in Phase 10.13** |

## 2. Verified Data Gaps on CricketData.org Free Tier (`100 hits/day`)

- **Ball-by-ball commentary:** Absent (`bbbEnabled=0` across checked payloads).
- **Squads & official Points Tables:** Not supplied in `/cricScore` or `/matches` free payloads.
- **Partnerships & bowler wide/no-ball splits:** Not supplied in tested free `match_scorecard` payloads.
- **Official career statistics & ICC rankings:** Not supplied on the connected free tier.
- **Licensed news articles & video highlights:** No news/video provider connected.
- **Provider update timestamp (`provider_updated_at`):** Omitted by CricketData.org v1; freshness tracks Krikbuzz fetch time (`last_provider_fetch_at`).
- **Format field inconsistencies:** Some `/cricScore` ODI rows return blank/unrecognized `matchType`, classified honestly as `OTHER`.
- **Quota economics:** `/cricScore` returns ~228 rows in `1` hit; uncached `/match_scorecard` consumes **`10` hits** (protected by quota guard + single-flight lock).
