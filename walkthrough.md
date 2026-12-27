# Krikbuzz Live — Technical Walkthrough

**Author:** Dineshkumar M
**Repository:** https://github.com/dinesh37518/krikbuzz-live
**Branch:** `main`

---

## 1. Introduction

This walkthrough explains how **Krikbuzz Live** works end to end — from background cricket provider polling and PostgreSQL fenced persistence to real-time WebSocket fan-out, moderated chat, grounded Ask AI schedule retrieval, and the React/TypeScript frontend. Every path, module, function name, and behavior documented here corresponds directly to the repository source code.

For quick setup, environment variables, API tables, and Render/Vercel deployment checklists, see [README.md](README.md).

---

## 2. Project Objectives

1. **Trustworthy live cricket data** — display verified live scores and player scorecards without fabricating missing numbers, players, dismissals, timestamps, or prose commentary.
2. **Continuous automatic updates** — keep scores, scorecards, and chat updated automatically without requiring page reloads or manual refreshes.
3. **Provider independence & rollback safety** — support both SportScore (no API key) and CricketData.org (`100 hits/day` free tier) cleanly behind `CricketDataProvider`, keeping historical records preserved on provider switches.
4. **Durability & multi-instance safety** — enforce PostgreSQL as the source of truth using Redis leader leases, monotonic fencing tokens, and durable database sequences.
5. **Grounded AI** — use Google Gemini strictly where it adds safe value (non-blocking delivery commentary for `demo`, fail-closed chat moderation, optional phrasing of verified facts) and answer straightforward schedule queries deterministically without LLM calls.

---

## 3. Overall System Architecture

```mermaid
flowchart TB
    subgraph Client["Frontend (React 19 + TypeScript + Vite)"]
        UI["Pages: Home, Live, Schedule, Results, Explore, Match Centre, Ask AI"]
        Hooks["useAutoRefresh + useRecoveryPoll + useMatchSocket"]
        Merge["liveMatchMerge.ts + dateTimeIst.ts + chatTimeline.ts"]
    end

    subgraph Backend["FastAPI Backend (backend/app)"]
        Routers["API Routers (/api, /api/v1, /ws)"]
        Sync["CricketDataSyncService"]
        Coord["CricketDataCoordinator"]
        Ask["ask_match_retrieval.py"]
        Chat["chat.py & external_chat.py"]
        Comm["CommentaryWorker & DemoSimulatorWorker"]
        Hub["LiveEventHub (WebSocket Replay + Pub/Sub)"]
    end

    subgraph Infra["Persistence & External Services"]
        PG[("Supabase PostgreSQL (0001-0013)")]
        RD[("Upstash Redis (TLS TCP)")]
        SS["SportScore API"]
        CD["CricketData.org API"]
        Gem["Google Gemini API"]
    end

    UI <--> Hooks
    Hooks --> Merge
    UI -->|"HTTP REST (no-store)"| Routers
    Hooks <-->|"WS /ws?ticket=..."| Hub

    Routers --> Sync
    Routers --> Ask
    Routers --> Chat
    Sync --> Coord
    Coord <--> RD
    Sync -->|"Active Provider"| SS
    Sync -->|"Rollback / Default"| CD
    Sync --> PG
    Sync --> RD
    Sync -->|"ExternalMatchUpdate"| Hub

    Comm --> PG
    Comm --> Gem
    Comm --> Hub
    Chat --> Gem
    Chat --> PG
    Chat --> RD
    Ask --> Sync
    Ask --> PG
    Ask -.->|"Optional phrasing only"| Gem
    Hub <--> RD
```

---

## 4. Frontend Architecture

Entry points: [frontend/src/App.tsx](frontend/src/App.tsx), [frontend/src/services/api.ts](frontend/src/services/api.ts), and [frontend/src/types/api.ts](frontend/src/types/api.ts).

### Routing & Pages
- Public discovery & reading: `/` (`HomePage`), `/live`, `/schedule`, `/results` (`LiveScoresPage`), `/explore` (`MatchExplorerPage`), `/series` and `/series/:seriesId` (`SeriesPage`), `/teams` and `/teams/:teamId`, `/players` and `/players/:playerId` (`TeamsPlayersPages`), `/statistics` (`StatisticsRankingsPages`), `/leaderboard` (`LeaderboardPage`).
- Public match centres: `/cricket/:matchId` (`RealMatchCentrePage` for external provider matches) and `/matches/:matchId` (`MatchCentrePage` for internal/`demo` matches). Visitors can read live scores, scorecards, updates, and approved chat without logging in.
- Authenticated / guarded surfaces: `/login`, `/signup` (`AuthPage`), `/ask-ai` (`AskMatchAiPage`), and `/admin` (`ProtectedRoute` with `requireAdmin` wrapping `AdminPage`).
- Unsupported feeds (`/rankings`, `/news`, `/videos`) redirect cleanly to `/` instead of rendering fabricated content.

