# Krikbuzz Live — Phase 10.2 Platform Data Integrity & Persistence Readiness Report

**Date:** 2026-12-23  
**Branch:** `main` (HEAD `c458edb95a9d2cd6646a2667d27e2e2d5809324`, all Phase 09.1–10.2 changes uncommitted)  
**Active Persistence Mode:** **`memory`** *(Migration `0007` is drafted and verified on disposable local PostgreSQL 17.12, NOT applied to production Supabase.)*  
**Demo Simulator:** `SIMULATOR_ENABLED=false`  

---

## 1. Migration 0007 Audit Findings

Inspected `database/migrations/0007_external_cricket_matches.sql` and `backend/app/db/migrations.py`:

- **Tables isolated from demo/simulator schema:** Creates `public.external_matches`, `public.external_match_scorecards`, and `public.cricket_sync_state`. Does not alter or reference `public.matches` or `demo`.
- **Canonical ID & duplicate protection:**
  - `CONSTRAINT uq_external_matches_provider_id UNIQUE (provider, provider_match_id)`
  - `CONSTRAINT chk_external_matches_not_demo CHECK (id <> 'demo')`
  - Added `CONSTRAINT chk_external_matches_canonical_id CHECK (id = provider || ':' || provider_match_id)`
- **Foreign keys & delete behavior:** `external_match_scorecards.match_id` references `public.external_matches(id) ON DELETE RESTRICT`, protecting historical scorecards from accidental cascading deletes.
- **Indexes:**
  - `idx_external_matches_status_sched` on `(match_status, scheduled_at ASC)`
  - `idx_external_matches_format_category` on `(match_format, category, is_womens)`
  - `idx_external_matches_tournament` partial index where `tournament_name IS NOT NULL`
  - Added partial lowercase lookup indexes `idx_external_matches_home_team_lower` and `idx_external_matches_away_team_lower` (excluding placeholders).
- **Scheduler/freshness metadata:** Added `last_attempted_fetch_at`, `next_live_refresh_at`, and CHECK-constrained `scheduler_state` (`'running'`, `'idle'`, `'stopped'`, `'paused_quota'`, `'backing_off'`) on `public.cricket_sync_state`, plus `last_provider_fetch_at`, `last_successful_sync_at`, and `provider_updated_at` on `public.external_matches`.
- **RLS & privileges:** Row Level Security enabled on all 3 tables; `REVOKE ALL` executed for `anon` and `authenticated` when those roles exist.
- **Triggers:** Reuses `public.set_updated_at()` from migration `0001` cleanly with idempotent `pg_trigger` checks.
- **Rollback considerations:** Header documents manual emergency rollback order (`external_match_scorecards` → `external_matches` → `cricket_sync_state`).
- **Runner improvements (`backend/app/db/migrations.py`):**
  - Preserves `_exec_raw_sql()` raw DBAPI cursor execution so literal `%` inside PL/pgSQL `RAISE EXCEPTION` never triggers `psycopg2` placeholder interpolation errors.
  - Added session-level `pg_advisory_lock(72491021)` / `pg_advisory_unlock(72491021)` using `isolation_level="AUTOCOMMIT"` to serialize concurrent migration runs without holding an `idle in transaction` snapshot.
  - **Bug found & fixed during disposable PG testing:** Raw `cursor.execute()` raises DBAPI errors (e.g., `psycopg2.errors.DivisionByZero`) that are not subclasses of `SQLAlchemyError`. Added `_db_error_types(engine)` so migration/seed failures wrap cleanly into `MigrationError` while still rolling back atomically.

---

## 2. Disposable PostgreSQL Verification Results

Verified against a temporary local Docker container (`postgres:17-alpine`, **PostgreSQL 17.12**, `127.0.0.1:55432`) with pre-created `anon` and `authenticated` `NOLOGIN` roles. Zero connections were made to production Supabase (`vegqbdphhxnnzbdcwagn`). Container `kb-p102-pg-verify` was removed immediately in a `finally` block.

