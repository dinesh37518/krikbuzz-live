# Krikbuzz Live

**Feel the Cricket. Live the Moment.**

A real-time cricket match centre with planned AI-powered commentary, match Q&A, fan predictions, leaderboards, and live fan chat — built as a 3-day hackathon project for Accijobs.

> **Current status: Phase 00 (Foundation & Architecture Setup)**
> Only the repository structure, minimal React/FastAPI entry points, environment templates, and architecture docs are implemented. Authentication, database schema/wiring, live simulator, WebSockets, predictions, leaderboard, fan chat, AI features, and admin controls are planned for later phases.

## Problem Statement

Cricket fans following live matches often juggle disconnected tabs for scores, ball-by-ball text updates, discussions, and predictions, while flaky mobile connections cause missed deliveries. Krikbuzz Live aims to unify live scorecards, gap-free real-time delivery updates, interactive over predictions, moderated fan chat, and backend-powered Gemini AI insights in a single responsive match centre — including an always-live `demo` match.

## Technology Stack

| Layer | Technology |
| --- | --- |
| Frontend | React, TypeScript, Vite, Tailwind CSS, React Router, Lucide icons |
| Backend | Python, FastAPI, Pydantic, SQLAlchemy |
| Database (planned) | Supabase PostgreSQL |
| Real-time (planned) | FastAPI WebSockets (optional Redis Pub/Sub scaling adapter) |
| AI (planned) | Google Gemini API (backend-only; keys never exposed to frontend) |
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

### Backend (Phase 00 verified)

```powershell
cd backend
python3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload --port 8000
```

Verify:

- `http://localhost:8000/` returns service metadata.
- `http://localhost:8000/api/v1/health` returns `status: "ok"` and honest `database` state (`"not_configured"` until PostgreSQL is wired).
- Run tests: `pytest`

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

| Variable | Purpose | Phase |
| --- | --- | --- |
| `APP_ENV` | Runtime environment name (`development` / `production`) | Phase 00 |
| `API_V1_PREFIX` | Versioned API prefix (`/api/v1`) | Phase 00 |
| `CORS_ORIGINS` | Comma-separated allowed frontend origins | Phase 00 |
| `DATABASE_URL` | PostgreSQL connection string (optional, unused in Phase 00) | Phase 01+ |
| `SECRET_KEY` | Auth token signing secret *(planned — not yet added to `.env.example`)* | Auth phase |
| `GEMINI_API_KEY` | Google Gemini API key, backend-only *(planned)* | AI phase |
| `REDIS_URL` | Optional Redis Pub/Sub URL for multi-instance WebSockets *(planned)* | Scaling phase |

## Deployment Targets

- **Frontend:** Vercel (root directory: `frontend`, build command: `npm run build`, output: `dist`)
- **Backend:** Render (root directory: `backend`, start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`)
- **Database:** Supabase PostgreSQL

*(No services are deployed or connected in Phase 00.)*
