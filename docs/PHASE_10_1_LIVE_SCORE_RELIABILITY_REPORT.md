# Phase 10.1 — Live Score Accuracy, Real-Time Refresh & Data Freshness Report

**Date:** 2026-12-23  
**Regression Case:** Big Bash League 2026-27 — `Adelaide Strikers vs Sydney Thunder` (`cricketdata:3d5b1a9a-e75e-4492-8950-cfe97cca0d08`)

---

## 1. Root Cause of the BBL Score Discrepancy

The score mapping, innings selection, batting-team assignment, match ID, and decimal-over parsing (`0.5`, `3.5`, `8.2`, `10`, `20`) were all verified **correct**. The discrepancy (`0/0 (0.5)` displayed while live play reached `~22/1 (3.5)`) was caused by **four concrete freshness/scheduling defects**:

1. **Fixed 30-minute upstream polling (`CRICKET_LIVE_SYNC_INTERVAL_SECONDS=1800`):** The backend fetched `/cricScore` once at `2026-12-23T10:10:28.961920Z` (`15:40:28 IST`, when Adelaide Strikers genuinely were `0/0 (0.5 ov)`) and scheduled the next fetch for `10:40:28Z` — leaving a **30-minute blind gap** during an active T20 chase.
2. **No frontend backend-cache polling:** `HomePage`, `LiveScoresPage`, and `RealMatchCentrePage` fetched the backend cache only once on mount.
3. **No `DELAYED` / `data_age_seconds` warning:** With `CRICKET_LIVE_STALE_SECONDS=2700` (45 min), a **19.3-minute-old** live score (`10:29:48Z` vs `10:10:28Z`) still reported `is_stale=false` and displayed a pulsing green `LIVE` badge without any age or delay warning.
4. **No regressive-snapshot guard or manual/diagnostic endpoints:** Nothing prevented an out-of-order older snapshot (`0/0 (0.5)`) from replacing a newer score (`55/3 (8.2)`), and there was no internal observability endpoint or rate-limited manual refresh control.

**Direct Provider Verification:** At `2026-12-23T10:54:13Z`, a single `/cricScore` request (`1` hit) confirmed CricketData.org returned current data (`Adelaide Strikers 55/3 (8.2)` chasing `Sydney Thunder 133/9 (20)`, `"need 79 runs in 70 balls"`).

---

## 2. Files Created & Modified

- **Created:**
  - `frontend/src/hooks/useAutoRefresh.ts`
  - `backend/tests/test_live_reliability.py`
  - `frontend/tests/LiveReliability.test.tsx`
  - `docs/PHASE_10_1_LIVE_SCORE_RELIABILITY_REPORT.md`
- **Modified:**
  - Backend: `backend/app/core/config.py`, `backend/.env.example`, `backend/app/services/cricket_data/status_validator.py`, `backend/app/services/cricket_data/base.py`, `backend/app/schemas/cricket_data.py`, `backend/app/services/cricket_data/sync_service.py`, `backend/app/api/global_cricket.py`
  - Frontend: `frontend/src/types/api.ts`, `frontend/src/services/api.ts`, `frontend/src/components/GlobalMatchCard.tsx`, `frontend/src/pages/HomePage.tsx`, `frontend/src/pages/LiveScoresPage.tsx`, `frontend/src/pages/RealMatchCentrePage.tsx`

---

## 3. Provider Refresh Architecture (Client Separated From Provider)