### Automatic Refresh & Stale-Response Protection
- **`useAutoRefresh.ts`** polls backend cache endpoints only (never external providers), pauses when `document.hidden` is true, and avoids overlapping requests.
- **`useRecoveryPoll.ts`** recovers from temporary HTTP `500/502/503/504`, network failures, and `429` responses using bounded exponential backoff while respecting `Retry-After` cooldowns.
- **`liveMatchMerge.ts`** enforces strict legal-ball overs parsing (`parseOversToBalls`), monotonic CRR calculation (`computeCurrentRunRate`), and `mergeMatchSnapshot()` / `isIncomingMatchStale()` so older API payloads never overwrite newer scores or terminal states.
- **`dateTimeIst.ts`** converts all stored UTC ISO timestamps into `Asia/Kolkata` (`IST`) exclusively at presentation time.

### Shared Media & Attribution
- **`ProviderAttribution.tsx`** renders the active provider's required attribution (`Powered by SportScore` link or `Data powered by CricketData.org`).
- **`CricketEntityMedia.tsx`** and **`cricketIdentity.ts`** render verified franchise/team badges and attributed player photos from `playerPhotosManifest.json` with clean fallback initials.

---

## 5. Backend Architecture

Entry point: [backend/app/main.py](backend/app/main.py) (`create_app()` and `lifespan()`).

Startup order in `lifespan()`:
1. Load and validate `Settings` (`backend/app/core/config.py`) — calls `validate_production_redis()` (fails closed in `production`, `staging`, or multi-worker runs if `REDIS_URL` is absent).
2. Configure `live_event_hub` bounds (`ws_max_connections`, `ws_client_queue_size`).
3. Initialize `database_manager` (SQLAlchemy connection pool with graceful degradation if DB is unreachable).
4. Connect `redis_manager` (async `redis-py` TLS TCP) and start `live_event_hub`.
5. Start `commentary_worker` and (when `SIMULATOR_ENABLED=true`) `demo_simulator_worker`.
6. Restore cached matches, scorecards (recalculating progress safely via `_reconcile_restored_scorecard_progress()`), and sync state from PostgreSQL via `cricket_data_sync_service.restore_from_database()`.
7. Start `cricket_data_sync_service.start()` background loop.

Routers mounted in `backend/app/api/router.py`:
- `/api` → `public_health_router`, `auth`, `matches`, `engagement`, `global_cricket`, `platform`.
- `/api/v1` → versioned `health` router.
- Root → `/ws` WebSocket endpoint (`backend/app/websocket/ws.py`).

---

## 6. Cricket Provider Integration

All external providers implement `CricketDataProvider` in [backend/app/services/cricket_data/base.py](backend/app/services/cricket_data/base.py), selected by `build_cricket_provider()` in [backend/app/services/cricket_data/sync_service.py](backend/app/services/cricket_data/sync_service.py) using `CRICKET_DATA_PROVIDER`:

| Provider | Client & Normalizer | Auth & Quota | Observed Endpoints |
| --- | --- | --- | --- |
| **`sportscore`** | `sportscore_client.py`, `sportscore_normalizer.py` | No API key required (`User-Agent: KrikbuzzLive/1.0`); `hits_today=None`, `hits_limit=None`; respects HTTP `429` + `Retry-After` | `/api/v1/cricket/live/`, `/api/v1/fixtures/`, `/api/v1/match/`, `/api/v1/search/` |
| **`cricketdata`** (default in `config.py`) | `provider_client.py`, `normalizer.py` | Requires `CRICKET_DATA_API_KEY`; `100 hits/day` free tier; atomic Redis quota accounting & key-rotation scoping | `/v1/cricScore`, `/v1/matches`, `/v1/match_scorecard` |

Key isolation rule: SportScore never inherits CricketData quota pausing (`_is_telemetry_quota_provider()`), never triggers `paused_quota`, and keeps separate Redis cooldown/cache keys (`scorecard-auto-global-cooldown:sportscore`, `scorecard:sportscore:*`, `scorecard-auto-retry:sportscore:*`).

