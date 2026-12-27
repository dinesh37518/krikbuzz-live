# Krikbuzz Live — System Architecture

> **Status:** Hardened in Phase 09.1. PostgreSQL migrations `0001`–`0006`, idempotent `demo` seed, SQLAlchemy 2.x layer, Argon2id + HS256 JWT auth, admin bootstrap CLI, scorecard engine, match/ball/commentary/ask APIs, persistent demo ball simulator, gap-free WebSocket feed with `event_id` non-ball deduplication & Redis Pub/Sub adapter, bucket-based (`0-5`, `6-10`, `11+`) `10/3/0` over predictions with transactional row locking, leaderboards, fail-closed fan chat moderation (`201`/`422`/`503`) with audited admin review, atomic Redis Lua rate limiting, full glassmorphism React frontend, and hardened Vercel/Render deployment configs are implemented.

## 1. High-Level System Overview

```mermaid
flowchart LR
    Browser["React + TypeScript Frontend (Vercel)"]
    API["FastAPI Backend (Render)"]
    WS["WebSocket Hub + Broker Interface"]
    Sim["Single-Instance Match Simulator"]
    AI["Async AI Commentary & Match Q&A Worker"]
    DB[("Supabase PostgreSQL")]
    Redis[("Redis Pub/Sub (Optional)")]
    Gemini["Google Gemini API"]

    Browser -->|"HTTPS REST"| API
    Browser <-->|"WSS Live Feed & Chat"| WS
    API --> DB
    Sim -->|"1. Persist Ball (seq + 1)"| DB
    Sim -->|"2. Publish Committed Event"| WS
    Sim -.->|"Non-blocking Enqueue"| AI
    AI --> Gemini
    AI -->|"Persist & Publish Commentary"| DB
    AI --> WS
    WS <-->|"Optional Multi-Instance Fan-Out"| Redis
```

## 2. Core Engineering Invariants

1. **Backend as Single Source of Truth**
   All match state, scores, wickets, and over counts are derived from persisted ball records in PostgreSQL. Clients never compute authoritative scores locally or display fabricated values.

2. **Monotonic Per-Match Sequence Numbers**
   Every persisted delivery row enforces `UNIQUE (match_id, sequence_number)` with strictly increasing `sequence_number` per match (starting at `1`).

3. **Persist-Before-Broadcast**
   A delivery must be committed in a PostgreSQL transaction before it is emitted over WebSockets or Redis. If a broadcast fails, the ball still exists safely in the database for recovery.

4. **Accurate Legal-Delivery Over Counting**
   Extras (wides, no-balls) contribute runs without incrementing legal deliveries. Overs are derived from legal ball count (`divmod(legal_balls, 6)` formatted as `overs.balls`, e.g., `12` legal balls → `2.0`, `13` → `2.1`).

5. **Non-Blocking AI Pipeline**
   AI commentary generation runs out-of-band (background task/worker) after a ball commits. Slow or failing Gemini API calls never block score persistence or live WebSocket delivery. Commentary updates link back to `(match_id, sequence_number)` and degrade gracefully when unavailable.

6. **Gap-Free Reconnection & Missed-Ball Recovery**
   Clients track `last_seen_seq` per match. On reconnect (WebSocket handshake query or REST catch-up endpoint), the backend returns every persisted ball with `sequence_number > last_seen_seq` ordered ascending before resuming live streaming, deduplicating by `sequence_number` on the client.

7. **Single-Instance Simulator Coordination**
   The ball simulator runs under a distributed/database lock (e.g., PostgreSQL advisory lock or lease row) so scaling the backend to multiple workers or instances never runs competing simulators for the same match (including the always-live `demo` match).

8. **Redis-Ready Broadcast Abstraction**
   WebSocket routes depend on a narrow broker interface (`publish(channel, event)` / `subscribe(channel)`). Phase-initial single-instance deployments use an in-memory adapter; setting `REDIS_URL` later swaps in a Redis Pub/Sub adapter without rewriting WebSocket handlers or frontend clients.

9. **Server-Side Security & Auth Boundaries**
   Protected endpoints (match centre entry, predictions, fan chat, Ask the Match AI, admin controls) enforce authentication and role authorization on the server. `GEMINI_API_KEY`, `DATABASE_URL`, and `SECRET_KEY` remain strictly backend-only.

## 3. Planned Modules (12-Module Roadmap)

