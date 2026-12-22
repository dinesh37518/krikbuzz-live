# Krikbuzz Live

**Feel the Cricket. Live the Moment.**

A real-time cricket match centre with planned AI-powered commentary, match Q&A, fan predictions, leaderboards, and live fan chat — built as a 3-day hackathon project for Accijobs.

> **Current status: Full-Stack Implementation Complete (Ready for Optional Live Gemini/Redis Keys & Hosting)**
> Supabase PostgreSQL schema (`0001`–`0005`), idempotent `demo` seed, Argon2id + HS256 JWT auth, admin bootstrap CLI, scorecard engine, match/ball/commentary/ask APIs, persistent demo simulator (`POST /api/matches/{id}/simulate`), gap-free WebSocket feed (`/ws?matchId={id}&since={seq}&ticket={ticket}` with Redis Pub/Sub adapter), over-based predictions (`GET`/`POST /api/matches/{id}/predictions`), leaderboards (`GET /api/matches/{id}/leaderboard`, `GET /api/leaderboard`), moderated fan chat (`GET`/`POST /api/matches/{id}/chat`, `PATCH /api/matches/{id}/chat/{message_id}`), admin overview (`GET /api/admin/overview`), full dark glassmorphism React frontend (`/`, `/login`, `/signup`, `/leaderboard`, `/matches/:matchId`, `/admin`), and deployment configs ([render.yaml](render.yaml), [frontend/vercel.json](frontend/vercel.json)) are implemented. Live Gemini AI and cross-instance Redis Pub/Sub activate when `GEMINI_API_KEY` and `REDIS_URL` are provided.

## Problem Statement

Cricket fans following live matches often juggle disconnected tabs for scores, ball-by-ball text updates, discussions, and predictions, while flaky mobile connections cause missed deliveries. Krikbuzz Live aims to unify live scorecards, gap-free real-time delivery updates, interactive over predictions, moderated fan chat, and backend-powered Gemini AI insights in a single responsive match centre — including an always-live `demo` match.

## Technology Stack

| Layer | Technology |
| --- | --- |
| Frontend | React, TypeScript, Vite, Tailwind CSS, React Router, Lucide icons |
| Backend | Python, FastAPI, Pydantic, SQLAlchemy |
| Database | Supabase PostgreSQL |
| Real-time | FastAPI WebSockets (optional Redis Pub/Sub scaling adapter) |
| AI | Google Gemini API (backend-only via `httpx`; keys never exposed to frontend) |
| Deployment Targets | Vercel (frontend), Render (backend), Supabase (database) |

## Planned Architecture

See [docs/architecture.md](docs/architecture.md) for the full planned system design. Core engineering invariants:

- **Backend as source of truth** — scores, wickets, and overs are derived from persisted ball rows (counting legal deliveries only).
- **Persist-before-broadcast** — every ball gets a unique monotonically increasing `sequence_number` per match and is committed before WebSocket fan-out.
- **Gap-free reconnection** — clients resume using their last seen `sequence_number` and replay missed deliveries in order.
- **Non-blocking AI** — Gemini commentary runs asynchronously and never stalls the live score feed.
- **Single-instance simulation** — leader/lock coordination prevents duplicate ball simulators when scaling horizontally.
- **Redis-ready pub/sub seam** — WebSocket broadcasting sits behind a publisher/subscriber interface so Redis can be added without rewriting client or route logic.
- **Public landing + preserved redirect** — visitors can view real persisted match cards without logging in; selecting a match while unauthenticated redirects to login/signup and returns them to that exact match ID after auth.

## Repository Structure