---

## 7. Live Match Synchronization Workflow

```mermaid
sequenceDiagram
    participant Loop as SyncService._run_loop()
    participant Coord as CricketDataCoordinator (Redis)
    participant Prov as Active Provider (SportScore / CricketData)
    participant Norm as Normalizer + is_regressive_live_snapshot()
    participant DB as Supabase PostgreSQL
    participant Hub as LiveEventHub

    Loop->>Coord: Acquire/renew leader lease (90s TTL, 30s renew, leader_fence)
    Coord-->>Loop: Lease + monotonic leader_fence
    Loop->>Prov: Fetch current live matches (60s SportScore / quota-aware CricketData)
    Prov-->>Loop: Raw JSON matches (or 429 + Retry-After cooldown)
    Loop->>Norm: Normalize strictly & validate status/identity
    Norm->>Norm: Reject regressive live snapshots (_has_active_second_innings_play guard)
    Norm-->>Loop: Accepted matches + dirty fingerprint entries
    Loop->>DB: Fenced batch upsert (EXCLUDED.leader_fence >= stored fence)
    DB-->>Loop: Committed
    Loop->>DB: Record score/status diffs in external_match_updates
    Loop->>Hub: Publish post-commit match_update events
```

Highlights:
- `_run_loop()` defers auto-scorecard ticks whenever `next_live` is due within `<= 2.0s` so live score polling is never starved.
- `_is_dropped_stale_live()` retires old live matches missing from recent syncs (`> 1800s`) out of active polling.
- SportScore `http` errors or `429` trigger cooldown backoff cleanly without clearing last-known-good cached scores.

---

## 8. Data Normalization & Persistence

- **Strict overs parsing:** `overs_to_balls()` (`sync_service.py`) and `parse_sportscore_overs_to_balls()` (`sportscore_normalizer.py`) use `^(\d+)(?:\.([0-6]))?$` — cricket overs are never treated as decimal floats.
- **Zero vs missing preservation:** Genuine zeroes (`0` runs, `0` wickets, `0` fours, `0` maidens, `0` extras) stay distinct from `None`.
- **Monotonic match merge:** `is_regressive_live_snapshot()` rejects lower innings/balls/runs/wickets and prevents reverting real 2nd-innings play back to innings break, while `_has_active_second_innings_play()` ensures an unstarted `0/0 (0)` placeholder never freezes a match when the provider switches back to `"Innings break"` (the exact fix verified on `sportscore:haryana-vs-saurashtra`).
- **Innings team-name resolution:** `_match_scorecard_inning_label()` matches exact `batting_runs`, then unambiguous sole-started-side or `"1st innings (home/away)"` cues — leaving ambiguous multi-innings mismatches neutral (`"Inning 1"` / `"Inning 2"`) instead of guessing.
- **Dirty-tracked persistence:** `_sync_dirty_state_after_merge_unlocked()` compares content fingerprints and bounded flush intervals (`300s` live, `21600s` non-live) before writing to PostgreSQL.

---

## 9. PostgreSQL & Redis Responsibilities

| Responsibility | Supabase PostgreSQL | Upstash Redis |
| --- | --- | --- |
| Match records, scorecards, users, predictions, chat, commentary | Permanent source of truth | Never sole copy |
| Leader election & fencing | Final authority (`leader_fence` check in `0010`) | `90s` lease + monotonic counter |
| Scorecard fencing | Durable `BIGINT` sequence `external_match_scorecards_fence_seq` (`0013`) | Per-match single-flight lock + owner-checked renewal |
| Quota protection | Persisted `quota_utc_day` & `hits_today` backup | Atomic Lua quota reservation & UTC rollover |
| Chat rate limit & WS auth | N/A | Lua sliding-window (`5` / `10s`), single-use WS tickets, JWT revocation |
| Real-time fan-out | Persisted rows before broadcast | Cross-instance Pub/Sub |

If Redis restarts or loses `krikbuzz:cricket-coord:leader-fence`, follow [docs/operations/redis-fencing-recovery.md](docs/operations/redis-fencing-recovery.md).

---

## 10. Live Score Freshness Handling

`compute_freshness()` in [backend/app/services/cricket_data/status_validator.py](backend/app/services/cricket_data/status_validator.py) derives `(data_age_seconds, freshness_status, is_stale)` strictly from **`last_provider_fetch_at`** (never from an old or missing `provider_updated_at`):