- **Central Backend Scheduler (`CricketDataSyncService`):** Single shared asyncio loop polling **`/cricScore`** (`1` hit for all live/upcoming/recent matches simultaneously; **never** calls 10-hit `match_scorecard` during ordinary refreshes). Uses `_sync_lock` so concurrent requests never duplicate upstream calls.
- **Rate-Limited Manual Refresh (`POST /api/global/refresh`):** Shares `_sync_lock`, enforces `CRICKET_MANUAL_REFRESH_COOLDOWN_SECONDS=120` and daily reserve protection (`<= 5` hits remaining pauses).
- **Observability Endpoint (`GET /api/global/diagnostics`):** Reports connectivity, `scheduler_state`, `last_successful_fetch_at`, `last_attempted_fetch_at`, `next_scheduled_refresh_at`, `current_refresh_interval_seconds`, `live_match_count`, `stale_match_count`, `cache_age_seconds`, `hits_today`/`hits_limit`/`hits_remaining`, manual cooldown, and sanitized `recent_errors` (zero secrets/URLs).
- **Regressive Snapshot Guard (`is_regressive_live_snapshot`):** Converts decimal overs accurately via `overs_to_balls()` (`3.5` = `23` balls, `8.2` = `50` balls) and rejects older/empty live payloads so valid scores never revert to `0/0` or `[]`.
- **Independent Frontend Cache Polling (`useAutoRefresh`):** Polls backend cache only (`60s` when live matches exist, `300s` otherwise), pauses when `document.hidden` is true, prevents overlapping in-flight requests, cleans up on unmount, and **retains last valid scores** with a non-destructive retry notice if a silent refresh fails.

---

## 4. Adaptive Refresh Intervals & Quota Math (`100 hits/day` Free Tier)

| Condition | Interval / Policy |
| --- | --- |
| `0` live matches (idle) | `1800s` (30 min) via `CRICKET_LIVE_SYNC_INTERVAL_SECONDS` |
| `1+` live matches & remaining `>= 25` | **`300s` (5 min)** via `CRICKET_LIVE_REFRESH_INTERVAL_SECONDS` |
| `1+` live matches & remaining `< 25` | `900s` (15 min) via `CRICKET_LIVE_LOW_QUOTA_INTERVAL_SECONDS` |
| `1+` live matches & remaining `< 15` | `1800s` (30 min) via `CRICKET_LIVE_CRITICAL_QUOTA_INTERVAL_SECONDS` |
| Remaining `<= 5` hits | **Paused** (`scheduler_state="paused_quota"`) |
| Consecutive errors / timeout / `429` | Exponential backoff (`2^n`, capped at `3600s`) / `Retry-After` cooldown |
| Fixture sync (`/matches`) | `21600s` (6 hr = `4 hits/day`) |
| Scorecard fetch (`/match_scorecard`) | On-demand only, single-flight locked, blocked when remaining `< 15` (`10 hits/call`) |

**Realistic free-tier budget example:** 4 hours of live cricket (`48` hits @ 5 min) + 20 idle hours (`40` hits @ 30 min) + fixtures (`4` hits) = `92 hits/day` (adaptive throttling stretches automatically below `25` and `15` remaining). Sub-second or 5-second upstream polling (`17,280 hits/day`) is **not** possible on a `100 hits/day` free plan.

---

## 5. Timestamp & Freshness Behavior

- `last_provider_fetch_at`: UTC timestamp when Krikbuzz fetched the provider (displayed as local relative age, e.g. `Fetched 1m ago`).
- `provider_updated_at`: `null` (CricketData.org v1 does not supply one). UI explicitly displays `provider time N/A` / `Provider update timestamp unavailable on this free-tier feed (distinct from backend fetch time)`.
- `last_successful_sync_at`: last healthy sync completion time.
- `data_age_seconds`: dynamic server-computed age in seconds.
- `freshness_status`:
  - `FRESH` (`<= 360s` for live; completed/abandoned historical matches) → pulsing green `LIVE`
  - `DELAYED` (`361s–900s` for live) → amber `LIVE · DELAYED` + `"Delayed feed — score may lag live play."`
  - `STALE` (`> 900s` for live) → downgraded to `unknown` / `DATA STALE` + `"Score may be outdated — awaiting fresh provider sync."`
  - `UNKNOWN` (missing fetch timestamp)

---