```text
krikbuzz-live/
├── frontend/
│   ├── public/              # Static assets (logo asset will be added later)
│   ├── src/
│   │   ├── assets/          # Bundled assets
│   │   ├── components/      # Shared UI components (upcoming phases)
│   │   ├── pages/           # Route pages (HomePage foundation shell)
│   │   ├── hooks/           # Custom React hooks (upcoming phases)
│   │   ├── services/        # API/WebSocket clients (health helper in Phase 00)
│   │   ├── context/         # Auth/match providers (upcoming phases)
│   │   ├── types/           # TypeScript contracts
│   │   └── styles/          # Tailwind & locked glassmorphism design tokens
│   ├── tests/               # Frontend tests (Vitest + Testing Library)
│   ├── .env.example
│   ├── index.html
│   ├── package.json
│   ├── tsconfig.json
│   └── vite.config.ts
├── backend/
│   ├── app/
│   │   ├── api/             # FastAPI routers (health endpoint in Phase 00)
│   │   ├── core/            # Settings & shared infrastructure
│   │   ├── models/          # SQLAlchemy ORM models (upcoming phases)
│   │   ├── schemas/         # Pydantic schemas (upcoming phases)
│   │   ├── services/        # Business logic & Gemini integration (upcoming phases)
│   │   ├── websocket/       # Connection manager & replay (upcoming phases)
│   │   ├── workers/         # Simulator & async AI workers (upcoming phases)
│   │   └── main.py          # FastAPI app entry point
│   ├── tests/               # Backend tests (pytest)
│   ├── .env.example
│   └── requirements.txt
├── database/
│   ├── migrations/          # SQL migrations (upcoming phase)
│   └── seed/                # Seed data including always-live demo match (upcoming phase)
├── docs/
│   └── architecture.md      # Planned system architecture & module roadmap
├── .gitignore
└── README.md
```

## Design Identity (Locked)

- **Style:** Premium dark glassmorphism
- **Palette:** Deep black `#08080D`, Dark purple `#171021`, Neon purple `#8B5CF6`, Electric blue `#2563EB`, Soft neon blue `#A5B4FC`
- **Tagline:** *Feel the Cricket. Live the Moment.*
- **Branding asset:** Left-handed batsman inside-out lofted shot logo (to be supplied separately in the branding phase; no placeholder logo generated).

## Local Development Setup

### Prerequisites

- Node.js 20+ and npm (verified with Node v24.16.0 / npm 11.13.0)
- Python 3.11+ (local venv uses Python 3.14.3)
- Git

### Backend (Phase 01)

```powershell
cd backend
python3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Populate DATABASE_URL (Supabase PostgreSQL) and optionally REDIS_URL (Upstash Redis) in backend/.env
python -m app.db.migrations status
python -m app.db.migrations migrate
python -m app.db.migrations seed
uvicorn app.main:app --reload --port 8000
```

Verify:

- `http://localhost:8000/api/health` returns `{"status": "ok"}`.
- `http://localhost:8000/api/health/ready` verifies live PostgreSQL connectivity (`200` when connected, `503` otherwise).
- `http://localhost:8000/api/v1/health` returns honest `database` and `redis` statuses.
- `http://localhost:8000/api/matches` returns persisted match summaries (including `demo`).
- `http://localhost:8000/api/matches/demo` returns match details and separated innings scorecards.
- `http://localhost:8000/api/matches/demo/balls?since=0` returns ordered deliveries (`{"balls": [...]}`).
- Run tests: `pytest`

### Match API Reference (Phase 03)

| Endpoint | Query / Path | Success Response | Errors |
| --- | --- | --- | --- |
| `GET /api/matches` | None | `200` JSON array of match summaries (`[]` when empty) | `503` DB unavailable |
| `GET /api/matches/{id}` | `id` (`1..100` chars, e.g. `demo`) | `200` match metadata, `current_scorecard`, and `innings[]` | `404` unknown ID, `422` invalid ID, `503` DB unavailable |
| `GET /api/matches/{id}/balls` | `since` (`int >= 0`, default `0`) | `200` `{"balls": [...]}` ordered ascending by `sequence_number` | `404` unknown ID, `422` invalid `since`, `503` DB unavailable |

Example `GET /api/matches/demo/balls?since=0` response:

```json
{
  "balls": []
}
```

Example `GET /api/matches/demo` scorecard fields:

```json
{
  "id": "demo",
  "match_status": "live",
  "current_innings": 1,
  "score": 0,
  "wickets": 0,
  "legal_balls": 0,
  "extras": 0,
  "extras_breakdown": {
    "wide": 0,
    "no_ball": 0,
    "bye": 0,
    "leg_bye": 0,
    "penalty": 0,
    "other": 0,
    "total": 0
  },
  "overs": "0.0",
  "run_rate": 0.0
}
```

