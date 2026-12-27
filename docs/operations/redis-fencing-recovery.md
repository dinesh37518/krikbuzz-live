# Redis Leader Fencing-Counter Recovery Runbook

## 1. Purpose

This runbook covers recovery when the Redis leader fencing counter (`krikbuzz:cricket-coord:leader-fence`) is lost, flushed, or reset to a value lower than `public.cricket_sync_state.leader_fence` in PostgreSQL.

> **Never reset or lower PostgreSQL `leader_fence`. Never lower Redis `krikbuzz:cricket-coord:leader-fence`. Never use an unconditional Redis `SET`. Never run this procedure while any backend instance may hold or acquire leadership.**

---

## 2. Why This Happens & Current Implementation Behavior

- `CricketDataCoordinator.acquire_or_renew_leader()` (`backend/app/services/cricket_data/coordinator.py`) runs `_LUA_ACQUIRE_LEADER`, which executes `INCR krikbuzz:cricket-coord:leader-fence` and stores `owner_token:fence` in `krikbuzz:cricket-coord:leader` with a `90`-second TTL.
- Migration `0010` (`database/migrations/0010_cricket_sync_state_leader_fence.sql`) adds `leader_fence bigint NOT NULL DEFAULT 0` with `CHECK (leader_fence >= 0)` on `public.cricket_sync_state`.
- Every fenced PostgreSQL write checks `WHERE EXCLUDED.leader_fence >= public.cricket_sync_state.leader_fence RETURNING leader_fence` atomically inside the same transaction as any `public.external_matches` upsert.
- If Redis loses `krikbuzz:cricket-coord:leader-fence` (e.g., flush, failover without persistence, or replacement database), `INCR` restarts from `0 -> 1`. While PostgreSQL still stores a higher value (for example `42`), PostgreSQL safely **fails closed** and rejects every write with `fence < 42`, preventing stale writes and data corruption — but persistence stays blocked until the Redis counter is advanced to at least PostgreSQL's stored maximum.

**Support status:** The current implementation supports safe manual reconciliation via the atomic Redis Lua script below and exposes rejections clearly in logs and diagnostics. Automatic PostgreSQL-to-Redis counter reconciliation on startup is **not** implemented (intentionally kept manual so an automated boot cannot act on a stale replica or race during maintenance).

---

## 3. Symptoms in Existing Logs & Diagnostics

- Internal diagnostics (`CricketDataSyncService.get_diagnostics()`):
  - `last_db_persist_status`: `"stale_fence"` (distinct from `"schema_missing"`, meaning migration `0010` is not yet applied, and `"db_error"`).
  - `recent_errors`: contains entries with `category: "db_persist_stale_fence"` and message `"Sync-state DB write not committed during '<operation>' (reason=stale_fence, fence=<N>). See docs/operations/redis-fencing-recovery.md if Redis counter was reset."`
- Backend warning logs:
  - `"Rejected stale cricket_sync_state write (fence=<N>) for provider 'cricketdata'."`
- Public read traffic and cached data continue serving normally; `schedule_initialized` remains `False` and retries back off `30s -> 60s -> 120s -> 240s -> 300s`.

*(First rule out an unapplied migration: if `last_db_persist_status` is `"schema_missing"`, migration `0010` has not been applied — do not run this counter-advancement procedure.)*

---

## 4. Safe Recovery Procedure

Do not include passwords, tokens, connection strings, or API keys in shell histories or tickets. Use your organization's secret-safe CLI/dashboard session.

### Step 1 — Prevent all backend instances from holding or acquiring leadership

1. Stop or scale to `0` **all** backend instances (or set `CRICKET_SYNC_ENABLED=false` on every instance and restart all of them).
2. Confirm no background scheduler process remains running.
3. If any instance may have held a lease before shutdown without clean release, wait at least `90` seconds (`LEADER_LEASE_TTL_SECONDS`) so `krikbuzz:cricket-coord:leader` expires naturally.

