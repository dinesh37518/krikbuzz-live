# Krikbuzz Live — System Architecture

> **Source of truth:** Based on [docs/architecture.md](docs/architecture.md), updated to reflect the current codebase state (Steps 00–5.9).  
> **Migration status:** `0001`–`0011` applied to Supabase (`vegqbdphhxnnzbdcwagn` per prior execution record); `0012_external_match_updates_and_chat.sql` is drafted and **pending approval / unapplied**.  
> **Verification status:** Step 5.9 frontend fixes (`useRecoveryPoll`, `liveMatchMerge`, `RealMatchCentrePage`, `GlobalMatchCard`) and external updates/chat routes (dependent on migration `0012`) are **not yet runtime-verified**.

---

## 1. High-Level System Overview

```mermaid
flowchart LR
    Browser["React + TypeScript Frontend (Vercel)"]
    API["FastAPI Backend (Render)"]
    WS["WebSocket Hub + Broker Interface"]
    Sim["Single-Instance Demo Simulator"]
    Sync["CricketData Sync Service + Coordinator"]
    AI["Async AI Commentary & Ask / Moderation"]
    DB[("Supabase PostgreSQL")]
    Redis[("Upstash Redis (TLS TCP)")]
    Gemini["Google Gemini API"]
    CricketData["CricketData.org API (100 hits/day)"]

    Browser -->|"HTTPS REST (15s live / 60s upcoming cache polls)"| API
    Browser <-->|"WSS Live Feed & Chat"| WS
    API --> DB
    Sim -->|"1. Persist Ball (seq + 1)"| DB
    Sim -->|"2. Publish Committed Event"| WS
    Sim -.->|"Non-blocking Enqueue"| AI
    Sync <-->|"Leader Lease, Fence, Quota & Cooldown (Lua)"| Redis
    Sync -->|"Quota-Gated Polling"| CricketData
    Sync -->|"Fenced Batch / Atomic Upserts"| DB
    AI --> Gemini
    AI -->|"Persist & Publish Commentary"| DB
    AI --> WS
    WS <-->|"Multi-Instance Pub/Sub & Rate Limits"| Redis
```

---

## 2. Core Engineering Invariants

1. **Backend as Single Source of Truth:** Match scores, wickets, and overs are derived strictly from persisted PostgreSQL records (internal `balls` for `demo`/simulated matches; normalized `external_matches` and `external_match_scorecards` for real CricketData matches). Clients never fabricate missing scores, tosses, overs, or run rates.
2. **Monotonic Per-Match Sequence Numbers:** Internal deliveries enforce `UNIQUE (match_id, sequence_number)`. Internal chat messages include `seq` and `moderation_rev` (migration `0011`) for cursor-based reconciliation.
3. **Persist-Before-Broadcast:** Deliveries and accepted chat messages commit in PostgreSQL before WebSocket or Redis publication.
4. **Accurate Legal-Delivery Over Counting:** Wides and no-balls do not increment `legal_balls`; overs use `divmod(legal_balls, 6)`. Frontend `parseOversToBalls()` (`frontend/src/utils/liveMatchMerge.ts`) enforces strict `/^(\d+)(?:\.([0-6]))?$/` parsing and `computeCurrentRunRate()` displays `CRR` only for active innings of genuinely live matches.
5. **Non-Blocking AI Pipeline:** Gemini commentary runs asynchronously out-of-band after a ball commits so AI latency or outages never block score updates or WebSocket delivery.
6. **Gap-Free Reconnection & Recovery:** WebSocket clients track `last_seen_seq` for ordered replay; chat clients reconcile dual `seq` / `moderation_rev` cursors against authoritative server state.
7. **Distributed Coordination & Fencing:**
   - The `demo` simulator runs under single-instance coordination.
   - `CricketDataCoordinator` (`backend/app/services/cricket_data/coordinator.py`) manages a Redis leader lease (`krikbuzz:cricket-coord:leader`, `90s` TTL, `30s` renewal via `_leader_renewal_guard`) and monotonically increasing fencing token (`krikbuzz:cricket-coord:leader-fence`).
   - Migration `0010` enforces `WHERE EXCLUDED.leader_fence >= public.cricket_sync_state.leader_fence` atomically on fenced writes; recovery of a reset Redis counter is documented in [docs/operations/redis-fencing-recovery.md](docs/operations/redis-fencing-recovery.md) (manual Lua reconciliation only, not automatic on boot).