| # | Scenario | Result | Evidence |
|---|----------|--------|----------|
| 1 | Fresh migration sequence `0001`–`0007` | **PASS** | Applied all 7 migrations in order (`0001_initial_schema` … `0007_external_cricket_matches`). |
| 2 | Repeated migration execution | **PASS** | Second `apply_migrations()` returned `[]` (idempotent). |
| 3 | Manual rollback SQL + re-apply `0007` | **PASS** | Dropped the 3 `0007` tables, removed `0007` history row, re-applied cleanly (`['0007_external_cricket_matches']`). |
| 4 | Concurrent migration protection | **PASS** | 2 parallel threads serialized via `pg_advisory_lock(72491021)` against a `pg_sleep(0.4)` test migration → outcomes `[0, 1]`, zero errors. |
| 5 | Migration failure rollback | **PASS** | Failing `1/0` migration wrapped cleanly as `MigrationError` (after `_db_error_types` fix); temp table did not exist and version was not recorded. |
| 6 | `%` inside PL/pgSQL functions | **PASS** | Both a custom `RAISE EXCEPTION 'Invalid pct value % (100%% limit)'` migration and `0001`'s `enforce_monotonic_ball_sequence()` trigger (`ERRCODE '23514'`) executed properly. |
| 7 | External match insert, update & reload | **PASS** | `upsert_external_matches()` inserted `55/3 (8.2)`, updated to `90/3 (12.1)`, ignored empty `scores=()`, promoted to `completed` (`134`), refused stale `live` replay (preserving `completed`, `134`, and `status_text='Completed'`), and left `public.matches` untouched (`0` `demo` rows). |
| 8 | Duplicate provider match & constraints | **PASS** | Duplicate PK blocked, `id='demo'` blocked by `chk_external_matches_not_demo`, mismatched `id` blocked by `chk_external_matches_canonical_id`, `uq_external_matches_provider_id` verified in `pg_constraint`, and adapter skipped `demo` + mismatched IDs. |
| 9 | FK consistency & `cricket_sync_state` | **PASS** | `upsert_external_scorecard()` succeeded; deleting parent match failed with `IntegrityError` (`ON DELETE RESTRICT`); orphan scorecard rejected; invalid `scheduler_state='bogus'` rejected. |
| 10 | RLS, role revokes & indexes | **PASS** | `pg_tables.rowsecurity = true` on all 3 tables; `SELECT`/`INSERT`/`UPDATE`/`DELETE` revoked from `anon` and `authenticated`; all 5 expected `external_matches` indexes present. |

---

## 3. Persistence Readiness and Active Mode

- **Ready code (`backend/app/services/cricket_data/persistence.py`):**
  - Implements `upsert_external_matches()`, `load_external_matches()`, `upsert_external_scorecard()`, and `save_sync_state()` strictly against the `0007` schema.
  - Preserves provider provenance (`provider`, `provider_match_id`, `source_endpoint`, `last_provider_fetch_at`, `last_successful_sync_at`, `provider_updated_at`).
  - Protects historical/terminal matches and prevents empty score payloads from erasing stored scores.
  - **Bug found & fixed during disposable PG testing:** Hardened `ON CONFLICT (id) DO UPDATE` so stale non-terminal replays against `completed`/`abandoned` rows cannot overwrite `scores_json`, `status_text`, `source_endpoint`, `status_confidence`, `status_reason`, or `raw_status_json`.
  - Restart recovery (`load_external_matches()`) verified on disposable PostgreSQL 17.12.
- **Active runtime mode:** **`persistence_mode = "memory"`** — runtime remains intentionally in safe in-memory mode because migration `0007` has **not** been approved for or applied to production Supabase. Do **not** claim production persistence is enabled.

---

## 4. Pagination Improvements

- Raised `GET /api/global/matches` `page_size` maximum from `100` to `200` (`backend/app/api/global_cricket.py`), preserving deterministic sorting with `m.id` tiebreaker in `sync_service.query_matches()`.
- Updated `frontend/src/pages/LiveScoresPage.tsx` to:
  - Request `page_size=200` with explicit `page`, `Previous`/`Next` controls, and `Showing X–Y of Z matches` counters.
  - Scope `/schedule` to `status=upcoming` and `/results` to `status=recent` so unrelated statuses never crowd out fixtures or older results.
  - Persist `category`, `format`, and `page` in URL search params and reset `page=1` whenever mode or filters change.
  - Hide empty `Abandoned / Postponed` sections when count is `0` (and hide empty secondary sections on `/live`).
- Updated `frontend/src/pages/MatchExplorerPage.tsx` to sync `page` in URL search params and reset `page=1` when clearing the tournament filter.
- **Live zero-provider-call verification:**
  - `status=recent`: `total=124`, `page=1` returned `124` (later `125` once BBL finished), `page=2` returned `0`, `overlap=0`. Older Dec 15 matches are now visible.
  - All matches: `total=216`, `page=1` returned `200`, `page=2` returned `16`, `overlap=0` (`200 + 16 = 216`).
  - Zero extra upstream CricketData.org requests made for pagination.

---

## 5. Series Grouping Corrections