### Step 2 — Read PostgreSQL's maximum `leader_fence` (read-only)

Run against the primary PostgreSQL database (never a lagging read replica):

```sql
SELECT provider, leader_fence, status, scheduler_state, error_category, updated_at
FROM public.cricket_sync_state
ORDER BY leader_fence DESC;

SELECT COALESCE(MAX(leader_fence), 0) AS max_pg_leader_fence
FROM public.cricket_sync_state;
```

Record the exact integer `max_pg_leader_fence`. Do **not** modify any PostgreSQL row.

### Step 3 — Atomically advance Redis without lowering an existing counter

Run the following single atomic Lua script against Redis via your authenticated Redis client (`EVAL` with `2` keys: `krikbuzz:cricket-coord:leader` and `krikbuzz:cricket-coord:leader-fence`, and `1` argument: `<max_pg_leader_fence>`):

```lua
-- KEYS[1] = krikbuzz:cricket-coord:leader
-- KEYS[2] = krikbuzz:cricket-coord:leader-fence
-- ARGV[1] = max_pg_leader_fence (non-negative integer from primary PostgreSQL)
if redis.call('EXISTS', KEYS[1]) == 1 then
  return {'err', 'leader_active'}
end
local floor = tonumber(ARGV[1])
if floor == nil or floor < 0 or floor ~= math.floor(floor) then
  return {'err', 'invalid_floor'}
end
local cur = tonumber(redis.call('GET', KEYS[2]) or '0')
if cur == nil or cur < 0 or cur ~= math.floor(cur) then
  return {'err', 'invalid_redis_counter'}
end
if cur < floor then
  redis.call('SET', KEYS[2], tostring(floor))
  return {'advanced', tostring(floor)}
end
return {'unchanged', tostring(cur)}
```

Expected return values:

- `['advanced', '<max_pg_leader_fence>']` — counter was behind PostgreSQL and has been raised safely; the next `INCR` in `_LUA_ACQUIRE_LEADER` will issue `<max_pg_leader_fence> + 1`.
- `['unchanged', '<cur>']` — Redis is already at or above PostgreSQL; no change was made.
- `['err', 'leader_active']` — **STOP.** An instance still holds `krikbuzz:cricket-coord:leader`. Return to Step 1.
- `['err', 'invalid_floor']` or `['err', 'invalid_redis_counter']` — **STOP.** Inspect the input value or corrupted Redis key before retrying.

Why this is safe:

- Refuses to act while `krikbuzz:cricket-coord:leader` exists.
- Never overwrites a higher Redis value (`if cur < floor`).
- Never makes any old leader token valid again: the next acquisition executes `INCR` and produces a token strictly greater than both the previous Redis counter and `max_pg_leader_fence`.

### Step 4 — Restart normal leadership

1. Only after Step 3 returns `advanced` or `unchanged`, restart backend instances with their approved configuration.
2. Note: Keep `CRICKET_SYNC_ENABLED=false` unless live synchronization is deliberately authorized.

---

## 5. Verifying Recovery Success vs. Failure

### Success indicators
- New leader acquisition issues a `fencing_token` strictly greater than `max_pg_leader_fence`.
- `get_diagnostics()`:
  - `last_db_persist_status` becomes `"committed"`.
  - No new `db_persist_stale_fence` entries appear in `recent_errors`.
- Read-only PostgreSQL check confirms `leader_fence` and `updated_at` advance on `public.cricket_sync_state`.

### Failure indicators
- `last_db_persist_status` remains `"stale_fence"` — another Redis reset occurred, a lagging replica was queried in Step 2, or an instance wrote a higher `leader_fence` before stopping. Repeat Steps 1–4 against the primary database.
- `last_db_persist_status` is `"schema_missing"` — migration `0010` is not applied yet.
- `last_db_persist_status` is `"db_error"` — inspect PostgreSQL connectivity/availability rather than Redis fencing.