- Missing or future-skewed (`> +60s`) fetch time → `UNKNOWN` (`is_stale=False`).
- `completed` / `abandoned` → `FRESH` (`is_stale=False`).
- `live` → `FRESH` (`<= effective_fresh`), `DELAYED` (`<= effective_delayed`), `STALE` (`> effective_delayed`, `is_stale=True`). Thresholds scale dynamically with the active scheduler interval.
- Non-live → `STALE` after `cricket_fixture_stale_seconds` (`86400s`).

On the frontend, [GlobalMatchCard.tsx](frontend/src/components/GlobalMatchCard.tsx) displays `LIVE`, `DELAYED`, `STALE`, or `UPDATE UNKNOWN` strictly from backend `freshness_status` and `is_stale`.

---

## 11. Player Scorecard Synchronization

```mermaid
sequenceDiagram
    participant Sched as _maybe_auto_fetch_scorecards()
    participant Cand as _select_auto_scorecard_candidate()
    participant DB as PostgreSQL (Fence Seq + Table)
    participant Lock as Redis Scorecard Lock
    participant Prov as Active Provider
    participant API as GET /api/matches/{id}/scorecard

    Sched->>Cand: Select highest-priority active-provider match
    Note over Cand: Prefers active play over breaks; SportScore promotes lagging intl >=180s, domestic >=600s
    Cand-->>Sched: Candidate match
    Sched->>DB: nextval('public.external_match_scorecards_fence_seq')
    DB-->>Sched: Durable scorecard_fence
    Sched->>Lock: Acquire owner-checked single-flight lock (fencing_token)
    Lock-->>Sched: Lock acquired (+ background renewal)
    Sched->>Prov: Fetch scorecard (SportScore: 20s global spacing, 90s per-match cooldown)
    Prov-->>Sched: Normalized scorecard
    Sched->>Sched: Reject if regressive (progress/fetched_at/provider_updated_at)
    Sched->>DB: Upsert WHERE EXCLUDED.scorecard_fence > existing.scorecard_fence
    DB-->>Sched: persisted (or stale_skipped)
    Sched->>Lock: Release lock (owner check)
    API->>DB: Public reads are cache/DB-only (Cache-Control: no-store)
```

Scorecard lag detection (`_scorecard_progress_key()` and `_reconcile_restored_scorecard_progress()`) bounds progress by actual player-level bowling overs so a response whose team summary runs ahead of its bowling lines is honestly flagged `scorecard_behind_live: true`. On `RealMatchCentrePage.tsx`, the lag notice appends `(Scorecard updated <IST time>)` whenever `fetched_at` is valid.

---

## 12. Match Discovery, Filtering & Provider-Aware Visibility

`CricketDataSyncService.query_matches()` is the single authoritative listing pipeline backing:
- `GET /api/global/matches` (Home, Live, Schedule, Results, Explore, All Matches)
- `platform_service.py` (Series, Teams, Players, Statistics, Search)
- `ask_match_retrieval.py` (Ask AI)

Pipeline order inside `query_matches()`:
1. Apply `_apply_freshness()` using reference `now`.
2. Run `validate_match_for_public_display()` (quarantines malformed, contradictory, or unverified records).
3. Run `is_publicly_visible_provider_match(fresh, active_provider=active_provider, now=ref_now)`:
   - Active-provider rows: always visible (even `STALE` or `UNKNOWN`).
   - Inactive-provider `live` / `unknown` rows: excluded from public listings so retired providers never pollute current matches (while staying in PostgreSQL and accessible by `get_match(match_id)`).
   - Inactive-provider `upcoming` / `postponed` rows: kept only while non-stale and not overdue (`scheduled_at >= now - 1h`).
   - Inactive-provider `completed` / `abandoned` rows: preserved as historical results.
4. Run `deduplicate_cross_provider_matches()` (strict team/time/format/corroboration match; never merges on team names alone).
5. Run `enrich_series_match_metadata()` and apply query filters and pagination.

`GET /api/global/diagnostics` (defined by `GlobalDiagnosticsResponse` in [backend/app/schemas/cricket_data.py](backend/app/schemas/cricket_data.py)) reports separate counts: `active_provider_fresh_count`, `active_provider_stale_count`, `active_provider_unknown_count`, `inactive_provider_stale_count`, and `inactive_provider_excluded_count`.