**Scorecard rules:**
- Totals, wickets, legal balls, extras breakdown, overs, and run rate are derived strictly from persisted `balls` rows, grouped per `innings_id`.
- Wides and no-balls do **not** increment `legal_balls`. Byes, leg-byes, and legal deliveries **do** increment `legal_balls`.
- Overs use cricket notation via `divmod(legal_balls, 6)` (e.g., `64` legal balls → `"10.4"`, not `"10.67"`).
- Run rate is `round(total_runs / (legal_balls / 6), 2)`, or `0.0` when `legal_balls == 0`.
- `batter` and `bowler` on ball payloads return `null` when not explicitly persisted (never fabricated).
- Database errors return sanitized `503 {"detail": "Database is unavailable."}` without exposing SQL traces or credentials.

### AI Commentary & Ask the Match API Reference (Phase 06)

| Endpoint | Auth | Request / Query | Success Response | Errors |
| --- | --- | --- | --- | --- |
| `GET /api/matches/{id}/commentary` | Public | `since` (`int >= 0`, default `0`) | `200` `{"commentary": [...]}` ordered ascending by `sequence_number` (includes `status`: `pending`, `completed`, or `failed`) | `404` unknown match, `422` invalid params, `503` DB unavailable |
| `POST /api/matches/{id}/ask` | Bearer JWT (`fan` or `admin`) | `{"question": "..."}` (1–500 chars) | `200` `{"answer": "..."}` strictly grounded in persisted PostgreSQL match data | `401` unauth, `404` unknown match, `422` empty/oversized question, `429` rate limit, `503` Gemini or DB unavailable |

**Commentary pipeline & WebSocket event contract:**
- Flow: `Ball committed → WebSocket ball event published → AI commentary job queued (bounded) → Gemini generates 1-line commentary → Commentary persisted in public.ball_commentary → Commentary event broadcast`.
- Live commentary WebSocket event (separate from ball events):
  `{"type":"commentary","match_id":"demo","seq":3,"commentary":"..."}`
- If `GEMINI_API_KEY` is unset or Gemini times out/fails, live ball persistence and WebSocket delivery continue uninterrupted; commentary status is recorded as `failed` with a sanitized `error_category`.
- Live Gemini generation requires setting `GEMINI_API_KEY` locally inside `backend/.env` (never expose it in frontend `VITE_*` variables).

### Predictions, Leaderboard, Fan Chat & Admin API Reference

| Endpoint | Auth | Purpose |
| --- | --- | --- |
| `GET /api/matches/{id}/predictions` | Bearer JWT | Current user's predictions + next open zero-based over number |
| `POST /api/matches/{id}/predictions` | Bearer JWT | Lock a run prediction (`0–60`) for an upcoming unstarted over (`409` if started/duplicate) |
| `GET /api/matches/{id}/leaderboard` | Public | Server-aggregated match prediction rankings (no emails exposed) |
| `GET /api/leaderboard` | Public | Server-aggregated global prediction rankings across all matches |
| `GET /api/matches/{id}/chat` | Bearer JWT | Approved chat messages for fans, or full history incl. moderated items for admins |
| `POST /api/matches/{id}/chat` | Bearer JWT | Rate-limited, moderated (deterministic rules + optional Gemini), persisted, and broadcast if approved |
| `PATCH /api/matches/{id}/chat/{message_id}` | Admin | Approve or remove a chat message and notify live WS subscribers |
| `GET /api/admin/overview` | Admin | Operational readiness flags (no secrets), counts, and moderation queue |

**Prediction scoring rubric:** exact hit = `100` pts, off by `1` = `60` pts, off by `2` = `35` pts, off by `3–4` = `15` pts, off by `5+` = `0` pts. Over completion scoring runs idempotently on simulator ticks.

### PostgreSQL vs Redis Responsibilities

- **Supabase PostgreSQL (`DATABASE_URL`)** is the permanent source of truth for users, teams, matches, innings, and ball-by-ball records. Scorecards, overs, and run rates are derived from persisted `balls` rows.
- **Upstash Redis (`REDIS_URL`)** is a supporting ephemeral layer (async TLS TCP via `redis-py`) planned for cross-instance WebSocket Pub/Sub, chat rate limiting, and short-lived caching. Never store the only copy of durable match data in Redis.

### Frontend (Phase 00 verified)

```powershell
cd frontend
npm install
Copy-Item .env.example .env
npm run dev
```

Verify:

- Open `http://localhost:5173`.
- Run checks: `npm run build` and `npm test`.

### Steps Completed in Later Phases