8. **Shared Quota Protection & UTC Rollover:** Atomic Redis Lua scripts enforce daily quota initialization, reservations, probe backoff, uncertain-usage carryover, manual refresh cooldown, schedule updates, and scorecard locks. Migration `0009` tracks `quota_utc_day` in PostgreSQL to prevent cross-day `hits_today` retention.
9. **Fail-Closed Security Boundaries:**
   - `SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, `GEMINI_API_KEY`, and `CRICKET_DATA_API_KEY` stay strictly backend-only.
   - `Settings.validate_production_redis()` fails closed at startup when `REDIS_URL` is missing in `production`, `staging`, or multi-worker deployments (`WEB_CONCURRENCY` / `UVICORN_WORKERS > 1`).
   - JWT revocation checks (`backend/app/api/dependencies.py`) fail closed (`HTTP 503`) when Redis is configured and unreachable.
   - Chat moderation fails closed to `pending_review` (`HTTP 503`) when Gemini is unconfigured or fails; rejected/removed messages are never broadcast.
   - All `public` PostgreSQL tables enable RLS with direct `anon`/`authenticated` PostgREST access revoked.

---

## 3. Data Flows by Subsystem

### Frontend (`frontend/src/`)
- **Pages:** `HomePage`, `LiveScoresPage`, `MatchExplorerPage`, `RealMatchCentrePage`, `MatchCentrePage`, `SeriesPage`, `TeamsPlayersPages`, `StatisticsRankingsPages`, `NewsVideosPages`, `AskMatchAiPage`, `LeaderboardPage`, `AuthPage`, `AdminPage`.
- **Automatic Refresh & Recovery:**
  - `useAutoRefresh.ts` polls backend cache endpoints only (never external providers): `15s` on live views, `60s` for `upcoming` matches on `RealMatchCentrePage`, `300s` on list pages with no live matches. Pauses on hidden tabs and refreshes on tab visibility or browser `online`.
  - `useRecoveryPoll.ts` handles temporary `0`/`408`/`429`/`500`/`502`/`503`/`504` failures with bounded retries (`maxAttempts = 6`), exponential backoff (`3s → 30s`), ref-backed `minDelayMs` respecting numeric `Retry-After` (`[5s, 120s]`, `30s` default on `429`), and cooldown-safe `online` handling.
  - `liveMatchMerge.ts` protects `completed`/`abandoned` matches unconditionally before timestamp comparisons, allows `postponed → live` only on strictly newer timestamps, rejects regressive live snapshots, and separates `Synced` (backend sync) vs `Provider` (`provider_updated_at`) labels.
  - `resolveServiceUrls()` (`frontend/src/services/api.ts`) enforces `https://` `VITE_API_BASE_URL` and `wss://` `VITE_WS_BASE_URL` in production builds.

### Backend (`backend/app/`)
- **Core & Lifecycle (`main.py`, `core/config.py`, `core/redis.py`, `db/session.py`):** Initializes SQLAlchemy pool, async Upstash TLS Redis manager (with reconnection), WebSocket hub, optional commentary/simulator workers, and `CricketDataSyncService` (with degraded persistence recovery if PostgreSQL is temporarily unreachable at startup).
- **External Cricket Adapter (`services/cricket_data/`):**
  - `base.py` — provider protocol, normalized dataclasses, sanitized error types.
  - `provider_client.py` — async `httpx` client for CricketData.org v1 with retries and `429`/`Retry-After` handling.
  - `normalizer.py` — strips echoed `"apikey"` immediately on parse, accepts only `https://` logo URLs, normalizes UTC timestamps, format/category/status.
  - `cache_service.py` — TTL cache, quota telemetry, and uncertain-usage tracking.
  - `coordinator.py` — Redis Lua leader election, fencing, shared quota/probe/cooldown, schedule fencing, and distributed scorecard lock renewal/release.
  - `persistence.py` — engine-scoped schema capability cache (`quota_utc_day`, `leader_fence`), deduplicated chunked match upserts, atomic match+scorecard bundle persistence, fenced sync-state writes.
  - `sync_service.py` — adaptive quota-aware scheduler (`60s` local default / `300s` Render override, `900s` low quota `< 25` hits, `1800s` critical `< 15` hits, `>= 3600s` idle), `_FIXTURE_LIVE_RESERVE_HITS = 25`, dirty/delta persistence, and serialized manual refresh.
