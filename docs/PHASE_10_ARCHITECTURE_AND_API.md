# Phase 10 — Architecture, API Reference, Coverage & Migration Review

For the full capability matrix comparing Phase 09.5.3 to Phase 10, see [PHASE_10_PLATFORM_GAP_ANALYSIS.md](PHASE_10_PLATFORM_GAP_ANALYSIS.md).

## 1. Architecture Updates

```text
React + TypeScript (Original Krikbuzz Live Dark Glassmorphism UI)
  ├── / , /live , /schedule , /results , /explore
  ├── /cricket/:matchId          (8-tab Match Centre)
  ├── /series , /series/:id      (7-tab Series Centre)
  ├── /teams , /teams/:id        (Directory + synced-sample profile)
  ├── /players , /players/:id    (Derived strictly from cached scorecards)
  ├── /statistics , /rankings    (Sample stats + honest empty ICC rankings)
  ├── /news , /videos            (Honest licensed-feed empty states)
  ├── /ask-ai                    (Authenticated Gemini Q&A over cached real data)
  └── /matches/demo , /admin     (Strictly isolated DEMO / SIMULATOR & moderation)
              │
FastAPI Backend (backend/app/api/)
  ├── global_cricket.py   (/api/global/status, /matches, /matches/{id}, /matches/{id}/scorecard)
  └── platform.py         (/api/platform/capabilities, /series, /teams, /players,
                           /statistics, /rankings, /news, /videos, /search, /ai/ask)
              │
Provider-Independent Layer (backend/app/services/cricket_data/)
  ├── base.py             (Protocol, normalized models, error types)
  ├── status_validator.py (Strict LIVE/UPCOMING/COMPLETED/ABANDONED/POSTPONED/UNKNOWN rules)
  ├── registry.py         (ProviderRegistry, capability matrix, conflict detection, ID mapping)
  ├── normalizer.py       (/cricScore + /matches + /match_scorecard normalization & sanitization)
  ├── cache_service.py    (Redis TTL cache + bounded in-memory fallback + quota tracking)
  ├── sync_service.py     (Non-overlapping sync, freshness downgrade, quota guard, single-flight lock)
  └── platform_service.py (Read-only aggregations over cached real records — 0 extra API hits)
```

## 2. Phase 10 API Reference

| Endpoint | Auth | Purpose | Upstream Hits |
| --- | --- | --- | --- |
| `GET /api/platform/capabilities` | Public | Connected providers, capability flags, conflict log, coverage warning | `0` |
| `GET /api/platform/series` / `/{series_id}` | Public | Series list & 7-tab detail derived from synced matches | `0` |
| `GET /api/platform/teams` / `/{team_id}` | Public | Teams directory & profile (synced-sample scope note) | `0` |
| `GET /api/platform/players` / `/{player_id}` | Public | Players extracted strictly from already-cached scorecards | `0` |
| `GET /api/platform/statistics` | Public | Top runs/wickets/highest/best bowling from cached scorecards | `0` |
| `GET /api/platform/rankings` | Public | Honest unavailable response (`available: false`) | `0` |
| `GET /api/platform/news` | Public | Honest unavailable response (`available: false`) | `0` |
| `GET /api/platform/videos` | Public | Honest unavailable response (`available: false`) | `0` |
| `GET /api/platform/search` | Public | Unified multi-token search over cached matches, series, teams, players | `0` |
| `POST /api/platform/ai/ask` | Bearer JWT | Grounded Gemini Q&A over synced matches, series, and cached scorecards | `0` cricket hits (`1` Gemini call) |

## 3. Provider Coverage & Quota Report

- **Connected Provider:** CricketData.org (`https://api.cricapi.com/v1`), Lifetime Free Tier (`$0/mo`, `100 hits/day`).
- **Observed hit costs:**
  - `/cricScore` → `1` hit (`~228` live/upcoming/recent matches)
  - `/matches` → `1` hit (`25` fixtures w/ venues)
  - `/match_scorecard` → **`10` hits** per uncached call (protected by `CRICKET_SCORECARD_MIN_REMAINING_HITS=15` + per-`match_id` single-flight `asyncio.Lock`!)
- **Unsupported on free tier (honestly flagged):** Ball-by-ball commentary, over-by-over summaries, Manhattan/worm charts, partnerships, bowler wides/no-balls splits, official squads, points tables, ICC rankings, career player stats, licensed news, licensed videos.

## 4. Migration Runner Fix & Migration `0007` Review (NOT APPLIED)

- **Fixed bug in [migrations.py](../backend/app/db/migrations.py):** Added `_exec_raw_sql()` which executes multi-statement DDL through the raw `psycopg2` DBAPI cursor with **no** parameter dict when `dialect.name == "postgresql"`, preventing `TypeError: immutabledict is not a sequence` on `%` characters inside PL/pgSQL `RAISE EXCEPTION` (`0001_initial_schema.sql:242`). Unit-tested in `test_exec_raw_sql_uses_raw_dbapi_cursor_for_postgresql_percent_safety`.
- **Reviewed draft [0007_external_cricket_matches.sql](../database/migrations/0007_external_cricket_matches.sql) (NOT applied to live Supabase):**
  - Updated with `home_team_is_placeholder`, `away_team_is_placeholder`, `source_endpoint`, `last_provider_fetch_at`, `last_successful_sync_at`, `provider_updated_at`, `status_confidence`, `status_reason`, `raw_status_json`, and `CHECK (id <> 'demo')`.
  - Preserves `ENABLE ROW LEVEL SECURITY`, `REVOKE ALL` from `anon`/`authenticated`, `ON DELETE RESTRICT` FK on `external_match_scorecards`, `UNIQUE (provider, provider_match_id)`, `updated_at` triggers, idempotent `IF NOT EXISTS` guards, and manual rollback SQL comments.
  - **Awaiting explicit approval** before applying to Supabase.