- **Database setup:** Running Supabase PostgreSQL migrations in `database/migrations/` and seeding the `demo` match via `database/seed/`.
- **Authentication:** JWT/session configuration (`SECRET_KEY`), signup/login, role checks, and match-ID redirect preservation.
- **Real-time & simulator:** Single-instance ball simulator, WebSocket streaming, missed-ball recovery, and optional Redis Pub/Sub.
- **Interactive & AI modules:** Over predictions, leaderboard, moderated fan chat, non-blocking Gemini commentary, Ask the Match AI, and admin control panel.
- **Deployment:** Connecting Vercel, Render, and Supabase with production environment variables.

## Environment Variables

### Frontend (`frontend/.env.example`)

| Variable | Purpose | Phase |
| --- | --- | --- |
| `VITE_API_BASE_URL` | Backend HTTP base URL (`http://localhost:8000` locally) | Phase 00 |
| `VITE_WS_BASE_URL` | Backend WebSocket base URL (`ws://localhost:8000` locally) | Phase 00 |

Never place API keys, database credentials, or secrets in `VITE_*` variables.

### Backend (`backend/.env.example`)

| Variable | Purpose | Status |
| --- | --- | --- |
| `APP_ENV` | Runtime environment name (`development` / `production`) | Phase 00 |
| `API_V1_PREFIX` | Versioned API prefix (`/api/v1`) | Phase 00 |
| `CORS_ORIGINS` | Comma-separated allowed frontend origins | Phase 00 |
| `DATABASE_URL` | Supabase PostgreSQL connection string (`postgresql://...` with `sslmode=require`) | Phase 01 |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` / `DB_*_TIMEOUT_SECONDS` / `DB_POOL_RECYCLE_SECONDS` | SQLAlchemy pooling and timeout settings | Phase 01 |
| `REDIS_URL` | Upstash Redis TLS TCP URL (`rediss://default:<TOKEN>@<HOST>:6379`) | Integrated |
| `REDIS_CONNECT_TIMEOUT_SECONDS` / `REDIS_SOCKET_TIMEOUT_SECONDS` | Async Redis client timeouts | Integrated |
| `SECRET_KEY` | JWT HS256 signing secret (`>= 32` chars, backend-only) | Phase 02 |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | JWT access token lifetime in minutes (default `60`) | Phase 02 |
| `SIMULATOR_ENABLED` / `SIMULATOR_INTERVAL_SECONDS` / `SIMULATOR_MAX_RETRIES` / `SIMULATOR_RETRY_DELAY_SECONDS` | Demo ball simulator lifecycle and retry controls (targets `match_id='demo'` only) | Phase 04 |
| `WS_TICKET_TTL_SECONDS` / `WS_CLIENT_QUEUE_SIZE` / `WS_MAX_CONNECTIONS` | WebSocket single-use ticket TTL and per-client queue / connection bounds | Phase 05 |
| `GEMINI_API_KEY` | Google Gemini API key, backend-only (required for live AI commentary & Ask the Match) | Phase 06 |
| `GEMINI_MODEL` / `GEMINI_TIMEOUT_SECONDS` | Gemini model name (`gemini-2.5-flash`) and bounded request timeout | Phase 06 |
| `COMMENTARY_ENABLED` / `COMMENTARY_QUEUE_SIZE` / `COMMENTARY_MAX_RETRIES` / `COMMENTARY_RETRY_DELAY_SECONDS` | Non-blocking async commentary worker bounds and retry backoff | Phase 06 |
| `ASK_RATE_LIMIT_PER_MINUTE` | Per-user rate limit for `POST /api/matches/{id}/ask` (Redis with memory fallback) | Phase 06 |
| `CHAT_RATE_LIMIT_PER_MINUTE` | Per-user rate limit for `POST /api/matches/{id}/chat` (Redis with memory fallback) | Phase 08 |

## Deployment Targets

- **Frontend:** Vercel (root directory: `frontend`, SPA rewrite in `frontend/vercel.json`, build command: `npm run build`, output: `dist`)
- **Backend:** Render (Blueprint in `render.yaml`, root directory: `backend`, start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`, health check: `/api/health`)
- **Database:** Supabase PostgreSQL (apply `database/migrations/0001`–`0005` and `database/seed/0001_demo_match.sql`)

*(No services are automatically deployed from this repository until connected to Vercel/Render dashboards with production environment variables.)*