- Expanded `_MATCH_PREFIX_RE` and added `normalize_series_name()` in `backend/app/services/cricket_data/normalizer.py` to strip knockout stage prefixes including parenthetical qualifiers (e.g., `"1st Quarter-Final (A1 v C2), "`, `"1st Semi Final Winner of (Q1 v Q4), "`, `"3rd Place Play-off, "`) and trailing `(Group X)` / `(Pool X)` suffixes while preserving distinct tournament divisions (`Elite 2026-27` vs `Plate 2026`).
- Switched `_canonical_series_name()` in `backend/app/services/cricket_data/platform_service.py` to use `normalize_series_name()`.
- Preserved `clean_tournament_name()` group labels (`(Group A)`) on individual match records.
- **Live verification (`GET /api/platform/series?q=Vijay+Hazare` & browser `/series`):**
  - **`Vijay Hazare Trophy Elite 2026-27`**: **1 unified card**, **`87` matches** (`55` upcoming, `32` completed) — all 6 knockout entries collapsed cleanly.
  - **`Vijay Hazare Trophy Plate 2026`**: kept strictly separate (**`9` matches**, `3` upcoming, `6` completed).
  - Total clean series cards rendered on `/series`: **23**.
  - Points tables, squads, and news remain honestly marked unavailable on the free provider tier.

---

## 6. Team and Player Identity Audit

- **Teams (`list_teams` / `get_team_profile`):**
  - Keyed strictly by normalized full name slug (`make_slug(team.name)`), **never** by `short_name` — verified real collision: **`CAN`** belongs to both **`Canada`** (`2` matches) and **`Canterbury`** (`2` matches), and both remain cleanly separated on `/teams` and via `/api/platform/teams?q=Can`.
  - Explicitly rejects placeholders via `team.is_placeholder or is_placeholder_team_name(team.name)` (`0` placeholder leaks).
  - Preserves provider provenance (`provider`, `attribution`) and explicitly labels counts as synced-record scoped, not official career stats.
- **Players (`_collect_players` / `get_team_profile` / `_compute_stats_from_scorecards`):**
  - Added `_is_valid_player_name()` blocking empty strings, placeholders (`TBD`, `TBC`, `TBA`, `Unknown`, `N/A`), scorecard summary rows (`Extras`, `Total`, `Did not bat`, `Yet to bat`, `Fall of wickets`, `Byes`, `Leg byes`, `Wides`, `No balls`), and `sub (...)` / `substitute` entries.
  - All derived player stats explicitly retain `"NOT official career statistics"` scope disclaimers.

---

## 7. Timestamp Consistency Findings

- **Future clock-skew guard (`backend/app/services/cricket_data/status_validator.py`):** Previously `age_seconds = max(0, int((ref_now - fetched).total_seconds()))` would mask a future timestamp (e.g., `+10m` clock skew) as `0s` `FRESH`. Added guard: if `fetched > ref_now + timedelta(seconds=60)`, `compute_freshness()` returns `(None, "UNKNOWN", True)` so live status is demoted safely instead of masquerading as fresh.
  - Proof: Two pre-existing tests in `backend/tests/test_global_cricket.py` had a hardcoded `2026-12-23T15:00:00Z` fixture timestamp (future relative to `11:13Z`), which our new guard immediately caught and rejected; updated fixture to `datetime.now(timezone.utc)`.
- **Provider timestamp honesty:** `provider_updated_at` stays `null` (never invented), and frontend cards render `"Fetched Xm ago · provider time N/A"`.
- **UTC consistency & BBL Sydney Thunder vs Adelaide Strikers live progression (23 Dec 2026):**

| UTC Fetch Time | Status | Adelaide Strikers | Sydney Thunder | `provider_updated_at` | Freshness |
|----------------|--------|-------------------|----------------|-----------------------|-----------|
| `10:10:28Z` *(Phase 10.1 bug baseline)* | `live` (frozen) | `0/0 (0.5)` | — | `null` | `STALE` (fixed in 10.1) |
| `10:54:13Z` | `live` | `55/3 (8.2)` | `133/9 (20)` | `null` | `FRESH` |
| `10:58:09Z` | `live` | `68/3 (10)` | `133/9 (20)` | `null` | `FRESH` |
| `11:03:15Z` | `live` | `90/3 (12.1)` | `133/9 (20)` | `null` | `FRESH` (`127s`) |
| `11:13:23Z` | `live` | `103/3 (14.1)` | `133/9 (20)` | `null` | `FRESH` (`35s`) |
| `11:25:55Z` | `live` | `131/4 (17)` | `133/9 (20)` | `null` | `FRESH` (`25s`) |
| `11:36:03Z` *(auto-completed)* | **`completed`** | **`135/6 (17.4)`** | **`133/9 (20)`** | **`null`** | **`FRESH`** (`"Adelaide Strikers won by 4 wkts"`) |

`last_attempted_fetch_at` (`11:36:01.022984Z`), `last_provider_fetch_at` (`11:36:03.188258Z`), and `last_successful_sync_at` (`11:36:03.194853Z`) align monotonically in UTC.