---

## 13. Search Functionality

`global_platform_search()` (`backend/app/services/cricket_data/platform_service.py`) executes zero-provider-hit search across:
- Matches (`service.query_matches()`, so provider-aware visibility applies automatically).
- Series (`list_series()`).
- Teams (`list_teams()`, alias-aware across `CANONICAL_FRANCHISE_MAP` — e.g., `CSK`, `RCB`, `MI`, `KXIP` → `PBKS`).
- Players (`list_players()`, strictly from cached scorecards).

---

## 14. Live Chat Architecture

- **Two isolated stores:** `chat_messages` (internal/`demo` matches, `backend/app/services/chat.py`) and `external_match_chat_messages` (external matches, `backend/app/services/external_chat.py`, migration `0012`).
- **Connection safety:** Chat POST endpoints release SQLAlchemy sessions before awaiting Redis or Gemini calls so DB pools are never exhausted under latency spikes.
- **Rate limiting:** Atomic Redis Lua sliding window (`5` messages per rolling `10s`).
- **Fail-closed moderation:** Deterministic regex checks block obvious abuse immediately (`422`), then Gemini evaluates safety; if Gemini is unconfigured or unavailable, messages save as `pending_review` (`503`, hidden from fans until admin review).
- **Dual-cursor reconciliation:** `GET .../chat` accepts `after_seq` and `after_mod_rev` independently so message additions, removals (`removed_tombstones`), and re-approvals reconcile cleanly without skipped items.

---

## 15. Match Updates & Commentary Capabilities

- **Internal / `demo` matches:** `CommentaryWorker` (`backend/app/workers/commentary.py`) consumes committed delivery jobs from a bounded async queue, generates one-line factual commentary via Gemini (temperature bounded, stripped to single line), persists to `public.ball_commentary`, and broadcasts `{"type":"commentary",...}`. Failures never block live ball scoring.
- **External matches (`sportscore:*`, `cricketdata:*`):** `record_external_match_updates()` (`backend/app/services/external_updates.py`) logs verified score/status snapshot changes in `public.external_match_updates` and broadcasts `match_update` events post-commit. These are clearly labeled as **score snapshots, not ball-by-ball commentary**. SportScore occasionally returns structured `{ball, runs, extra}` events on completed matches only (parsed without inventing prose).

---

## 16. Ask AI Architecture & Request Flow

```mermaid
flowchart TD
    Q["POST /api/platform/ai/ask"] --> Auth["Verify JWT + ask_rate_limiter"]
    Auth --> Parse["parse_cricket_question(question, now=IST)"]
    Parse -->|"intent == schedule_query"| Sched["_answer_schedule_query()"]
    Sched --> Merge["query_matches() + DB external_matches (visibility gate) + public.matches"]
    Merge --> OutDet["Return IST schedule + current_score + candidate_matches (NO Gemini call)"]

    Parse -->|"match-specific intent"| Cand["Score candidates across cache + DB"]
    Cand -->|"Multiple tied matches"| Amb["response_status='ambiguous' + selection cards"]
    Cand -->|"0 matches / no data"| Insuff["response_status='insufficient_data'"]
    Cand -->|"Single match"| Compute["compute_record_answer() (deterministic stats)"]
    Compute --> Check{"GEMINI_API_KEY configured?"}
    Check -->|"No / outage"| RetDet["Return deterministic answer (200 OK)"]
    Check -->|"Yes"| Phrase["Gemini phrases VERIFIED_FACTS only"]
    Phrase --> RetGem["Return gemini_grounded answer (fallback to deterministic on error)"]
```

- `parse_cricket_question()` supports `"today"`, `"tomorrow"`, `"yesterday"`, explicit dates (`YYYY-MM-DD`, `28 Dec 2026`, `Dec 28`), tournaments/series, formats, women's/men's filters, teams/aliases, player queries, and stat intents (`highest_run_scorer`, `highest_wicket_taker`, `highest_partnership`, `match_result`, `team_total`, `current_score`, `innings_summary`, `extras`, `target_rrr`).
- Schedule queries set `can_use_gemini_phrasing=False` and `unavailable_details=[]` — avoiding Gemini costs and preventing contradictory `"Include a date..."` prompts.
- Unmatched `match_id` overrides are ignored on `schedule_query` so clicking a match earlier never traps a user who asks `"What are today's matches?"`.

---

## 17. API Communication

