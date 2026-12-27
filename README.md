<div align="center">
  <a href="https://krikbuzz-live-8r3e.vercel.app">
    <img src="docs/assets/hero-banner.svg" alt="Krikbuzz Live — Experience Cricket. Live the Game." width="100%" />
  </a>

  <br /><br />

  <p>
    <strong>A production-deployed real-time cricket platform</strong> built with React, TypeScript, FastAPI, Supabase PostgreSQL, and Upstash Redis — engineered for honest live scores, sequence-fenced player scorecards, moderated fan chat, and grounded AI insights.
  </p>

  <p>
    <a href="https://krikbuzz-live-8r3e.vercel.app">
      <img src="https://img.shields.io/badge/LIVE_WEBSITE-Open_Krikbuzz_Live-0ea5e9?style=for-the-badge&logo=vercel&logoColor=white" alt="Open Live Website" />
    </a>
    <a href="https://krikbuzz-live-sd2w.onrender.com/api/health/ready">
      <img src="https://img.shields.io/badge/BACKEND_API-Render_Ready-46e3b7?style=for-the-badge&logo=render&logoColor=0b1120" alt="Render Backend API" />
    </a>
    <a href="https://github.com/dinesh37518/krikbuzz-live">
      <img src="https://img.shields.io/badge/GITHUB-dinesh37518%2Fkrikbuzz--live-181717?style=for-the-badge&logo=github&logoColor=white" alt="GitHub Repository" />
    </a>
  </p>

  <p>
    <img src="https://img.shields.io/badge/React-19.3-61DAFB?style=flat-square&logo=react&logoColor=0b1120" alt="React 19.3" />
    <img src="https://img.shields.io/badge/TypeScript-7.1-3178C6?style=flat-square&logo=typescript&logoColor=white" alt="TypeScript 7.1" />
    <img src="https://img.shields.io/badge/FastAPI-0.140-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI 0.140" />
    <img src="https://img.shields.io/badge/PostgreSQL-Supabase-3ECF8E?style=flat-square&logo=supabase&logoColor=0b1120" alt="Supabase PostgreSQL" />
    <img src="https://img.shields.io/badge/Redis-Upstash-DC382D?style=flat-square&logo=redis&logoColor=white" alt="Upstash Redis" />
    <img src="https://img.shields.io/badge/Python-3.14-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.14" />
  </p>

  <h3>
    <a href="https://krikbuzz-live-8r3e.vercel.app">Explore Live Matches</a>
    &nbsp;&middot;&nbsp;
    <a href="https://krikbuzz-live-sd2w.onrender.com/docs">OpenAPI Docs</a>
    &nbsp;&middot;&nbsp;
    <a href="#local-development-windows-powershell">Run Locally</a>
    &nbsp;&middot;&nbsp;
    <a href="#system-architecture">Architecture</a>
  </h3>
</div>

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## About Krikbuzz Live

Following live cricket across unreliable feeds often means juggling stale scores, player tables that disagree with the headline total, noisy unmoderated chat, and fabricated filler text when upstream data is missing.

**Krikbuzz Live** treats live sports data as a distributed reliability problem wrapped in a crisp dark-glass sports interface:

- **Truthful by default:** Missing player scorecards, tosses, venues, timestamps, and live prose commentary stay honestly marked unavailable — nothing is invented.
- **Database as source of truth:** External matches persist monotonically in PostgreSQL, scorecards are protected by durable sequence fencing (`0013`), and internal match totals derive directly from persisted ball rows.
- **Leader-coordinated live engine:** A single elected backend leader polls upstream providers every `60s` while standby instances hydrate safely from PostgreSQL so replicas never serve frozen snapshots.
- **Public reading, protected actions:** Anyone can browse live scores, scorecards, match updates, and approved chat without signing in; posting messages, Ask AI, predictions, WebSocket tickets, and admin operations require authentication.

