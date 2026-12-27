# Krikbuzz Live

**Feel the Cricket. Live the Moment.**

A full-stack real-time cricket match centre unifying live scores, player scorecards, match exploration, moderated fan chat, gap-free WebSocket delivery streams, over predictions, and grounded Gemini AI insights — backed by FastAPI, React, TypeScript, Supabase PostgreSQL, and Upstash Redis.

[![React](https://img.shields.io/badge/React-19.3-61DAFB?logo=react&logoColor=white)](https://react.dev/)
[![TypeScript](https://img.shields.io/badge/TypeScript-7.1-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![Vite](https://img.shields.io/badge/Vite-8.4-646CFF?logo=vite&logoColor=white)](https://vite.dev/)
[![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-4.3-06B6D4?logo=tailwindcss&logoColor=white)](https://tailwindcss.com/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.140-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Python](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Supabase-336791?logo=postgresql&logoColor=white)](https://supabase.com/)
[![Redis](https://img.shields.io/badge/Redis-Upstash-DC382D?logo=redis&logoColor=white)](https://upstash.com/)
[![Google Gemini](https://img.shields.io/badge/AI-Google_Gemini-8B5CF6)](https://ai.google.dev/)

- **Author:** Dineshkumar M
- **Repository:** https://github.com/dinesh37518/krikbuzz-live
- **Branch:** `main`
- **Deployment Status:** Local development verified — not yet deployed to Render or Vercel

---

## Project Overview

Cricket fans following live matches often juggle disconnected tabs for team scores, individual player scorecards, match discovery, discussions, and predictions, while flaky connections cause missed updates or stale displays.

**Krikbuzz Live** solves this with a single dark-glassmorphism cricket platform engineered around strict truthfulness and durability:

- **No fabricated cricket data** — missing player lines, tosses, venues, timestamps, or prose commentary remain honestly unavailable rather than invented.
- **Database as source of truth** — internal match scores, wickets, overs, and run rates derive strictly from persisted ball rows, while external matches persist monotonically with fencing tokens.
- **Provider-agnostic architecture** — supports both **SportScore** (public JSON API, no API key required) and **CricketData.org** (default in `config.py`, `100 hits/day` free tier) with automatic provider-aware listing visibility and non-destructive historical preservation.
- **Intended audience** — cricket fans following live fixtures, developers evaluating full-stack real-time systems, and technical interviewers/jury reviewers inspecting production-grade synchronization, caching, security, and AI grounding.

---

## Key Features

| Feature | Status | Details |
| --- | --- | --- |
| **Live Cricket Scores** | Implemented | Automatic backend sync every `60s` (SportScore) or quota-aware interval (CricketData) with strict freshness indicators (`FRESH`, `DELAYED`, `STALE`, `UNKNOWN`) and IST (`Asia/Kolkata`) timestamps |
| **Live Match Discovery & Filters** | Implemented | Home, Live Scores (`/live`), Schedule (`/schedule`), Results (`/results`), and Match Explorer (`/explore`) with status, format (`TEST`, `ODI`, `T20`, `T10`, `LIST_A`, `OTHER`), category, women's, tournament, and date filters |
| **Match Details & Scorecards** | Implemented | Dedicated Real Match Centre (`/cricket/:matchId`) and internal Match Centre (`/matches/:matchId`) with `Full Scorecard`, `Batting`, `Bowling`, and honest lag notices showing IST scorecard update times |
| **Individual Player Batting & Bowling Stats** | Implemented | Normalized batting/bowling tables persisted in `external_match_scorecards` with durable PostgreSQL sequence fencing (`0013`) and SportScore-isolated pacing (`20s` global spacing, `90s` per-match live cooldown) |
| **Search & Series / Teams / Players** | Implemented | Zero-provider-hit search (`/api/platform/search`), canonical franchise registry (IPL, BBL, PSL, SA20, CPL, The Hundred, ILT20), series pages, team profiles, player profiles, and cached-sample statistics |
| **Provider-Aware Visibility Policy** | Implemented | Excludes inactive-provider `live`/`unknown` records (and overdue/stale inactive fixtures) from public listings, search, and Ask AI while preserving historical `completed`/`abandoned` records and direct `/api/global/matches/{id}` lookup |
| **Moderated Live Match Chat** | Implemented | Separate internal (`chat_messages`) and external (`external_match_chat_messages`) match chats with fail-closed AI moderation, Redis sliding-window rate limiting (`5` msgs / `10s`), admin review queue, and dual-cursor (`seq` + `moderation_rev`) reconciliation |
| **Structured Match Updates & Commentary** | Implemented (Scoped) | External matches record persisted score/status snapshot changes in `external_match_updates` (**not** prose ball-by-ball commentary). Internal/`demo` matches stream async Gemini one-line commentary on committed deliveries |
| **Ask AI (Grounded Match & Schedule Assistant)** | Implemented | `POST /api/platform/ai/ask` handles deterministic IST schedule lookups (`"What are today's matches?"`, `"tomorrow"`, `"yesterday"`, tournament filters) with **zero Gemini calls**, and strictly grounded deterministic match analytics phrased optionally by Gemini; `POST /api/matches/{id}/ask` answers match-specific questions |
| **Analytics & Visuals** | Implemented | Worm, Manhattan, Run Rate (CRR/RRR), Phase Breakdown, Wicket Timeline, Partnerships, and Boundary Distribution when supported by underlying data |
| **Predictions, Leaderboards & Admin Console** | Implemented | Bucket predictions (`0-5`, `6-10`, `11+`, scoring `10`/`3`/`0`), match/global leaderboards, and admin-only operational diagnostics, manual refresh, scorecard fetch, and moderation queues |
| **WebSocket Real-Time Updates** | Implemented | Single-use ticket auth (`/api/auth/ws-ticket`), gap-free `sequence_number` replay, Redis Pub/Sub cross-instance fan-out, and automatic frontend polling recovery |

> **Important honesty note on commentary:** Neither CricketData.org's free tier nor SportScore provides continuous prose ball-by-ball textual commentary for live external matches. Krikbuzz Live clearly separates structured score/status snapshot updates (`Match Updates` tab) from delivery commentary, and generates Gemini one-line commentary strictly for persisted internal/`demo` deliveries.

---

## Screenshots

> Screenshot assets are not yet captured in the repository. Add verified local captures under `docs/screenshots/` and replace the placeholders below before final presentation.

| View | Placeholder |
| --- | --- |
| Home / Live Match Discovery | `_Screenshot placeholder — docs/screenshots/home.png_` |
| Live Match Centre & Player Scorecard | `_Screenshot placeholder — docs/screenshots/match-centre.png_` |
| Live Match Chat & Match Updates | `_Screenshot placeholder — docs/screenshots/chat-updates.png_` |
| Ask AI Schedule & Match Q&A | `_Screenshot placeholder — docs/screenshots/ask-ai.png_` |
| Match Explorer & Analytics | `_Screenshot placeholder — docs/screenshots/explore-analytics.png_` |

---

## Technology Stack

| Layer | Technologies | Purpose |
| --- | --- | --- |
| **Frontend** | React 19, TypeScript 7, Vite 8, Tailwind CSS 4, React Router 7, Lucide icons | Responsive dark-glassmorphism SPA, routing, live polling hooks, charts, and chat UI |
| **Backend** | Python 3.14 (3.11+ supported), FastAPI 0.140, Uvicorn 0.51, Pydantic v2, Pydantic Settings, SQLAlchemy 2.0, `psycopg2-binary`, `httpx` | Typed REST/WebSocket API, background sync workers, normalization, and provider HTTP clients |
| **Database** | Supabase PostgreSQL (migrations `0001`–`0013` applied) | Durable source of truth for users, matches, deliveries, commentary, predictions, chat, external matches, fenced scorecards, and sync state |
| **Cache & Real-Time** | Upstash Redis (`redis-py` async TLS TCP), FastAPI WebSockets | Leader election/fencing, shared quota Lua scripts, WS Pub/Sub, single-use tickets, JWT revocation, cooldowns, and rate limiting |
| **Cricket Providers** | **SportScore** (`/api/v1/cricket/live/`, `/fixtures/`, `/match/`, `/search/`) and **CricketData.org** (`/v1/cricScore`, `/matches`, `/match_scorecard`) | Real-world match scores, schedules, and player scorecards (configurable via `CRICKET_DATA_PROVIDER`) |
| **AI Integration** | Google Gemini API (backend-only via `httpx`, default `gemini-3.5-flash-lite`) | Non-blocking delivery commentary (`demo`), fail-closed chat moderation, and optional phrasing over backend-verified Ask AI facts |
| **Security & Auth** | Argon2 (`argon2-cffi`), HS256 JWT (`PyJWT`), server-side token revocation | Password hashing, bearer auth, role guards (`fan`/`admin`), and fail-closed startup checks |
| **Testing & Tooling** | `pytest`, `vitest`, Testing Library, `jsdom`, `tsc --noEmit` | Unit, integration, regression, component, typecheck, and production build checks |

---

## System Architecture

```mermaid
flowchart LR
    U["User Browser"] --> FE["React + TypeScript SPA (Vite)"]
    FE -->|"REST (JSON, no-store on live reads)"| API["FastAPI Backend"]
    FE -->|"WS /ws (single-use ticket)"| WS["WebSocket Hub"]

    subgraph Providers["External Cricket Providers"]
        SS["SportScore Public API"]
        CD["CricketData.org API"]
    end

    API --> SYNC["CricketDataSyncService + Leader Coordinator"]
    SYNC -->|"Scheduled /live & /match fetches"| Providers
    Providers --> NORM["Strict Normalizers + Status Validator + Provider Visibility Gate"]
    NORM --> PG[("Supabase PostgreSQL")]
    NORM --> RD[("Upstash Redis")]

    SYNC --> RD
    SYNC --> PG
    API --> PG
    API --> RD
    RD <-->|"Pub/Sub, Locks, Rate Limits, Tickets"| WS
    WS -->|"Live Events & Replay"| FE

    API -->|"Deterministic Facts / Moderation"| AI["Google Gemini API (Backend Only)"]
    AI --> API
```

For deeper sequence diagrams (live sync, scorecard fencing, Ask AI, and WS reconnection), see [walkthrough.md](walkthrough.md).

---

## Project Directory Structure

```text
krikbuzz-live/
├── backend/
│   ├── app/
│   │   ├── api/                 # auth, engagement, global_cricket, health, matches, platform, router, dependencies
│   │   ├── core/                # config, redis, security, timezone (Asia/Kolkata IST)
│   │   ├── db/                  # base, session, migrations runner
│   │   ├── models/              # SQLAlchemy ORM models (users, teams, matches, innings, balls, chat, external_*)
│   │   ├── schemas/             # Pydantic request/response contracts (incl. cricket_data, platform, engagement)
│   │   ├── services/            # ai_match, ask_match_retrieval, chat, external_chat, external_updates, gemini,
│   │   │                        # cricket_analytics, innings_summary, matches, predictions, scorecard
│   │   │   └── cricket_data/    # base, cache_service, coordinator, normalizer, persistence, platform_service,
│   │   │                        # player_media, provider_client, registry, sportscore_client,
│   │   │                        # sportscore_normalizer, status_validator, sync_service
│   │   ├── websocket/           # hub (Redis Pub/Sub + replay), tickets, ws endpoint
│   │   ├── workers/             # commentary worker, demo simulator worker
│   │   └── main.py              # FastAPI app factory & lifespan orchestration
│   ├── tests/                   # pytest unit, integration, and regression suites
│   ├── .env.example
│   ├── .python-version
│   └── requirements.txt
├── frontend/
│   ├── public/                  # Static branding & favicon assets
│   ├── src/
│   │   ├── components/          # BrandLogo, BrandFooter, GlobalMatchCard, ExternalMatchChatPanel,
│   │   │                        # CricketAnalytics, CricketEntityMedia, InningsSummaryCard, Navbar,
│   │   │                        # ProtectedRoute, ProviderAttribution, ChatEventCard
│   │   ├── context/             # AuthContext
│   │   ├── data/                # playerPhotosManifest.json
│   │   ├── hooks/               # useAutoRefresh, useRecoveryPoll, useMatchSocket
│   │   ├── pages/               # HomePage, LiveScoresPage, MatchExplorerPage, RealMatchCentrePage,
│   │   │                        # MatchCentrePage, SeriesPage, TeamsPlayersPages, StatisticsRankingsPages,
│   │   │                        # AskMatchAiPage, LeaderboardPage, AdminPage, AuthPage, NewsVideosPages
│   │   ├── services/            # api.ts, cricketIdentity.ts
│   │   ├── styles/              # index.css (Tailwind & glassmorphism tokens)
│   │   ├── types/               # api.ts
│   │   ├── utils/               # chatTimeline.ts, dateTimeIst.ts, liveMatchMerge.ts
│   │   ├── App.tsx              # Client-side routes
│   │   └── main.tsx
│   ├── tests/                   # Vitest + Testing Library tests
│   ├── .env.example
│   ├── index.html
│   ├── package.json
│   ├── tsconfig.json
│   ├── vercel.json              # SPA rewrites & security headers
│   └── vite.config.ts
├── database/
│   ├── migrations/              # SQL migrations 0001 through 0013
│   └── seed/                    # 0001_demo_match.sql
├── docs/                        # Phase reports, architecture docs & operations/redis-fencing-recovery.md
├── .gitignore
├── ARCHITECTURE.md
├── render.yaml                  # Render backend service blueprint
├── walkthrough.md               # In-depth technical walkthrough
└── README.md
```

---

## Installation & Local Development

### Prerequisites

- **Python 3.11+** (development environment uses Python `3.14.3`)
- **Node.js 20+** and **npm**
- **Git**
- Optional (for full persistence, coordination, and AI): Supabase PostgreSQL URL, Upstash Redis TLS URL, Gemini API key, and (only if using CricketData.org) CricketData API key. **SportScore requires no API key.**

### 1. Clone the Repository

```bash
git clone https://github.com/dinesh37518/krikbuzz-live.git
cd krikbuzz-live
```

### 2. Backend Setup

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Edit backend/.env with your own values (never commit backend/.env)
```

On macOS/Linux:

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Optional database migration & seed commands (when `DATABASE_URL` is configured):

```powershell
python -m app.db.migrations status
python -m app.db.migrations migrate
python -m app.db.migrations seed
```

Start the backend server (recommended single worker without reload for stable background scheduling):

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

For quick reload during isolated API edits:

```powershell
uvicorn app.main:app --reload --port 8000
```

### 3. Frontend Setup

In a second terminal:

```powershell
cd frontend
npm install
Copy-Item .env.example .env
npm run dev
```

### Local Development URLs

| Service | URL |
| --- | --- |
| Frontend SPA | `http://localhost:5173` |
| Backend API root | `http://127.0.0.1:8000` |
| Interactive OpenAPI docs | `http://127.0.0.1:8000/docs` |
| Readiness probe | `http://127.0.0.1:8000/api/health/ready` |
| WebSocket endpoint | `ws://127.0.0.1:8000/ws` |

---

## Environment Variables

Copy `backend/.env.example` → `backend/.env` and `frontend/.env.example` → `frontend/.env`. Never place backend secrets inside `VITE_*` variables or commit real `.env` files.

### Frontend (`frontend/.env.example`)

| Name | Required | Purpose | Safe Example |
| --- | --- | --- | --- |
| `VITE_API_BASE_URL` | Yes | Backend HTTP base URL | `http://localhost:8000` |
| `VITE_WS_BASE_URL` | Yes | Backend WebSocket base URL | `ws://localhost:8000` |

### Backend (`backend/.env.example`)

| Name | Required | Purpose | Safe Example / Default |
| --- | --- | --- | --- |
| `APP_ENV` | No | Runtime environment (`development`, `staging`, `production`) | `development` |
| `API_V1_PREFIX` | No | Versioned health router prefix | `/api/v1` |
| `CORS_ORIGINS` | Yes (prod) | Comma-separated allowed frontend origins | `http://localhost:5173` |
| `SECRET_KEY` | Yes (auth) | HS256 JWT signing key (`>= 32` chars, backend-only) | `<RANDOM_48_BYTE_SECRET>` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | No | JWT access token lifetime in minutes | `60` |
| `DATABASE_URL` | Yes (DB) | Supabase PostgreSQL connection string (`sslmode=require`) | `postgresql://postgres.<REF>:<PASSWORD>@<HOST>:5432/postgres?sslmode=require` |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | No | SQLAlchemy pool sizing | `5` / `5` |
| `DB_POOL_TIMEOUT_SECONDS` / `DB_POOL_RECYCLE_SECONDS` / `DB_CONNECT_TIMEOUT_SECONDS` | No | SQLAlchemy timeouts & recycling | `10` / `1800` / `5` |
| `REDIS_URL` | Yes (prod/staging/multi-worker) | Upstash Redis TLS TCP URL | `rediss://default:<TOKEN>@<HOST>:6379` |
| `REDIS_CONNECT_TIMEOUT_SECONDS` / `REDIS_SOCKET_TIMEOUT_SECONDS` | No | Async Redis timeouts | `5` / `5` |
| `GEMINI_API_KEY` | Optional | Google Gemini API key (backend-only; enables AI commentary, live chat moderation, and optional Ask AI phrasing) | `<YOUR_GEMINI_API_KEY>` |
| `GEMINI_MODEL` / `GEMINI_TIMEOUT_SECONDS` | No | Gemini model & request timeout | `gemini-3.5-flash-lite` / `8` |
| `SIMULATOR_ENABLED` | No | Internal `demo` match ball simulator (`config.py`: `true`; `render.yaml`: `false`) | `false` |
| `SIMULATOR_INTERVAL_SECONDS` / `SIMULATOR_MAX_RETRIES` / `SIMULATOR_RETRY_DELAY_SECONDS` | No | Simulator cadence & retry settings | `3` / `3` / `0.5` |
| `COMMENTARY_ENABLED` / `COMMENTARY_QUEUE_SIZE` / `COMMENTARY_MAX_RETRIES` / `COMMENTARY_RETRY_DELAY_SECONDS` | No | Async commentary worker bounds | `true` / `100` / `3` / `0.5` |
| `WS_TICKET_TTL_SECONDS` / `WS_CLIENT_QUEUE_SIZE` / `WS_MAX_CONNECTIONS` / `WS_HEARTBEAT_SECONDS` | No | WebSocket ticket, queue, connection cap, and heartbeat | `30` / `128` / `200` / `25` |
| `ASK_RATE_LIMIT_PER_MINUTE` | No | Per-user Ask AI rate limit | `15` |
| `CHAT_RATE_LIMIT_PER_MINUTE` / `CHAT_RATE_LIMIT_MAX_MESSAGES` / `CHAT_RATE_LIMIT_WINDOW_SECONDS` | No | Chat rate-limit window (`5` msgs / `10s` Lua script) | `12` / `5` / `10` |
| `CRICKET_DATA_PROVIDER` | No | Active external provider (`cricketdata` or `sportscore`) | `cricketdata` *(use `sportscore` for key-free public feed)* |
| `CRICKET_DATA_API_KEY` | Only for `cricketdata` | CricketData.org API key (backend-only; preserved for rollback) | `<YOUR_CRICKETDATA_API_KEY>` |
| `CRICKET_DATA_BASE_URL` / `CRICKET_DATA_TIMEOUT_SECONDS` | No | CricketData endpoint base URL & timeout | `https://api.cricapi.com/v1` / `10` |
| `SPORTSCORE_BASE_URL` / `SPORTSCORE_USER_AGENT` / `SPORTSCORE_TIMEOUT_SECONDS` | No | SportScore settings (defined in `config.py`) | `https://sportscore.com` / `KrikbuzzLive/1.0` / `10` |
| `CRICKET_SYNC_ENABLED` | No | Enable background external cricket synchronization | `true` |
| `CRICKET_LIVE_REFRESH_INTERVAL_SECONDS` | No | Live refresh cadence (`config.py`: `60`; `render.yaml`: `300`) | `60` |
| `CRICKET_LIVE_LOW_QUOTA_INTERVAL_SECONDS` / `CRICKET_LIVE_CRITICAL_QUOTA_INTERVAL_SECONDS` | No | Backwards-compat quota interval settings | `900` / `1800` |
| `CRICKET_MIN_RESERVE_HITS` / `CRICKET_SCORECARD_HIT_COST` / `CRICKET_SCORECARD_MIN_REMAINING_HITS` | No | CricketData quota protection | `0` (`config.py`), `5` (`.env.example`/`render.yaml`) / `10` / `10`–`15` |
| `CRICKET_LIVE_FRESH_SECONDS` / `CRICKET_LIVE_DELAYED_SECONDS` | No | Backend fetch-age freshness thresholds | `150` / `360` |
| `CRICKET_FIXTURE_SYNC_INTERVAL_SECONDS` / `CRICKET_COMPLETED_SYNC_INTERVAL_SECONDS` / `CRICKET_MANUAL_REFRESH_COOLDOWN_SECONDS` | No | Secondary sync intervals & manual refresh cooldown | `21600` / `3600` / `120` |

---

## API Documentation

### Health & Metadata

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/` | Public | Service metadata |
| `GET` | `/api/health` | Public | Lightweight liveness check |
| `GET` | `/api/health/ready` | Public | Readiness check (`200` when PostgreSQL connected, `503` otherwise) |
| `GET` | `/api/v1/health` | Public | Detailed dependency statuses (`database`, `redis`) |

### Authentication (`/api/auth`)

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `POST` | `/api/auth/signup` | Public | Register a new fan account (Argon2 hash) |
| `POST` | `/api/auth/login` | Public | Authenticate and issue HS256 JWT |
| `GET` | `/api/auth/me` | Bearer JWT | Return current authenticated user profile |
| `POST` | `/api/auth/logout` | Bearer JWT | Revoke active JWT server-side |
| `POST` | `/api/auth/ws-ticket` | Bearer JWT | Issue single-use short-lived WebSocket ticket |

### Global Cricket Data & External Match Features

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/api/global/status` | Public | Sanitized provider health, attribution, active-provider stale/live counts |
| `GET` | `/api/global/diagnostics` | Admin | Operational diagnostics including `active_provider_fresh_count`, `active_provider_stale_count`, `active_provider_unknown_count`, `inactive_provider_stale_count`, `inactive_provider_excluded_count` |
| `POST` | `/api/global/refresh` | Admin | Cooldown-guarded manual live sync trigger |
| `GET` | `/api/global/matches` | Public | Filtered/paginated match listings (`status`, `include_stale_live`, `category`, `format`, `country`, `tournament`, `date`, `date_from`, `date_to`, `q`, `page`, `page_size`) with provider-aware visibility |
| `GET` | `/api/global/matches/{match_id}` | Public | Direct match metadata lookup (preserves access to historical/inactive records) |
| `GET` | `/api/matches/{match_id}/scorecard` | Public | Cached unified scorecard (`Cache-Control: no-store`, never spends provider quota) |
| `POST` | `/api/matches/{match_id}/scorecard/fetch` | Admin | Fenced on-demand provider scorecard fetch |
| `GET` | `/api/matches/{match_id}/analytics` | Public | Match analytics derived strictly from persisted/cached data |
| `GET` | `/api/global/matches/{match_id}/updates` | Public | Persisted external score/status snapshot updates |
| `GET` | `/api/global/matches/{match_id}/chat` | Public (fans see approved) / Admin (all states) | Dual-cursor (`after_seq`, `after_mod_rev`) external match chat history |
| `POST` | `/api/global/matches/{match_id}/chat` | Bearer JWT | Rate-limited, fail-closed moderated external match chat post |
| `PATCH` | `/api/global/matches/{match_id}/chat/{message_id}` | Admin | Audited external chat moderation action |
| `GET` | `/api/global/chat/moderation/queue` | Admin | External match chat moderation review queue |

### Internal / Demo Matches, Predictions & Leaderboards

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/api/matches` | Public | Persisted internal match summaries |
| `GET` | `/api/matches/{match_id}` | Public | Match detail with derived innings scorecards |
| `GET` | `/api/matches/{match_id}/balls` | Public | Ordered delivery ledger (`since` cursor) |
| `POST` | `/api/matches/{match_id}/simulate` | Admin | Step internal `demo` simulator |
| `GET` | `/api/matches/{match_id}/commentary` | Public | Persisted AI commentary rows for internal match |
| `POST` | `/api/matches/{match_id}/ask` | Bearer JWT | Match-scoped grounded Q&A |
| `GET` / `POST` | `/api/matches/{match_id}/innings/{innings_number}/summary` | Public / Admin | Stored or generated innings summary |
| `GET` / `POST` | `/api/matches/{match_id}/predictions` | Bearer JWT | User's bucket predictions (`0-5`, `6-10`, `11+`) |
| `GET` | `/api/matches/{match_id}/leaderboard` | Public | Per-match prediction rankings |
| `GET` | `/api/leaderboard` | Public | Global prediction rankings |
| `GET` / `POST` | `/api/matches/{match_id}/chat` | Bearer JWT | Internal match chat history & moderated submission |
| `PATCH` | `/api/matches/{match_id}/chat/{message_id}` | Admin | Internal chat moderation action |
| `GET` | `/api/admin/moderation/queue` & `/api/admin/overview` | Admin | Moderation queue & system overview |

### Platform Discovery, Search & Ask AI (`/api/platform`)

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/api/platform/capabilities` | Public | Provider capabilities, conflicts, and coverage warnings |
| `GET` | `/api/platform/series` & `/api/platform/series/{series_id}` | Public | Series summaries and detail |
| `GET` | `/api/platform/teams` & `/api/platform/teams/{team_id}` | Public | Canonical franchise & observed team directory/profiles |
| `GET` | `/api/platform/players` & `/api/platform/players/{player_id}` | Public | Players derived from cached scorecards |
| `GET` | `/api/platform/player-photos` | Public | Open-licensed player photo manifest with attribution |
| `GET` | `/api/platform/statistics` | Public | Aggregated batting/bowling statistics from cached scorecards |
| `GET` | `/api/platform/rankings`, `/news`, `/videos` | Public | Honest unavailable payloads (no licensed feeds connected) |
| `GET` | `/api/platform/search` | Public | Unified zero-provider-hit search across matches, series, teams, players |
| `POST` | `/api/platform/ai/ask` | Bearer JWT | Deterministic IST schedule queries + grounded match-aware Q&A |

### WebSocket Endpoint

- **`WS /ws?matchId=<id>&since=<seq>&ticket=<single-use-ticket>`** — replays missed sequence numbers on reconnect, streams live events (`ball`, `commentary`, `chat`, `match_update`), sends heartbeats, and fans out across instances via Redis Pub/Sub.

---

## Database & Data Flow

Migrations **`0001`–`0013`** are applied in order on Supabase PostgreSQL:

| Migration Range | Core Tables / Changes |
| --- | --- |
| `0001`–`0003` | `users`, `teams`, `matches`, `innings`, `balls`, indexes, player tracking |
| `0004`–`0006` | `ball_commentary`, `predictions` (bucket scoring), `chat_messages` |
| `0007` | `external_matches`, `external_match_scorecards`, `cricket_sync_state` |
| `0008` | `innings_summaries` |
| `0009`–`0010` | `cricket_sync_state.quota_utc_day` & `leader_fence` monotonic fencing |
| `0011` | `chat_messages` sequence & `moderation_rev` reconciliation |
| `0012` | `external_match_updates` and `external_match_chat_messages` |
| `0013` | `external_match_scorecards.scorecard_fence` and durable sequence `public.external_match_scorecards_fence_seq` |

- **PostgreSQL** is the permanent source of truth; **Upstash Redis** handles ephemeral coordination (leader lease, fencing counter, quota Lua scripts, Pub/Sub, single-use WS tickets, rate limits, JWT revocation, cooldowns, and scorecard locks).
- See [docs/operations/redis-fencing-recovery.md](docs/operations/redis-fencing-recovery.md) if Redis ever loses the `leader-fence` key.

---

## Testing

### Backend (`pytest`)

Run focused active suites from `backend/`:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_provider_visibility_policy.py tests/test_live_freshness_and_stale_fix.py tests/test_continuous_live_engine.py tests/test_sportscore_integration.py tests/test_key_rotation_and_scorecard_pacing.py tests/test_bugfixes_scorecard_and_live_filter.py tests/test_scorecard.py tests/test_matches_api.py tests/test_ask_ai_schedule.py tests/test_websocket.py tests/test_phase107_branding_franchises.py tests/test_phase108_analytics_coverage.py -q
```

### Frontend (`vitest`, `tsc`, `vite build`)

From `frontend/`:

```powershell
npx vitest run tests/StaleIndicatorRegression.test.tsx tests/AskAiSchedule.test.tsx tests/ContinuousLiveEngine.test.tsx tests/ScorecardAndLiveFilterRegression.test.tsx tests/SportScoreAttribution.test.tsx tests/HomePage.test.tsx tests/apiConfig.test.ts tests/Phase103Integrity.test.tsx tests/Phase105SearchFallback.test.tsx tests/Phase108AnalyticsCleanup.test.tsx
npm run typecheck
npm run build
```

> **Test suite status note:** The active frontend suites (`10/10` files, `35/35` tests), `typecheck`, `vite build`, and active backend suites above pass. Some older Phase 10.x frontend tests and 9 legacy backend tests (`test_global_cricket.py`, `test_phase103_verified_data.py`, `test_phase105_search_scorecards.py`, `test_phase109_ist_demo_removal.py`) carry outdated contract assertions (e.g., pre-leader sync expectations and `__new__()` test fixtures) and are tracked separately.

---

## Deployment Guide

> **Not yet deployed.** The steps below reflect the actual repository files (`render.yaml` and `frontend/vercel.json`).

### Backend — Render

The repository includes a Render Blueprint in [render.yaml](render.yaml).

| Setting | Value |
| --- | --- |
| **Root Directory** | `backend` |
| **Runtime** | Python (`3.14.3` via `PYTHON_VERSION` / `backend/.python-version`) |
| **Build Command** | `pip install -r requirements.txt` |
| **Start Command** | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` |
| **Health Check Path** | `/api/health/ready` |
| **Required Secrets (`sync: false`)** | `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `CORS_ORIGINS`, `GEMINI_API_KEY`, `CRICKET_DATA_API_KEY` (if using `cricketdata`) |

Notes:
- Keep **single worker** unless `REDIS_URL` is configured and `WEB_CONCURRENCY` / `UVICORN_WORKERS` is explicitly set (startup fails closed without Redis in `production` / `staging` / multi-worker mode).
- Set `CORS_ORIGINS` to your exact Vercel HTTPS origin (no trailing slash).
- `render.yaml` currently sets `CRICKET_DATA_PROVIDER=cricketdata` and `CRICKET_LIVE_REFRESH_INTERVAL_SECONDS=300` to conserve CricketData's `100 hits/day` quota; change `CRICKET_DATA_PROVIDER` to `sportscore` in Render if deploying with SportScore.

### Frontend — Vercel

The repository includes SPA routing and security headers in [frontend/vercel.json](frontend/vercel.json).

| Setting | Value |
| --- | --- |
| **Root Directory** | `frontend` |
| **Framework Preset** | Vite |
| **Build Command** | `npm run build` (`tsc --noEmit && vite build`) |
| **Output Directory** | `dist` |
| **Environment Variables** | `VITE_API_BASE_URL=https://<your-render-backend-host>` and `VITE_WS_BASE_URL=wss://<your-render-backend-host>` |

`frontend/vercel.json` automatically configures `/(.*) -> /index.html` SPA fallback rewrites and security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Strict-Transport-Security`).

---

## Security & Reliability

- **Secret isolation** — API keys, database credentials, Redis tokens, and JWT secrets remain strictly backend-only (`SecretStr`), stripped from provider payloads and redacted from logs/exceptions.
- **Auth & session safety** — Argon2 password hashing, HS256 JWT (`>= 32` chars), server-side logout revocation, single-use WebSocket tickets, and strict admin role guards.
- **Fail-closed moderation & Redis enforcement** — AI chat moderation fails closed to `pending_review` (`503`) if Gemini is unavailable; production/staging startup fails closed without Redis.
- **Monotonic persistence & fencing** — PostgreSQL enforces `leader_fence` (`0010`) and durable sequence-allocated `scorecard_fence` (`0013`), plus non-regressive progress guards (`_has_active_second_innings_play`, `is_regressive_live_snapshot`) so older payloads never overwrite newer scores or scorecards.
- **Freshness honesty & resilience** — Staleness is computed from `last_provider_fetch_at` (never falsified by missing `provider_updated_at`), HTTP `429` / `Retry-After` cooldowns are respected, and frontend polling uses bounded backoff and in-place merges without requiring reloads.

---

## Future Improvements

- Fix the Ask AI `"Show today's live matches."` filter edge case (combining `"today"` + `"live"` currently returns all statuses for today).
- Refresh the 9 legacy backend tests and outdated Phase 10.x frontend contract tests to match current distributed-leader and branding contracts.
- Add genuine licensed feeds for rankings, news, videos, and prose ball-by-ball commentary if budget permits.
- Add code splitting in Vite to reduce the main JS bundle chunk size warning (`~586 kB`).
- Add automated end-to-end Playwright smoke checks and production deployment monitoring once Render/Vercel services are provisioned.

---

## Author

**Dineshkumar M**
- GitHub: [@dinesh37518](https://github.com/dinesh37518)
- Project Repository: https://github.com/dinesh37518/krikbuzz-live

Acknowledgements: Live match data powered by [SportScore](https://sportscore.com/) and optional [CricketData.org](https://cricketdata.org/) integration; AI assistance powered by Google Gemini; infrastructure built with Supabase PostgreSQL and Upstash Redis.