| # | Module | Primary Location | Key Responsibility |
| --- | --- | --- | --- |
| 1 | Authentication & Roles | `backend/app/api/`, `services/`, `frontend/src/context/` | Signup/login, JWT/session validation, `user`/`admin` RBAC |
| 2 | Match Management | `backend/app/models/`, `api/`, `database/` | Match lifecycle, teams, status, always-live `demo` match |
| 3 | Ball-by-Ball Simulator | `backend/app/workers/` | Lock-guarded delivery generator feeding `demo` & simulated matches |
| 4 | Persistent Scorecard | `backend/app/services/`, `database/migrations/` | Derive totals, wickets, run rate, extras, and legal overs from balls |
| 5 | Real-Time WebSockets | `backend/app/websocket/` | Per-match channels, heartbeat, broker abstraction (in-memory / Redis) |
| 6 | Reconnection Recovery | `backend/app/websocket/`, `frontend/src/hooks/` | `last_seen_seq` replay endpoint, ordered buffering, deduplication |
| 7 | Over-Based Predictions | `backend/app/models/`, `api/`, `services/` | Lock prediction window before target over; score after over finishes |
| 8 | Leaderboard | `backend/app/api/`, `services/` | Server-aggregated prediction rankings per match and overall |
| 9 | Fan Chat & AI Moderation | `backend/app/websocket/`, `services/` | Live match chat with rate limiting and backend AI moderation filter |
| 10 | AI Commentary | `backend/app/workers/`, `services/` | Non-blocking Gemini commentary attached to committed deliveries |
| 11 | Ask the Match AI | `backend/app/api/`, `services/` | Grounded Q&A querying persisted match context via Gemini backend proxy |
| 12 | Admin Control Panel | `backend/app/api/`, `frontend/src/pages/` | Role-gated match controls, simulator start/pause/reset, moderation |

## 4. Public Landing & Match-Entry Flow

```mermaid
flowchart TD
    Visitor["Visitor opens /"] --> Cards["Fetch real ongoing matches (no auth required)"]
    Cards --> Select["Visitor clicks a match card (e.g., demo)"]
    Select --> AuthCheck{"Authenticated?"}
    AuthCheck -->|"Yes"| MatchCentre["Navigate to /matches/:matchId"]
    AuthCheck -->|"No"| Login["Redirect to /login?redirect=/matches/:matchId"]
    Login --> Success["Authenticate & validate redirect target"]
    Success --> MatchCentre
```

The backend exposes a public read-only summary endpoint for ongoing match cards (team names, logos, derived score, overs, live status) so the landing page never relies on hardcoded sample scores.

## 5. Implemented & Planned Data Entities

Versioned SQL migrations live in `database/migrations/` and idempotent seed scripts in `database/seed/`, kept separate from application code and executed via `python -m app.db.migrations {status|migrate|seed}` (tracking SHA-256 checksums in `public.schema_migrations`).

**Implemented schema (`0001`–`0005`):**

- `schema_migrations` — applied migration version and SHA-256 checksum history (`0001`–`0005`).
- `users` — UUID PK, `name`, unique normalized `email`, `password_hash` (Argon2id), `role` (`fan`, `admin`), `is_active`, timestamps.
- `teams` — UUID PK, `name`, unique normalized `short_name`, nullable `logo_url`, timestamps.
- `matches` — stable text PK (supporting `demo`), `home_team_id`, `away_team_id`, `competition_name`, `venue`, `match_status`, `current_innings`, `overs_limit`, `scheduled_at`, timestamps.
- `innings` — UUID PK, `match_id`, `innings_number`, teams, player tracking (`striker_name`, `non_striker_name`, `bowler_name`, `next_batter_index`, `target_runs`), summary columns, `is_completed`, timestamps.
- `balls` — UUID PK, `match_id`, `innings_id` (indexed composite FK), monotonic `sequence_number` per match, delivery position, player columns, `is_simulated`, runs/extras/wicket checks, timestamps.
- `ball_commentary` — UUID PK, `match_id`, unique `ball_id`, unique `(match_id, sequence_number)`, `status` (`pending` | `completed` | `failed`), `commentary`, `model_name`, `attempts`, `error_category`, timestamps.
- `predictions` — UUID PK, `match_id`, composite FK `(innings_id, match_id)`, `user_id`, unique `(user_id, innings_id, target_over_number)`, `predicted_bucket` (`0-5` | `6-10` | `11+`), nullable legacy `predicted_runs`, `actual_runs`, `actual_bucket`, `points_awarded` (`10`/`3`/`0`), `status` (`pending` | `scored` | `void`; incomplete innings-ending overs voided), `scored_at`, timestamps.
- `chat_messages` — UUID PK, `match_id`, `user_id`, `body` (1–400 chars), `moderation_status` (`approved` | `pending_review` | `flagged` | `rejected` | `removed`), `moderation_reason`, `reviewed_by`, `reviewed_at`, timestamps.

All `public` tables have Row Level Security enabled and direct `anon`/`authenticated` PostgREST privileges revoked so all access flows through the FastAPI backend.

**PostgreSQL vs Redis separation:** Supabase PostgreSQL holds the sole permanent copy of all match, ball, commentary, prediction, and chat data. Upstash Redis (`redis-py` async over `rediss://`) handles only ephemeral concerns (single-use WebSocket tickets, cross-instance WebSocket Pub/Sub, rate limiting, and optional short-lived caching). When `REDIS_URL` is absent, single-instance memory fallbacks keep local development functional.

## 6. Deployment Topology

- **Frontend (Vercel):** Static SPA build (`npm run build` → `frontend/dist`), configured with `VITE_API_BASE_URL` and `VITE_WS_BASE_URL`.
- **Backend (Render):** FastAPI served via Uvicorn (`uvicorn app.main:app --host 0.0.0.0 --port $PORT`). CORS origins explicitly allow the Vercel frontend domain.
- **Database (Supabase PostgreSQL):** Connection supplied via backend `DATABASE_URL` with SQL migrations managed under `database/migrations/`.