<p align="center">
  <img src="docs/assets/feature-pillars.svg" alt="Krikbuzz Live Core Capabilities: Live Cricket Scores, Player Scorecards, Moderated Live Chat, Updates and Ask AI" width="100%" />
</p>

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## Key Features

| Area | What Is Implemented |
| --- | --- |
| **Live Cricket Scores** | Automated `60s` backend sync on the active SportScore feed (with optional CricketData.org fallback), non-regressive live score merging, honest freshness states (`FRESH`, `DELAYED`, `STALE`, `UNKNOWN`), IST (`Asia/Kolkata`) timestamps, and provider-aware visibility that hides inactive-provider stale/unknown matches from public live listings. |
| **Match Centre** | Dedicated External Match Centre (`/cricket/:matchId`) with `Match Overview`, `Live Score`, `Full Scorecard`, `Batting`, `Bowling`, `Commentary`, `Match Updates`, `Match Statistics`, and `Graphs` tabs, plus an internal Match Centre (`/matches/:matchId`) for persisted ball-by-ball matches. |
| **Player-Level Scorecards** | Normalized batting, bowling, extras, and fall-of-wickets persisted in `external_match_scorecards` with PostgreSQL sequence fencing (`scorecard_fence`). Public scorecard reads are cache-only (`Cache-Control: no-store`). On fresh loads with a minor 1–2 legal ball upstream lag (same innings and verified wickets), genuine player figures display immediately with a clear amber synchronization notice. |
| **Live Match Chat** | Separate internal (`chat_messages`) and external (`external_match_chat_messages`) match chats featuring public read access for approved messages, authenticated posting, Redis sliding-window rate limiting (`5` messages / `10s`), fail-closed Gemini AI moderation, an admin review queue, and dual-cursor (`seq` + `moderation_rev`) reconciliation. |
| **Match Updates & Commentary** | **Honest coverage:** External matches persist structured score and status snapshot changes in `external_match_updates` (**not** full prose ball-by-ball commentary). Prose one-line Gemini delivery commentary is generated asynchronously for persisted internal/`demo` ball rows when enabled. |
| **Discovery, Analytics & Ask AI** | Home, Live (`/live`), Schedule (`/schedule`), Results (`/results`), Match Explorer (`/explore`), Series, Teams, Players, Statistics, and zero-provider-hit search. Charts (Worm, Manhattan, Run Rate, Phase Breakdown, Wicket Timeline, Partnerships, Boundaries) render when backed by data. `POST /api/platform/ai/ask` handles deterministic IST schedule queries (no Gemini call needed) and grounded match analytics. |
| **Real-Time & Engagement** | FastAPI WebSockets (`/ws`) with single-use auth tickets, gap-free `sequence_number` replay, and Redis Pub/Sub cross-instance fan-out; automatic frontend polling recovery on `15s` match-centre intervals; over-bucket predictions (`0-5`, `6-10`, `11+`), leaderboards, and an admin diagnostics console. |
| **Responsive UI** | Mobile-first dark-glassmorphism interface built with Tailwind CSS 4, collapsible mobile navigation, responsive match cards, horizontally scrollable scorecard tables, and accessible status banners. |

> **Honest data limitations:** Not every live match exposes complete player scorecards, toss details, venues, or ball-by-ball commentary from upstream providers (for example, fixtures without upstream live-coverage feeds legitimately show unavailable scorecards or empty innings). Rankings, news, and video feeds redirect cleanly until licensed sources are connected.

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## Visual Previews & Brand Assets