```mermaid
sequenceDiagram
    participant Page as React Page
    participant Api as frontend/src/services/api.ts
    participant Fast as FastAPI Backend
    participant Store as Cache / PostgreSQL

    Page->>Api: fetchGlobalMatches / fetchUnifiedScorecard / askPlatformAi
    Api->>Fast: HTTP request (Authorization: Bearer JWT when required, cache: "no-store" on live reads)
    Fast->>Store: Read cache or short DB session
    Store-->>Fast: Normalized result
    Fast-->>Api: JSON response (+ Cache-Control: no-store on live/scorecard endpoints)
    Api-->>Page: Typed response (or ApiError with HTTP status & Retry-After)
```

- `frontend/src/services/api.ts` parses HTTP-date and numeric `Retry-After` headers for `useRecoveryPoll.ts`.
- All API calls return typed `ApiError` objects without leaking server stack traces.

---

## 18. WebSocket Communication

1. Authenticated client requests `POST /api/auth/ws-ticket` (Bearer JWT).
2. `backend/app/websocket/tickets.py` issues a short-lived (`WS_TICKET_TTL_SECONDS=30`) single-use ticket stored in Redis (or process memory in single-worker dev).
3. Client opens `WS /ws?matchId=<id>&since=<last_seq>&ticket=<ticket>`.
4. `backend/app/websocket/ws.py` consumes the ticket once, replays any missed sequence rows (`> since`), registers the connection in `live_event_hub`, and emits heartbeats every `WS_HEARTBEAT_SECONDS`.
5. `live_event_hub` uses Redis Pub/Sub so multiple backend instances broadcast to every connected client.
6. `useMatchSocket.ts` stops reconnecting on `401`, deduplicates events, and triggers reconciliation refreshes on reconnect.

---

## 19. Error Handling & Reliability

- `DatabaseUnavailableError` and `SQLAlchemyError` handlers in `main.py` return sanitized `503 {"detail": "Database is unavailable."}` and mark `database_manager` disconnected on `OperationalError`/`InterfaceError` for automatic recovery.
- `CricketDataSyncService` separates `CricketDataNotFoundError` (negative-cached cleanly without degrading live health), `CricketDataRateLimitError` (`Retry-After` cooldown), `CricketDataAuthError` (`1800s` cooldown), and `CricketDataTimeoutError` (conservative uncertain-hit accounting on metered providers).
- Last-known-good scores and populated scorecards are preserved across transient backend, network, DB, or provider outages.

---

## 20. Security Considerations

- **Secrets:** `SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, `GEMINI_API_KEY`, and `CRICKET_DATA_API_KEY` are `SecretStr` values in backend-only `.env`; provider responses strip echoed `"apikey"` keys immediately (`strip_sensitive_envelope`).
- **Authentication:** Argon2 password hashing, HS256 JWT (`>= 32` chars), server-side revocation on `/api/auth/logout`, strict `require_admin` dependency on mutation/diagnostic endpoints.
- **Transport & headers:** `frontend/vercel.json` enforces `nosniff`, `DENY` framing, strict referrer/permissions policies, and HSTS. CORS rejects wildcard credentials.
- **Input hygiene:** Strict Pydantic bounds (`max_length`, regex dates, overs regex `^(\d+)(?:\.([0-6]))?$`), HTTPS-only logo URLs (`safe_https_url`), and parameterized SQL everywhere.

---

## 21. Local Execution Walkthrough

1. Configure `backend/.env` from `backend/.env.example` (`DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `CRICKET_DATA_PROVIDER=sportscore`, optional `GEMINI_API_KEY`, and `CRICKET_DATA_API_KEY` if using CricketData).
2. Start backend from `backend/`:
   `.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000`
3. Verify `GET http://127.0.0.1:8000/api/health/ready` returns `200` with `database: "connected"` and `redis: "connected"`.
4. Configure `frontend/.env` from `frontend/.env.example` and start frontend from `frontend/`: `npm run dev`.
5. Visit `http://localhost:5173`:
   - Open `/live` or `/` to confirm live matches and IST timestamps.
   - Open `/cricket/<matchId>` to inspect team totals, player scorecards, match updates, and chat.
   - Sign in and open `/ask-ai`, then ask `"What are today's matches?"` to see deterministic IST schedule results with selectable cards.

---

## 22. Production Deployment Architecture

