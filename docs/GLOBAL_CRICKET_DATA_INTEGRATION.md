# Global Real Cricket Data Integration (Phase 09.5)

This document describes the free-tier global cricket data integration added in Phase 09.5.  
For provider evaluation and selection rationale, see [GLOBAL_CRICKET_DATA_PROVIDER_RESEARCH.md](GLOBAL_CRICKET_DATA_PROVIDER_RESEARCH.md).

## 1. Selected Provider & Free-Tier Constraints

- **Provider:** CricketData.org (formerly CricAPI) — `https://api.cricapi.com/v1`
- **Plan:** Lifetime Free Tier (`$0/month`, no credit card)
- **Quota:** `100 hits / day` (reported dynamically by `info.hitsToday` and `info.hitsLimit`)
- **Latency:** ~30 seconds with a registered free key (**not** a sub-second WebSocket stream)
- **Attribution:** `"Data powered by CricketData.org"` (displayed on global cricket pages and footers)
- **Data honesty:** Missing scores, tosses, venues, partnerships, logos, and free-tier ball-by-ball commentary remain `null` / unavailable rather than being fabricated.

## 2. Backend Adapter Architecture

All external cricket logic lives under `backend/app/services/cricket_data/` behind a provider-independent protocol so another provider can be plugged in without rewriting frontend components:

| Module | Responsibility |
| --- | --- |
| `base.py` | `CricketDataProvider` protocol, normalized dataclasses (`ExternalMatch`, `ExternalMatchScorecard`, `ProviderStatusSnapshot`), and sanitized error hierarchy (`auth_error`, `rate_limited`, `timeout`, `unavailable`). |
| `provider_client.py` | Async `CricketDataOrgClient` using `httpx`, bounded retries with exponential backoff on timeouts/5xx/transport errors, HTTP `429` + `Retry-After` handling, HTTP `200 status="failure"` parsing, and strict secret masking. |
| `normalizer.py` | Strips echoed top-level `"apikey"` immediately on parse, strips HTML/control chars, accepts only `https://` team logo URLs, normalizes timestamps to UTC, classifies format/category/women's matches, and derives match status honestly. |
| `cache_service.py` | TTL cache and rate-limit cooldown gate backed by Upstash Redis when connected, with bounded in-memory LRU/expiry fallback (`<= 256` entries). |
| `sync_service.py` | `CricketDataSyncService` coordinating `asyncio.Lock` non-overlapping background sync, idempotent upsert by stable provider ID (`cricketdata:<id>`), strict isolation from `match_id='demo'`, filtering/pagination, and cached scorecard retrieval. |

## 3. Security Rules

- `CRICKET_DATA_API_KEY` is **backend-only** (never in frontend `VITE_*` variables or bundles).
- CricketData.org v1 echoes `"apikey"` in JSON responses; `strip_sensitive_envelope()` removes it immediately before normalization, logging, or caching.
- Logs record only endpoint name, attempt number, HTTP status, and error category — never request URLs, query parameters, or API keys.
- Team logos are rendered only when `logo_url` starts with `https://`; otherwise a short-name badge is rendered.

## 4. Quota-Safe Sync Schedule (Staying Under 100 Hits/Day)

| Operation | Default Setting | Interval / TTL | Daily Budget Estimate |
| --- | --- | --- | --- |
| Startup sync | `cricket_sync_enabled=true` | 1 fixture + 1 live fetch | 2 hits per startup |
| Live matches (`currentMatches`) | `CRICKET_LIVE_SYNC_INTERVAL_SECONDS=1800` | 30 min | 48 hits / day |
| Fixtures (`matches`) | `CRICKET_FIXTURE_SYNC_INTERVAL_SECONDS=21600` | 6 hr | 4 hits / day |
| Completed refresh reference | `CRICKET_COMPLETED_SYNC_INTERVAL_SECONDS=3600` | 60 min (reserved) | Shares cache headroom |
| Scorecards (`match_scorecard`) | On demand | 10 min TTL (live) / 24 hr TTL (completed) | ~48 hits / day headroom |

When `hitsToday >= hitsLimit` or HTTP `429` is returned, polling pauses for the `Retry-After` interval (default 1 hour) and serves the cached snapshot with status `"rate_limited"`.

## 5. API Endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /api/global/status` | Sanitized provider status, configuration flag, quota telemetry, attribution, and `persistence_mode` (`"memory"` until migration `0007` is applied). |
| `GET /api/global/matches` | Filters: `status`, `category` (`international`, `domestic`, `franchise`, `women`), `format`, `country`, `tournament`, `date` (`YYYY-MM-DD`), `q`, `page`, `page_size`. |
| `GET /api/global/matches/{match_id}` | Normalized match metadata (`404` if not in synced cache). |
| `GET /api/matches/{match_id}/scorecard` | Unified scorecard: routes non-colon IDs (e.g. `demo`) to PostgreSQL (`source="simulator"`, `is_demo=true`), and `cricketdata:<id>` to provider cache (`source="provider"`, `is_demo=false`, `503` when provider unconfigured/unavailable). |
| `GET /api/matches` | Unchanged backward-compatible array of internal PostgreSQL matches (strictly separated from global provider matches). |

## 6. Environment Variables (`backend/.env`)

```env
CRICKET_DATA_API_KEY=
CRICKET_DATA_PROVIDER=cricketdata
CRICKET_DATA_BASE_URL=https://api.cricapi.com/v1
CRICKET_DATA_TIMEOUT_SECONDS=10
CRICKET_SYNC_ENABLED=true
CRICKET_LIVE_SYNC_INTERVAL_SECONDS=1800
CRICKET_FIXTURE_SYNC_INTERVAL_SECONDS=21600
CRICKET_COMPLETED_SYNC_INTERVAL_SECONDS=3600
```

Leave `CRICKET_DATA_API_KEY` blank to run honestly in `not_configured` mode with the `DEMO / SIMULATOR` match remaining fully operational.

## 7. Database Migration `0007` Status (DRAFT — Not Applied)

- Draft file: `database/migrations/0007_external_cricket_matches.sql`
- Tables: `public.external_matches`, `public.external_match_scorecards`, `public.cricket_sync_state` (with RLS enabled, client role revokes, `updated_at` triggers, and indexes).
- **Status:** Intentionally **NOT applied** to live Supabase during Phase 09.5 per approval policy. Runtime currently reports `persistence_mode: "memory"`.
- **Rollback note (manual emergency only):**
  ```sql
  DROP TABLE IF EXISTS public.external_match_scorecards;
  DROP TABLE IF EXISTS public.external_matches;
  DROP TABLE IF EXISTS public.cricket_sync_state;
  ```
- **Known pre-existing migration runner note (Phase 09.4.1):** `backend/app/db/migrations.py:114` hits a `psycopg2` placeholder bug on `%` characters inside `0001_initial_schema.sql:242` (`RAISE EXCEPTION`). That remains unpatched pending separate approval; use `psql -v ON_ERROR_STOP=1` if applying migrations manually before that fix lands.

## 8. Troubleshooting

- **`status: "not_configured"`:** `CRICKET_DATA_API_KEY` is blank in `backend/.env`. Add your free CricketData.org key and restart the backend.
- **`status: "rate_limited"`:** Daily `100 hits/day` quota exhausted or HTTP `429` returned; wait for cooldown / daily reset.
- **`status: "unavailable"` (`auth_error`):** Invalid or revoked API key; verify key in your CricketData.org dashboard.
- **No ball-by-ball commentary on a real match:** Expected on CricketData.org's free tier; the UI states this honestly instead of generating fake deliveries.