- **WebSocket & Chat (`websocket/hub.py`, `websocket/ws.py`, `services/chat.py`, `services/ai_match.py`):** Single-use WS ticket auth, ordered replay via `since`, Redis Pub/Sub cross-instance fan-out, atomic Redis Lua sliding-window rate limiter (`5` messages per rolling `10s`), and fail-closed Gemini moderation.
- **AI Features (`services/gemini.py`, `workers/commentary.py`, `services/ask_match_retrieval.py`):**
  - Non-blocking one-line commentary persisted in `ball_commentary` for internal/demo deliveries.
  - Grounded `POST /api/matches/{id}/ask` Q&A querying persisted PostgreSQL match data.
  - Chat moderation screening messages via Gemini with safe fallback to `pending_review`.

---

## 4. Planned & Implemented Modules (12-Module Roadmap)

| # | Module | Primary Location | Responsibility |
| --- | --- | --- | --- |
| 1 | Authentication & Roles | `backend/app/api/`, `core/security.py`, `frontend/src/context/` | Argon2id + HS256 JWT, Redis revocation, `fan`/`admin` RBAC |
| 2 | Match Management | `backend/app/models/`, `api/`, `database/` | Internal `demo` match + external `cricketdata:<id>` isolation |
| 3 | Ball-by-Ball Simulator | `backend/app/workers/simulator.py` | Lock-guarded generator targeting `match_id='demo'` only |
| 4 | Persistent Scorecard | `backend/app/services/`, `database/migrations/` | Legal-ball derived scorecards + atomic external scorecard bundles |
| 5 | Real-Time WebSockets | `backend/app/websocket/` | Per-match channels, heartbeat, in-memory / Redis Pub/Sub broker |
| 6 | Reconnection Recovery | `backend/app/websocket/`, `frontend/src/hooks/` | `last_seen_seq` replay, dual-cursor chat catch-up, bounded polling recovery |
| 7 | Over-Based Predictions | `backend/app/models/prediction.py`, `services/predictions.py` | Bucket predictions (`0-5`/`6-10`/`11+`, `10`/`3`/`0` rubric, void incomplete overs) |
| 8 | Leaderboard | `backend/app/api/engagement.py`, `frontend/src/pages/LeaderboardPage.tsx` | Server-aggregated match and global rankings |
| 9 | Fan Chat & AI Moderation | `backend/app/services/chat.py`, `services/ai_match.py` | Sliding-window rate limit, fail-closed moderation, admin audit queue |
| 10 | AI Commentary | `backend/app/workers/commentary.py`, `services/gemini.py` | Non-blocking Gemini commentary attached to persisted deliveries |
| 11 | Ask the Match AI | `backend/app/api/`, `services/ask_match_retrieval.py` | Grounded match Q&A via backend Gemini proxy |
| 12 | Admin Control Panel | `backend/app/api/`, `frontend/src/pages/AdminPage.tsx` | Role-gated overview, readiness flags, moderation review queue |

---

## 5. Data Model & Migration Status

Migrations live in `database/migrations/` and run explicitly via `python -m app.db.migrations {status|migrate|seed}` (never auto-run at app startup).