Genuine production UI screenshots are not currently stored in this repository. To inspect the live responsive interface directly, visit **[krikbuzz-live-8r3e.vercel.app](https://krikbuzz-live-8r3e.vercel.app)**.

Original vector artwork included in this repository:

| Asset | Purpose |
| --- | --- |
| [`docs/assets/hero-banner.svg`](docs/assets/hero-banner.svg) | Stadium floodlights, pitch, batsman silhouette, cricket ball, and hero title |
| [`docs/assets/feature-pillars.svg`](docs/assets/feature-pillars.svg) | Four-pillar capability overview |
| [`docs/assets/tech-stack-banner.svg`](docs/assets/tech-stack-banner.svg) | Five-layer production stack summary |
| [`docs/assets/section-divider.svg`](docs/assets/section-divider.svg) | Minimalist pitch-seam & cricket ball divider |
| [`frontend/public/krikbuzz-live-logo.svg`](frontend/public/krikbuzz-live-logo.svg) | Application navbar logo mark |

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## Technology Stack

<p align="center">
  <img src="docs/assets/tech-stack-banner.svg" alt="Krikbuzz Live Production Technology Stack" width="100%" />
</p>

| Layer | Technologies | Role |
| --- | --- | --- |
| **Frontend** | React 19.3, TypeScript 7.1, Vite 8.4, Tailwind CSS 4.3, React Router 7.18, Lucide React | Responsive SPA, client routing, live polling hooks, scorecard skew guards, charts, and chat UI |
| **Backend** | Python 3.14 (3.11+ supported), FastAPI 0.140, Uvicorn 0.51, Pydantic v2, Pydantic Settings, SQLAlchemy 2.0, `psycopg2-binary`, `httpx` | Typed REST/WebSocket API, sync scheduler, provider adapters, strict normalizers, and background workers |
| **Database** | Supabase PostgreSQL (migrations `0001`–`0013`) | Durable storage for users, internal matches/deliveries/commentary, predictions, moderated chat, external matches, fenced scorecards, and sync state |
| **Cache & Real-Time** | Upstash Redis (`redis-py` async TLS TCP), FastAPI WebSockets (`/ws`) | Distributed leader leases, atomic Lua quota/rate limits, scorecard locks, single-use WS tickets, JWT revocation, cooldowns, and Pub/Sub fan-out |
| **External Cricket Data** | **SportScore** (active in production, key-free public API) & **CricketData.org** (optional fallback/default in `config.py`) | Live match lists, schedules, and player scorecards via pluggable adapters |
| **AI & Auth** | Google Gemini API (backend-only, default `gemini-3.5-flash-lite`), Argon2 (`argon2-cffi`), HS256 JWT (`PyJWT`) | Fail-closed chat moderation, optional grounded Ask AI phrasing, demo commentary, password hashing, and server-side token revocation |
| **Testing** | `pytest`, `vitest`, Testing Library, `jsdom`, `tsc --noEmit` | Automated backend/frontend verification, regression checks, type checking, and production builds |

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## System Architecture

```mermaid
flowchart LR
    U["User Browser (Desktop / Mobile)"] --> FE["Vercel: React 19 + Vite SPA"]
    FE -->|"REST JSON (Cache-Control: no-store)"| API["Render: FastAPI Backend"]
    FE -->|"WS /ws (Single-Use Ticket)"| WS["WebSocket Hub"]

    subgraph Providers["External Cricket Data Providers"]
        SS["SportScore Public API (Active)"]
        CD["CricketData.org API (Optional)"]
    end

    subgraph Sync["Background Sync & Fencing"]
        SCHED["CricketDataSyncService + Leader Coordinator"]
        NORM["Normalizers, Status Validator & Visibility Gate"]
    end

    API --> SCHED
    SCHED -->|"60s Live & Paced Scorecard Fetch"| Providers
    Providers --> NORM
    NORM -->|"Monotonic Upserts & Fence Checks"| PG[("Supabase PostgreSQL\nMigrations 0001-0013")]
    NORM -->|"Locks, Leases, Cache & Limits"| RD[("Upstash Redis\nTLS TCP")]

    SCHED <-->|"Leader Lease / Standby Hydration"| PG
    SCHED <-->|"Distributed Locks / Lua Scripts"| RD
    API --> PG
    API --> RD
    RD <-->|"Pub/Sub, Tickets & Fan-out"| WS
    WS -->|"Live Events & Seq Replay"| FE

    API -->|"Moderation, Demo Commentary & Grounded Phrasing"| AI["Google Gemini API (Backend Only)"]
    AI --> API
```

- **PostgreSQL** enforces durable monotonic fencing via `leader_fence` (`0010`) and `public.external_match_scorecards_fence_seq` (`0013`).
- **Standby replicas** hydrate read-only from PostgreSQL every `30s` (or when shared sync timestamps advance) without overwriting newer in-memory snapshots.
- **Additional design docs:** [`ARCHITECTURE.md`](ARCHITECTURE.md), [`walkthrough.md`](walkthrough.md), and [`docs/operations/redis-fencing-recovery.md`](docs/operations/redis-fencing-recovery.md).

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## Project Folder Structure

```text
krikbuzz-live/
├── backend/
│   ├── app/
│   │   ├── api/                 # auth, dependencies, engagement, global_cricket, health, matches, platform, router
│   │   ├── core/                # config, redis, security, timezone (Asia/Kolkata IST)
│   │   ├── db/                  # base, session, migrations runner
│   │   ├── models/              # SQLAlchemy ORM models
│   │   ├── schemas/             # Pydantic request/response contracts
│   │   ├── services/            # ai_match, ask_match_retrieval, auth, chat, cricket_analytics,
│   │   │   │                    # external_chat, external_updates, gemini, innings_summary,
│   │   │   │                    # matches, predictions, scorecard, simulator
│   │   │   └── cricket_data/    # base, cache_service, coordinator, normalizer, persistence,
│   │   │                        # platform_service, player_media, provider_client, registry,
│   │   │                        # sportscore_client, sportscore_normalizer, status_validator, sync_service
│   │   ├── websocket/           # hub, tickets, ws (/ws)
│   │   ├── workers/             # commentary & demo simulator workers
│   │   └── main.py              # FastAPI app factory & lifespan management
│   ├── tests/                   # pytest suites
│   ├── .env.example
│   ├── .python-version          # 3.14.3
│   └── requirements.txt
├── frontend/
│   ├── public/                  # Branding logos, favicons, static assets
│   ├── src/
│   │   ├── components/          # BrandLogo, BrandFooter, GlobalMatchCard, ExternalMatchChatPanel,
│   │   │                        # CricketAnalytics, InningsSummaryCard, Navbar, ProtectedRoute, ...
│   │   ├── context/             # AuthContext
│   │   ├── data/                # Player photo attribution manifest
│   │   ├── hooks/               # useAutoRefresh, useRecoveryPoll, useMatchSocket
│   │   ├── pages/               # HomePage, LiveScoresPage, MatchExplorerPage, RealMatchCentrePage,
│   │   │                        # MatchCentrePage, SeriesPage, TeamsPlayersPages, AskMatchAiPage, ...
│   │   ├── services/            # api.ts, cricketIdentity.ts
│   │   ├── styles/              # index.css
│   │   ├── types/               # api.ts
│   │   ├── utils/               # chatTimeline.ts, dateTimeIst.ts, liveMatchMerge.ts, scorecardSync.ts
│   │   ├── App.tsx              # Client routes
│   │   └── main.tsx
│   ├── tests/                   # Vitest + Testing Library suites
│   ├── .env.example
│   ├── package.json
│   ├── tsconfig.json
│   ├── vercel.json              # SPA rewrites & security headers
│   └── vite.config.ts
├── database/
│   ├── migrations/              # 0001_initial_schema.sql .. 0013_external_match_scorecards_fence.sql
│   └── seed/                    # 0001_demo_match.sql
├── docs/
│   ├── assets/                  # Original SVG README graphics
│   ├── operations/              # redis-fencing-recovery.md
│   └── *.md                     # Architecture, provider research & phase reports
├── ARCHITECTURE.md
├── render.yaml                  # Render backend blueprint
├── walkthrough.md               # Detailed engineering walkthrough
└── README.md
```

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## Local Development (Windows PowerShell)

### Prerequisites

- **Python 3.11+** (repo targets `3.14.3`)
- **Node.js 20+** and **npm**
- **Git**
- Optional: Supabase PostgreSQL URL, Upstash Redis TLS URL, Gemini API key, and (only if switching to CricketData.org) CricketData API key. **SportScore requires no API key.**

### 1. Clone the Repository

```powershell
git clone https://github.com/dinesh37518/krikbuzz-live.git
cd krikbuzz-live
```

### 2. Backend Setup & Run

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Edit backend/.env with your own values (never commit .env files)
```

Optional database migrations & seed (when `DATABASE_URL` is configured):

```powershell
.\.venv\Scripts\python.exe -m app.db.migrations status
.\.venv\Scripts\python.exe -m app.db.migrations migrate
.\.venv\Scripts\python.exe -m app.db.migrations seed
```

Start the FastAPI backend (single process recommended for predictable background scheduling):

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### 3. Frontend Setup & Run

Open a second PowerShell window from the repository root:

```powershell
cd frontend
npm install
Copy-Item .env.example .env
npm run dev
```

### Local URLs

| Service | Address |
| --- | --- |
| Frontend App | `http://localhost:5173` |
| Backend API | `http://127.0.0.1:8000` |
| OpenAPI Docs | `http://127.0.0.1:8000/docs` |
| Readiness Probe | `http://127.0.0.1:8000/api/health/ready` |
| WebSocket | `ws://127.0.0.1:8000/ws` |

### Running Tests Locally

```powershell
# Backend (from backend\)
.\.venv\Scripts\python.exe -m pytest tests/test_scorecard_live_sync.py tests/test_standby_db_refresh.py tests/test_sportscore_integration.py -q

# Frontend (from frontend\)
npx vitest run tests/ScorecardLiveSync.test.tsx tests/HomePage.test.tsx tests/StaleIndicatorRegression.test.tsx
npm run typecheck
npm run build
```

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## Environment Variable Configuration

Always copy [`backend/.env.example`](backend/.env.example) → `backend/.env` and [`frontend/.env.example`](frontend/.env.example) → `frontend/.env`. Never place backend secrets inside `VITE_*` variables or commit real `.env` files.

### Frontend (`frontend/.env.example`)

| Variable | Example Placeholder | Description |
| --- | --- | --- |
| `VITE_API_BASE_URL` | `http://localhost:8000` | Public backend HTTP origin (`https://<render-host>` in production) |
| `VITE_WS_BASE_URL` | `ws://localhost:8000` | Public backend WebSocket origin (`wss://<render-host>` in production) |

### Backend (`backend/.env.example`)

| Variable | Safe Placeholder / Default | Description |
| --- | --- | --- |
| `APP_ENV` | `development` | `development`, `staging`, or `production` |
| `API_V1_PREFIX` | `/api/v1` | Prefix for detailed versioned health route |
| `CORS_ORIGINS` | `http://localhost:5173` | Comma-separated allowed frontend origins |
| `SECRET_KEY` | `<RANDOM_48_BYTE_SECRET>` | HS256 JWT signing key (`>= 32` characters, backend-only) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `60` | JWT token expiry in minutes |
| `DATABASE_URL` | `postgresql://postgres.<REF>:<PASSWORD>@<HOST>:5432/postgres?sslmode=require` | Supabase PostgreSQL connection string (`sslmode=require`) |
| `REDIS_URL` | `rediss://default:<TOKEN>@<HOST>:6379` | Upstash Redis TLS TCP URL (required in `production`/`staging`/multi-worker) |
| `CRICKET_DATA_PROVIDER` | `sportscore` *(or `cricketdata`)* | Active provider (`config.py` defaults to `cricketdata`; `render.yaml` uses `sportscore`) |
| `CRICKET_DATA_API_KEY` | `<YOUR_CRICKETDATA_API_KEY>` | Only required when `CRICKET_DATA_PROVIDER=cricketdata` |
| `SPORTSCORE_BASE_URL` | `https://sportscore.com` | Base URL for SportScore public JSON endpoints |
| `CRICKET_SYNC_ENABLED` | `true` | Enable background live-match scheduler |
| `CRICKET_LIVE_REFRESH_INTERVAL_SECONDS` | `60` | Live refresh cadence in seconds |
| `GEMINI_API_KEY` | `<YOUR_GEMINI_API_KEY>` | Optional backend-only key for chat moderation, demo commentary, and Ask AI phrasing |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model identifier |
| `SIMULATOR_ENABLED` | `false` | Internal `demo` match simulator (`config.py` default: `true`; disabled in `render.yaml`) |
| `COMMENTARY_ENABLED` | `true` | Enable async commentary worker for internal/`demo` matches |
| `CHAT_RATE_LIMIT_MAX_MESSAGES` / `CHAT_RATE_LIMIT_WINDOW_SECONDS` | `5` / `10` | Per-user sliding-window chat rate limit |
| `ASK_RATE_LIMIT_PER_MINUTE` | `15` | Per-user Ask AI rate limit |
| `WS_MAX_CONNECTIONS` / `WS_HEARTBEAT_SECONDS` | `200` / `25` | WebSocket connection cap and heartbeat interval |

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## Deployment

| Service | Host | Live URL | Blueprint / Config |
| --- | --- | --- | --- |
| **Frontend** | Vercel | [https://krikbuzz-live-8r3e.vercel.app](https://krikbuzz-live-8r3e.vercel.app) | [`frontend/vercel.json`](frontend/vercel.json) |
| **Backend** | Render | [https://krikbuzz-live-sd2w.onrender.com](https://krikbuzz-live-sd2w.onrender.com) | [`render.yaml`](render.yaml) |

### Frontend — Vercel
- **Root Directory:** `frontend`
- **Build Command:** `npm run build` (`tsc --noEmit && vite build`)
- **Output Directory:** `dist`
- **Environment Variables:** `VITE_API_BASE_URL` and `VITE_WS_BASE_URL` pointing to the HTTPS/WSS Render backend origin.
- [`frontend/vercel.json`](frontend/vercel.json) configures SPA fallback rewrites (`/(.*) -> /index.html`) and strict security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Strict-Transport-Security`).

### Backend — Render
- **Root Directory:** `backend` (`PYTHON_VERSION=3.14.3`)
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- **Health Check Path:** `/api/health/ready`
- **Active Blueprint Settings (`render.yaml`):** `APP_ENV=production`, `CRICKET_DATA_PROVIDER=sportscore`, `CRICKET_SYNC_ENABLED=true`, `CRICKET_LIVE_REFRESH_INTERVAL_SECONDS=60`, `SIMULATOR_ENABLED=false`, `COMMENTARY_ENABLED=true`.
- **Dashboard Secrets (`sync: false`):** `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `CORS_ORIGINS`, `GEMINI_API_KEY`, and `CRICKET_DATA_API_KEY` (kept for optional rollback). Production startup fails closed if `REDIS_URL` is absent.

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## API & Health-Check Reference

Base URL: `https://krikbuzz-live-sd2w.onrender.com` &middot; Interactive Swagger UI: [`/docs`](https://krikbuzz-live-sd2w.onrender.com/docs)

### Health & Diagnostics

| Method | Endpoint | Auth | Description |
| --- | --- | --- | --- |
| `GET` | `/api/health` | Public | Lightweight process liveness check (`{"status":"ok"}`) |
| `GET` | `/api/health/ready` | Public | Live PostgreSQL readiness probe (`200` when connected, `503` otherwise) plus Redis status |
| `GET` | `/api/v1/health` | Public | Detailed service, environment, database, and Redis connectivity statuses |
| `GET` | `/api/global/status` | Public | Sanitized provider health, attribution, and live match counts |
| `GET` | `/api/global/diagnostics` | Admin | Scheduler leadership, sync timestamps, standby hydration, freshness, and persistence metrics |

### Core Public & Authenticated Endpoints

| Group | Endpoints |
| --- | --- |
| **Auth** | `POST /api/auth/signup`, `POST /api/auth/login`, `GET /api/auth/me`, `POST /api/auth/logout`, `POST /api/auth/ws-ticket` |
| **Global Matches** | `GET /api/global/matches` (`status`, `format`, `category`, `tournament`, `date`, `q`, pagination), `GET /api/global/matches/{match_id}`, `POST /api/global/refresh` (Admin) |
| **Scorecards & Updates** | `GET /api/matches/{match_id}/scorecard` (Public, cache-only), `POST /api/matches/{match_id}/scorecard/fetch` (Admin), `GET /api/matches/{match_id}/analytics`, `GET /api/global/matches/{match_id}/updates` |
| **External Match Chat** | `GET /api/global/matches/{match_id}/chat` (Public approved reads / dual-cursor), `POST /api/global/matches/{match_id}/chat` (JWT), `PATCH /api/global/matches/{match_id}/chat/{message_id}` (Admin), `GET /api/global/chat/moderation/queue` (Admin) |
| **Internal Matches & Engagement** | `GET /api/matches`, `GET /api/matches/{match_id}`, `GET /api/matches/{match_id}/balls`, `GET /api/matches/{match_id}/commentary`, `GET/POST /api/matches/{match_id}/predictions`, `GET /api/matches/{match_id}/leaderboard`, `GET /api/leaderboard`, `GET/POST /api/matches/{match_id}/chat`, `POST /api/matches/{match_id}/ask` (JWT) |
| **Platform & Ask AI** | `GET /api/platform/series`, `/teams`, `/players`, `/statistics`, `/player-photos`, `/capabilities`, `/search`, `POST /api/platform/ai/ask` (JWT) |
| **WebSocket** | `WS /ws?matchId=<id>&since=<seq>&ticket=<single-use-ticket>` |

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## Cricket Data Attribution

- Live cricket fixtures, scores, and available player scorecards in production are powered by **[SportScore](https://sportscore.com/)** (`CRICKET_DATA_PROVIDER=sportscore`), attributed clearly throughout the UI.
- Optional fallback integration supports **[CricketData.org](https://cricketdata.org/)** (`CRICKET_DATA_PROVIDER=cricketdata`) with Redis-backed atomic daily quota protection.
- AI moderation, demo delivery commentary, and optional Ask AI phrasing run strictly server-side via **Google Gemini**.

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## Contributing

Contributions, bug reports, and thoughtful improvements are welcome:

1. Fork the repository and create a descriptive feature branch from `main`.
2. Keep changes strictly scoped and preserve honest data labels (never invent scores, stats, or commentary).
3. Never commit `.env` files, API keys, passwords, or service credentials.
4. Run relevant backend (`pytest`) and frontend (`vitest`, `npm run typecheck`, `npm run build`) checks before opening a pull request.
5. Open a pull request describing the motivation, changes made, and verification results.

<p align="center">
  <img src="docs/assets/section-divider.svg" alt="" width="100%" />
</p>

## Author

<div align="center">
  <h3>Developed by Dineshkumar M</h3>
  <p>
    GitHub: <a href="https://github.com/dinesh37518">@dinesh37518</a>
    &nbsp;&middot;&nbsp;
    Repository: <a href="https://github.com/dinesh37518/krikbuzz-live">dinesh37518/krikbuzz-live</a>
  </p>
</div>