- **Frontend (Vercel):** Built from `frontend/` (`npm run build` → `dist/`) with `frontend/vercel.json` SPA rewrites and security headers, pointing `VITE_API_BASE_URL` and `VITE_WS_BASE_URL` at the Render HTTPS/WSS origin.
- **Backend (Render):** Defined in [render.yaml](render.yaml), built from `backend/` (`pip install -r requirements.txt`), started via `uvicorn app.main:app --host 0.0.0.0 --port $PORT`, health check `/api/health/ready`, `SIMULATOR_ENABLED=false`.
- **Managed Data Services:** Supabase PostgreSQL (durable storage, migrations `0001`–`0013` applied) and Upstash Redis (TLS TCP coordination, required in production).
- **Status:** Deployment blueprint is ready in the repo; production deployment has **not** yet been triggered.

---

## 23. Testing & Verification

| Layer | Command / Scope | Verified Result |
| --- | --- | --- |
| Backend active suites | `pytest` across visibility, freshness, continuous engine, SportScore, scorecard pacing, bugfixes, scorecards, matches API, Ask AI schedule, WebSockets, Phase 10.7/10.8 | Passing (`test_provider_visibility_policy.py`: `3/3` after clock fixture update; `147` passed in 16-file sweep) |
| Backend legacy suites | `test_global_cricket.py` (5), `test_phase103_verified_data.py` (2), `test_phase105_search_scorecards.py` (1), `test_phase109_ist_demo_removal.py` (1) | 9 outdated pre-leader / legacy-contract assertions documented openly |
| Frontend tests | `npx vitest run` on 10 active suites (incl. `StaleIndicatorRegression`, `AskAiSchedule`, `ContinuousLiveEngine`, `ScorecardAndLiveFilterRegression`, `SportScoreAttribution`) | `10/10` files, `35/35` tests passed |
| Frontend typecheck & build | `npm run typecheck` and `npm run build` | `tsc --noEmit` clean (`0` errors); `vite build` succeeded |
| Live local runtime checks | Verified on single local backend (`127.0.0.1:8000`, `sportscore`): `20/20` active live matches `FRESH`, `0` active stale, all 4 legacy CricketData live records excluded from Explore/All/Live/Search/Ask AI while preserved in PostgreSQL and accessible directly | Verified |

---

## 24. Known Limitations

- **Upstream provider completeness:** SportScore omits `provider_player_id`, `wides`, `no_balls`, `FOW`, `partnerships`, `toss`, and `player_of_the_match`; occasionally returns `"Unknown"` player names, omits scorecards on finished matches, or lags `batting_balls` by ~1 ball relative to team totals. CricketData.org free tier is capped at `100 hits/day`.
- **Commentary availability:** Continuous prose ball-by-ball commentary is **not** supplied by either external provider and is not fabricated. Only internal/`demo` matches generate Gemini one-line delivery commentary.
- **Freshness dependency:** Live score and scorecard freshness depend on successful upstream responses; stale/delayed indicators appear honestly whenever fetches fall behind.
- **Ask AI filter edge case:** `"Show today's live matches."` currently ignores the `live` qualifier when paired with `"today"` (`not has_explicit_date` guard in `_answer_schedule_query()`).
- **Inactive historical records:** Non-stale future `upcoming` fixtures and `completed`/`abandoned` records from an inactive provider remain visible until superseded by the active provider's own fixtures/results.
- **Legacy tests:** 9 legacy backend tests and several older Phase 10.x frontend contract tests need updating to match current distributed-leader and branding behavior.

---

## 25. Future Development Possibilities

- Remove the `not has_explicit_date` guard on `live_only` in `_answer_schedule_query()` so `"Show today's live matches."` filters strictly to live fixtures.
- Add code splitting in Vite to eliminate the chunk-size warning (`~586 kB`).
- Sync SportScore fixtures/results continuously so upcoming and completed catalogs no longer depend on prior CricketData rows.
- Update the remaining legacy backend/frontend contract tests and add automated browser E2E checks in CI.
- Integrate licensed feeds for rankings, news, videos, and ball-by-ball prose commentary if commercial licensing is acquired.

---

## 26. Conclusion & Author Details

Krikbuzz Live demonstrates a production-minded full-stack architecture focused on **honest data, safe concurrency, clear failure boundaries, and responsive real-time UX** rather than fragile mocks or unverified AI claims.

**Author:** **Dineshkumar M**
- GitHub: https://github.com/dinesh37518
- Repository: https://github.com/dinesh37518/krikbuzz-live