**Applied (`0001`–`0011`):**
- `schema_migrations` — migration version and SHA-256 checksum log.
- `users`, `teams`, `matches`, `innings`, `balls`, `ball_commentary`, `predictions` (bucket scoring `0-5`/`6-10`/`11+`), `chat_messages` (with `seq` and `moderation_rev` from `0011`).
- `external_matches`, `external_match_scorecards`, `cricket_sync_state` (from `0007`, extended with `quota_utc_day` in `0009` and `leader_fence` in `0010`).
- `innings_summaries` (from `0008`).

**Drafted / Pending Approval (`0012` — NOT applied):**
- `database/migrations/0012_external_match_updates_and_chat.sql` defines `public.external_match_updates` and `public.external_match_chat_messages`. Corresponding models/services exist on disk (`external_match_update.py`, `external_chat.py`, `external_updates.py`, `ExternalMatchChatPanel.tsx`), but database persistence for these tables requires approving and applying `0012`.

**PostgreSQL vs Redis separation:** Supabase PostgreSQL holds the sole permanent copy of all durable data. Upstash Redis holds only ephemeral coordination state (WebSocket tickets, Pub/Sub, sliding-window rate limits, JWT revocation, leader lease/fence counter, quota reservations, cooldowns, and scorecard locks).

---

## 6. Key Design Trade-Offs

- **Free-tier CricketData quota (`100 hits/day`) vs live freshness:** Local `config.py` defaults to `60s` live refresh (~60 hits/hr while a match is live) for near-real-time updates during controlled testing. `render.yaml` overrides this to `"300"` (~12 hits/hr) to keep production safely within the daily free-tier budget alongside fixtures (`21600s`) and scorecards (`10` hits/cost).
- **Polling vs streaming for external matches:** CricketData.org's free tier has ~30s polling latency and no WebSocket or ball-by-ball feed; frontend polling (`15s` live / `60s` upcoming) reads only the backend cache to protect quota.
- **Fail-closed Redis dependencies:** Requiring Redis in production/staging/multi-worker mode and failing closed on revocation/rate-limiting protects security and shared quota at the cost of returning `503` during Redis outages.
- **Manual leader-fence counter recovery:** Startup does not automatically raise a flushed Redis `leader-fence` counter from PostgreSQL so a lagging replica cannot weaken fencing; operators run the atomic Lua runbook in [docs/operations/redis-fencing-recovery.md](docs/operations/redis-fencing-recovery.md).
- **Degraded startup persistence mode:** Transient startup DB outages keep database-backed recovery enabled with bounded retry rather than silently switching to permanent memory-only mode.

---

## 7. Deployment Topology

- **Frontend (Vercel):** Root `frontend/`, config in [frontend/vercel.json](frontend/vercel.json) (SPA rewrite + HSTS/CSP-adjacent security headers), build `npm run build` → `frontend/dist/`. Requires `VITE_API_BASE_URL` (`https://`) and `VITE_WS_BASE_URL` (`wss://`).
- **Backend (Render):** Blueprint in [render.yaml](render.yaml), root `backend/`, Python `3.14.3`, start command `uvicorn app.main:app --host 0.0.0.0 --port $PORT`, readiness check `/api/health/ready`, `APP_ENV=production`, `SIMULATOR_ENABLED=false`, `CRICKET_SYNC_ENABLED=true`, `CRICKET_LIVE_REFRESH_INTERVAL_SECONDS="300"`. Dashboard secrets (`sync: false`): `CORS_ORIGINS`, `DATABASE_URL`, `SECRET_KEY`, `REDIS_URL`, `GEMINI_API_KEY`, `CRICKET_DATA_API_KEY`.
- **Database (Supabase PostgreSQL):** Supplied via backend `DATABASE_URL`; migrations applied explicitly.
- **Cache / Coordination (Upstash Redis):** Supplied via backend `REDIS_URL` (`rediss://...`).

Related docs: [docs/architecture.md](docs/architecture.md), [docs/GLOBAL_CRICKET_DATA_INTEGRATION.md](docs/GLOBAL_CRICKET_DATA_INTEGRATION.md), [docs/operations/redis-fencing-recovery.md](docs/operations/redis-fencing-recovery.md).