---

## 8. Backend and Frontend Test Results

| Suite | Command | Result |
|-------|---------|--------|
| Backend pytest (incl. new `test_phase102_integrity.py`) | `pytest -v` | **`144 passed, 1 warning in 8.79s`** |
| Frontend TypeScript | `npx tsc --noEmit` | **PASS** (0 errors) |
| Frontend production build | `npm run build` | **PASS** (`dist/assets/index-62vS2agi.js`, `416.26 kB` / gzip `115.20 kB`) |
| Frontend Vitest (incl. new `Phase102Integrity.test.tsx`) | `npm test -- --run` | **`7 passed (7)`, `29 passed (29)`** |

Pre-existing non-blocking warnings remain: `StarletteDeprecationWarning` (`httpx` with `TestClient`) and React `act(...)` warnings inside `MatchCentre.test.tsx`.

---

## 9. Desktop & Mobile Verification

Verified via live browser against `http://localhost:5173` and `http://127.0.0.1:8000` (`SIMULATOR_ENABLED=false`, **0** `/cricket/cricketdata:...` scorecard clicks, **0** manual refreshes, **0** form submissions):

- **Header deduplication (`Navbar.tsx`):** Removed duplicate desktop `Explore` and `Leaderboard` links from the top utility bar; all 14 unique links live cleanly in the desktop sub-nav (`Primary cricket navigation`) and mobile drawer.
- **Desktop routes:**
  - `/live`: Live badge, score, and `"Fetched 2m ago · provider time N/A"` intact; empty `Abandoned / Postponed` hidden.
  - `/schedule`: `Showing 1–89 of 89 matches`, confirmed fixtures ahead of TBD placeholders, normalized Vijay Hazare series labels, empty `Abandoned / Postponed` hidden.
  - `/results`: `Showing 1–124 of 124 matches` → `Showing 1–125 of 125 matches` (after BBL finished), older Dec 15 matches visible, `ABANDONED / POSTPONED (1)` showing real Aus-W vs SL-W abandoned match.
  - `/series` & `/series/vijay-hazare-trophy-elite-2026-27`: 23 clean series cards; Elite = `87` matches unified, Plate = `9` matches separate.
  - `/`, `/explore`, `/teams` (`Canada` and `Canterbury` separate on `"Can"`), `/players`, `/rankings`, `/statistics`, `/news`, `/videos`, `/ask-ai`, `/leaderboard`, `/matches/demo` (signed-out redirect to `/login?redirect=%2Fmatches%2Fdemo`): all render cleanly with honest empty/unavailable notices.
- **Mobile (`390x844`, reset to desktop afterward):** `/`, `/live`, `/series`, `/results` visually verified with zero horizontal overflow, unclipped `Join Live` button, and clean 2-column hamburger drawer showing all 14 links. *(Note: `evaluate_script` is blocked by user policy, so overflow was verified visually via screenshots.)*
- **Console & network:** **0 console errors** and **0 HTTP 4xx/5xx failures** across all visited routes (only non-error DevTools form `id`/`name` hints on `/login` and dev StrictMode aborted requests on immediate retry).

---

## 10. Provider Quota Usage

- Start of Phase 10.2: `62/100` hits (`38` remaining).
- Backend restart to load Phase 10.2 code (`sync_fixtures` + `sync_live`): `+2` hits (`64/100` → `66/100`).
- Scheduled 5-minute adaptive live refreshes while BBL & 2nd live match were active (no manual refreshes, **0** scorecard calls): `+4` hits.
- **Final observed quota (`11:36:03Z`):** **`70/100` hits used (`30` remaining)**.
- `recent_errors`: `[]`.

---

## 11. Outstanding Blockers and Approvals

1. **Migration `0007` production approval:** `database/migrations/0007_external_cricket_matches.sql` is tested and ready on PostgreSQL 17.12, but **requires explicit user approval** before applying to production Supabase (`vegqbdphhxnnzbdcwagn`) and switching `persistence_mode` from `"memory"` to `"database"` (wiring `persistence.py` into `sync_service.py` startup/upsert).
2. **Upstash Redis credential rotation:** `REDIS_URL` remains unset until a newly rotated credential is configured locally/on Render (never reuse the previously exposed credential).
3. **Free-tier provider limitations (honest product limits):** CricketData.org free tier (`100 hits/day`) does not supply `provider_updated_at`, ball-by-ball commentary, squads, points tables, ICC rankings, career statistics, or licensed news/videos, and uncached `/match_scorecard` costs `10` hits.
4. **Git publication & deployment:** Zero files staged, committed, pushed, or deployed; `backend/.env` and `frontend/.env` remain ignored and untracked. Awaiting explicit user approval before committing or deploying.