## 6. Before-and-After Live Score Comparison (BBL — 23 Dec 2026)

| Timestamp (UTC) | Source | Adelaide Strikers | Sydney Thunder | Status Text | Freshness | Quota |
| --- | --- | --- | --- | --- | --- | --- |
| `10:10:28Z` | Krikbuzz cache (before Phase 10.1) | `0/0 (0.5)` | `133/9 (20)` | `"Adelaide Strikers need 134 runs"` | *(none; 19m old at `10:29Z`, still showed pulsing `LIVE`)* | `58/100` |
| `10:54:13Z` | Raw CricketData `/cricScore` probe | `55/3 (8.2)` | `133/9 (20)` | `"Adelaide Strikers need 79 runs in 70 balls"` | Direct fetch | `59/100` |
| `10:58:09Z` | Krikbuzz backend API + cache (`PID 33044`) | **`68/3 (10)`** | **`133/9 (20)`** | **`"Adelaide Strikers need 66 runs in 60 balls"`** | **`FRESH` (`15s`)** | **`61/100`** |
| `~11:00Z` | Live browser `/live` desktop & mobile | **`68/3(10)`** | **`133/9(20)`** | **`"Adelaide Strikers need 66 runs in 60 balls"`** | **`"Fetched 1m ago · provider time N/A"`** | **`61/100`** |
| Independent ref | Search sources (`tapmad.com`, `cricketworld.com`, `vavel.com`) | *(Chase in progress)* | **`133/9 (20)`** | *(Matches Thunder innings exactly)* | External ref | `—` |

*Note: Phase 10.1 consumed **`+3` hits total** (`58 → 61 / 100`, **`39` hits remaining today**): `+1` diagnostic raw probe + `+2` clean backend restart sync (`/matches` + `/cricScore`). Browser verification consumed `0` hits.*

---

## 7. Automated Test Results

- **Backend `pytest -v`:** **138 passed, 1 warning in 8.78s** (includes new `test_live_reliability.py`).
- **Frontend `npx tsc --noEmit`:** **PASS**
- **Frontend `npm run build`:** **PASS** (`415.68 kB` / gzip `114.85 kB`)
- **Frontend `npm test -- --run`:** **25 passed (6 files)** (includes new `LiveReliability.test.tsx`).

---

## 8. Browser Verification Results

- **`/live` desktop (`1280x800`):** PASS — `Adelaide Strikers 68/3(10)` vs `Sydney Thunder 133/9(20)`, `"Fetched 1m ago · provider time N/A"`, `healthy · 61/100 hits`, zero console errors, zero failed HTTP requests.
- **`/` mobile (`390x844`):** PASS — `Join Live` fits cleanly inside viewport with **no clipping** and zero horizontal overflow (`[≡] Krikbuzz Live   [Sign in] [Join Live]`).
- **`/live` mobile (`390x844`):** PASS — zero horizontal overflow, clean live card layout.

---

## 9. Remaining Limitations

- **Not sub-second real-time:** Free CricketData.org (`100 hits/day`, ~30s–few min provider lag, no `provider_updated_at`, no ball-by-ball) cannot match commercial sub-second ball-by-ball feeds (e.g., Google/Cricbuzz live sockets).
- **In-memory persistence:** Migration `0007` remains unapplied (`persistence_mode="memory"`).
- **Minor desktop polish:** `Explore` and `Leaderboard` appear in both the top utility bar and the desktop secondary cricket sub-bar.
- **Pre-existing backlog:** Upstash Redis credential rotation remains pending before setting `REDIS_URL`.

---

## 10. Safety & Isolation Confirmation

- Production Supabase database: **Untouched** (`0007` NOT applied).
- Demo simulator: **Disabled** (`SIMULATOR_ENABLED=false`).
- `backend/.env` & credentials: **Untouched and never exposed** (Git-ignored).
- Git staging / commits / pushes / deployment: **None performed**.
