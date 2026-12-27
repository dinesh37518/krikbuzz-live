"""Redis-backed distributed leader election, quota reservations, and scorecard locking.

Reuses the existing shared RedisManager (Upstash TLS TCP via redis-py async client).
Never creates a second Redis connection pool, never logs credentials/tokens, and
fails closed for outbound provider operations when distributed coordination is unavailable.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import logging
import secrets
from typing import Any
from uuid import uuid4

from pydantic import SecretStr
from redis.exceptions import RedisError

from app.core.redis import RedisManager, redis_manager

logger = logging.getLogger(__name__)

COORD_KEY_PREFIX = "krikbuzz:cricket-coord:"
LEADER_KEY = f"{COORD_KEY_PREFIX}leader"
LEADER_FENCE_KEY = f"{COORD_KEY_PREFIX}leader-fence"
COOLDOWN_KEY = f"{COORD_KEY_PREFIX}cooldown"
MANUAL_REFRESH_COOLDOWN_KEY = f"{COORD_KEY_PREFIX}manual-refresh-cooldown"
SCHEDULE_KEY = f"{COORD_KEY_PREFIX}schedule"

LEADER_LEASE_TTL_SECONDS = 90
LEADER_RENEW_INTERVAL_SECONDS = 30
QUOTA_KEY_TTL_SECONDS = 172800  # 48h so UTC-day history persists cleanly across rollover
RESERVATION_TTL_SECONDS = 120  # Covers retries + backoff + safety margin
SCORECARD_LOCK_TTL_SECONDS = 120
SCORECARD_LOCK_RENEW_INTERVAL_SECONDS = 30
SCHEDULE_KEY_TTL_SECONDS = 604800  # 7d
COOLDOWN_MAX_TTL_SECONDS = 86400  # 24h


def compute_api_key_scope(api_key: SecretStr | str | None) -> str | None:
    """Return a non-reversible 16-hex SHA-256 scope tag isolating quota across key rotations."""
    if api_key is None:
        return None
    raw = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
    cleaned = raw.strip()
    if not cleaned:
        return None
    return hashlib.sha256(f"cricketdata-quota-v1:{cleaned}".encode("utf-8")).hexdigest()[:16]


def quota_key_for_day(utc_day: str, key_scope: str | None = None) -> str:
    if key_scope:
        return f"{COORD_KEY_PREFIX}quota:{utc_day}:{key_scope}"
    return f"{COORD_KEY_PREFIX}quota:{utc_day}"


def reservations_key_for_day(utc_day: str, key_scope: str | None = None) -> str:
    if key_scope:
        return f"{COORD_KEY_PREFIX}reservations:{utc_day}:{key_scope}"
    return f"{COORD_KEY_PREFIX}reservations:{utc_day}"


def scorecard_lock_key(match_id: str) -> str:
    return f"{COORD_KEY_PREFIX}scorecard-lock:{match_id}"


def current_utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def previous_utc_day(utc_day: str) -> str:
    return (date.fromisoformat(utc_day) - timedelta(days=1)).isoformat()


def normalize_utc_day(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) != 10:
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _parse_optional_int(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if text.startswith("-"):
            return int(text) if text[1:].isdigit() else None
        return int(text) if text.isdigit() else None
    return None


def _parse_non_negative_int(raw: Any, default: int = 0) -> int:
    val = _parse_optional_int(raw)
    return val if val is not None and val >= 0 else default


# Lua helper snippet: server-side time (ms), strict int parsing, and expired-reservation sweep.
# Expired reservations are conservatively converted to uncertain_hits (never silently dropped).
_LUA_COMMON_HELPERS = r"""
local function server_now_ms()
  local t = redis.call('TIME')
  return tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
end

local function server_utc_day_str(now_ms)
  -- Howard Hinnant civil-from-days Gregorian conversion; locale/TZ-independent.
  local secs = math.floor(now_ms / 1000)
  local z = math.floor(secs / 86400) + 719468
  local era = math.floor(z / 146097)
  local doe = z - era * 146097
  local yoe = math.floor((doe - math.floor(doe / 1460) + math.floor(doe / 36524) - math.floor(doe / 146096)) / 365)
  local y = yoe + era * 400
  local doy = doe - (365 * yoe + math.floor(yoe / 4) - math.floor(yoe / 100))
  local mp = math.floor((5 * doy + 2) / 153)
  local d = doy - math.floor((153 * mp + 2) / 5) + 1
  local m = mp < 10 and (mp + 3) or (mp - 9)
  if m <= 2 then y = y + 1 end
  return string.format('%04d-%02d-%02d', y, m, d)
end

local function parse_strict_int(raw)
  if raw == false or raw == nil then return nil end
  local s = tostring(raw)
  if s == '' then return nil end
  local n = tonumber(s)
  if n == nil or n ~= math.floor(n) then return nil end
  return n
end

local function sweep_expired_reservations(quota_k, res_k, now_ms, quota_ttl)
  local entries = redis.call('HGETALL', res_k)
  local r_live = 0
  local r_fix = 0
  local r_sc = 0
  local r_probe = 0
  local expired_hits = 0
  local expired_probe = false

  for i = 1, #entries, 2 do
    local rid = entries[i]
    local val = entries[i + 1]
    -- Format: kind:hits:expires_ms:owner:gen
    local kind, hits_s, exp_s = string.match(val, '^([^:]+):([^:]+):([^:]+):')
    local hits = parse_strict_int(hits_s)
    local exp_ms = parse_strict_int(exp_s)
    if hits == nil or hits <= 0 or exp_ms == nil then
      -- Corrupted reservation entry: remove conservatively without silently assuming zero.
      redis.call('HDEL', res_k, rid)
      expired_hits = expired_hits + 1
      if kind == 'quota_probe' then
        expired_probe = true
      end
    elseif exp_ms <= now_ms then
      redis.call('HDEL', res_k, rid)
      expired_hits = expired_hits + hits
      if kind == 'quota_probe' then
        expired_probe = true
      end
    else
      if kind == 'live' then
        r_live = r_live + hits
      elseif kind == 'fixture' then
        r_fix = r_fix + hits
      elseif kind == 'scorecard' then
        r_sc = r_sc + hits
      elseif kind == 'quota_probe' then
        r_probe = r_probe + hits
      end
    end
  end

  local next_gen = parse_strict_int(redis.call('HGET', quota_k, 'next_gen')) or 0
  local unc_hits = parse_strict_int(redis.call('HGET', quota_k, 'uncertain_hits')) or 0
  local unc_flag = redis.call('HGET', quota_k, 'quota_uncertain') == '1'
  local unc_gen = parse_strict_int(redis.call('HGET', quota_k, 'uncertain_gen')) or 0

  if expired_hits > 0 then
    next_gen = next_gen + 1
    unc_gen = next_gen
    unc_hits = unc_hits + expired_hits
    unc_flag = true
    redis.call(
      'HSET', quota_k,
      'next_gen', tostring(next_gen),
      'uncertain_gen', tostring(unc_gen),
      'uncertain_hits', tostring(unc_hits),
      'quota_uncertain', '1'
    )
    if expired_probe and redis.call('HGET', quota_k, 'probe_state') == 'probing' then
      redis.call('HSET', quota_k, 'probe_state', 'awaiting_retry')
    end
    redis.call('EXPIRE', quota_k, quota_ttl)
  end

  return r_live, r_fix, r_sc, unc_hits, unc_flag, next_gen, unc_gen, r_probe
end

local function cooldown_remaining_ms(cd_k, now_ms)
  local raw = redis.call('GET', cd_k)
  if not raw then return 0 end
  local until_s = string.match(tostring(raw), '^([^:]+)')
  local until_ms = parse_strict_int(until_s)
  if until_ms == nil or until_ms <= now_ms then return 0 end
  return until_ms - now_ms
end
"""

# KEYS: [leader_key, fence_key] | ARGV: [owner_token, ttl_seconds]
_LUA_ACQUIRE_LEADER = r"""
local cur = redis.call('GET', KEYS[1])
local owner = ARGV[1]
local ttl = tonumber(ARGV[2])
if not cur then
  local fence = redis.call('INCR', KEYS[2])
  redis.call('SET', KEYS[1], owner .. ':' .. tostring(fence), 'EX', ttl)
  return {'acquired', tostring(fence)}
end
local cur_owner, cur_fence = string.match(cur, '^([^:]+):([^:]+)$')
if cur_owner == owner then
  redis.call('SET', KEYS[1], cur, 'EX', ttl)
  return {'renewed', cur_fence}
end
return {'busy', cur_fence or '0'}
"""

# KEYS: [leader_key] | ARGV: [expected_value, ttl_seconds]
_LUA_RENEW_LEADER = r"""
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
  return 1
end
return 0
"""

# KEYS: [leader_key] | ARGV: [expected_value]
_LUA_RELEASE_LEADER = r"""
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""

# KEYS: [quota_key] | ARGV: [hits_today, hits_limit, quota_ttl, uncertain_hits, expected_day]
_LUA_SEED_QUOTA_IF_ABSENT = _LUA_COMMON_HELPERS + r"""
local srv_day = server_utc_day_str(server_now_ms())
if ARGV[5] ~= '' and ARGV[5] ~= srv_day then
  return {'day_changed', srv_day}
end
if redis.call('EXISTS', KEYS[1]) == 1 then
  return {'exists', srv_day}
end
local seed_unc = tonumber(ARGV[4]) or 0
if seed_unc < 0 then seed_unc = 0 end
local init_gen = seed_unc > 0 and '1' or '0'
redis.call(
  'HSET', KEYS[1],
  'hits_today', ARGV[1],
  'hits_limit', ARGV[2],
  'uncertain_hits', tostring(seed_unc),
  'quota_uncertain', seed_unc > 0 and '1' or '0',
  'next_gen', init_gen,
  'auth_gen', '0',
  'limit_gen', '0',
  'uncertain_gen', init_gen,
  'probe_state', 'ready',
  'probe_attempts', '0',
  'probe_next_retry_ms', '0'
)
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
return {'seeded', srv_day}
"""

# KEYS: [quota_key, res_key, cooldown_key, leader_key]
# ARGV: [owner_token, reservation_id, kind, reserve_hits, min_reserve, scorecard_required,
#        res_ttl_ms, quota_ttl_s, require_leader ('1'/'0'), expected_leader_val, force ('1'/'0'),
#        expected_day]
# Note: force is intentionally ignored for quota/cooldown/telemetry safeguards (C1).
_LUA_RESERVE_QUOTA = _LUA_COMMON_HELPERS + r"""
local now_ms = server_now_ms()
local srv_day = server_utc_day_str(now_ms)
if ARGV[12] ~= '' and ARGV[12] ~= srv_day then
  return {'day_changed', srv_day}
end
local quota_ttl = tonumber(ARGV[8])
local r_live, r_fix, r_sc, unc_hits, unc_flag, next_gen, unc_gen, r_probe =
  sweep_expired_reservations(KEYS[1], KEYS[2], now_ms, quota_ttl)

local hits_today = parse_strict_int(redis.call('HGET', KEYS[1], 'hits_today'))
local hits_limit = parse_strict_int(redis.call('HGET', KEYS[1], 'hits_limit'))
local auth_gen = parse_strict_int(redis.call('HGET', KEYS[1], 'auth_gen')) or 0
local limit_gen = parse_strict_int(redis.call('HGET', KEYS[1], 'limit_gen')) or 0

if ARGV[9] == '1' then
  if redis.call('GET', KEYS[4]) ~= ARGV[10] then
    return {'err', 'not_leader', tostring(hits_today or -1), tostring(hits_limit or -1), tostring(unc_hits), unc_flag and '1' or '0', tostring(r_live), tostring(r_fix), tostring(r_sc), '0'}
  end
end

local cd_ms = cooldown_remaining_ms(KEYS[3], now_ms)
if cd_ms > 0 then
  return {'err', 'cooldown', tostring(hits_today or -1), tostring(hits_limit or -1), tostring(unc_hits), unc_flag and '1' or '0', tostring(r_live), tostring(r_fix), tostring(r_sc), tostring(cd_ms)}
end

if hits_today == nil or hits_today < 0 or hits_limit == nil or hits_limit <= 0 then
  return {'err', 'quota_telemetry_unavailable', tostring(hits_today or -1), tostring(hits_limit or -1), tostring(unc_hits), unc_flag and '1' or '0', tostring(r_live), tostring(r_fix), tostring(r_sc), tostring(cd_ms)}
end

if hits_today >= hits_limit then
  return {'err', 'quota_exhausted', tostring(hits_today), tostring(hits_limit), tostring(unc_hits), unc_flag and '1' or '0', tostring(r_live), tostring(r_fix), tostring(r_sc), tostring(cd_ms)}
end

local reserve_hits = parse_strict_int(ARGV[4])
if reserve_hits == nil or reserve_hits <= 0 then
  return {'err', 'invalid_reservation', tostring(hits_today), tostring(hits_limit), tostring(unc_hits), unc_flag and '1' or '0', tostring(r_live), tostring(r_fix), tostring(r_sc), tostring(cd_ms)}
end
local min_reserve = parse_strict_int(ARGV[5]) or 0
if min_reserve < 0 then min_reserve = 0 end
local sc_required = parse_strict_int(ARGV[6]) or 0
if sc_required < 0 then sc_required = 0 end
local kind = ARGV[3]
local reserved_total = r_live + r_fix + r_sc + r_probe
local available = (hits_limit - hits_today) - reserved_total - unc_hits
if available < 0 then available = 0 end

-- Enforce complete reserve_hits headroom plus min_reserve (and sc_required for scorecards)
-- so admitted requests cannot exceed hits_limit or breach min_reserve even if all retries bill.
if kind == 'scorecard' then
  local required_available = math.max(sc_required, min_reserve + reserve_hits)
  if available < required_available then
    return {'err', 'scorecard_quota_guard', tostring(hits_today), tostring(hits_limit), tostring(unc_hits), unc_flag and '1' or '0', tostring(r_live), tostring(r_fix), tostring(r_sc), tostring(cd_ms)}
  end
else
  local required_available = min_reserve + reserve_hits
  if available < required_available then
    return {'err', 'quota_reserve_reached', tostring(hits_today), tostring(hits_limit), tostring(unc_hits), unc_flag and '1' or '0', tostring(r_live), tostring(r_fix), tostring(r_sc), tostring(cd_ms)}
  end
end

next_gen = next_gen + 1
local exp_ms = now_ms + tonumber(ARGV[7])
local entry = kind .. ':' .. tostring(reserve_hits) .. ':' .. tostring(exp_ms) .. ':' .. ARGV[1] .. ':' .. tostring(next_gen)
redis.call('HSET', KEYS[1], 'next_gen', tostring(next_gen))
redis.call('EXPIRE', KEYS[1], quota_ttl)
redis.call('HSET', KEYS[2], ARGV[2], entry)
redis.call('EXPIRE', KEYS[2], quota_ttl)

if kind == 'live' then r_live = r_live + reserve_hits
elseif kind == 'fixture' then r_fix = r_fix + reserve_hits
elseif kind == 'scorecard' then r_sc = r_sc + reserve_hits end

return {'ok', tostring(next_gen), tostring(hits_today), tostring(hits_limit), tostring(unc_hits), unc_flag and '1' or '0', tostring(r_live), tostring(r_fix), tostring(r_sc), tostring(auth_gen), tostring(limit_gen), tostring(unc_gen)}
"""

# KEYS: [quota_key, res_key, cooldown_key, leader_key, prev_quota_key, prev_res_key]
# ARGV: [owner_token, reservation_id, reserve_hits, res_ttl_ms, quota_ttl_s,
#        require_leader ('1'/'0'), expected_leader_val, expected_day,
#        allow_uncertainty_recovery ('1'/'0'), min_reserve]
_LUA_RESERVE_QUOTA_PROBE = _LUA_COMMON_HELPERS + r"""
local now_ms = server_now_ms()
local srv_day = server_utc_day_str(now_ms)
if ARGV[8] ~= '' and ARGV[8] ~= srv_day then
  return {'day_changed', srv_day}
end
local quota_ttl = tonumber(ARGV[5])

if ARGV[6] == '1' then
  if redis.call('GET', KEYS[4]) ~= ARGV[7] then
    return {'err', 'not_leader', '0', '0', '0', '0'}
  end
end

local r_live, r_fix, r_sc, unc_hits, unc_flag, next_gen, unc_gen, r_probe =
  sweep_expired_reservations(KEYS[1], KEYS[2], now_ms, quota_ttl)

local hits_today = parse_strict_int(redis.call('HGET', KEYS[1], 'hits_today'))
local hits_limit = parse_strict_int(redis.call('HGET', KEYS[1], 'hits_limit'))
local allow_unc_recovery = (ARGV[9] == '1')
local reserve_hits = parse_strict_int(ARGV[3]) or 1
if reserve_hits < 1 then reserve_hits = 1 end
local min_reserve = parse_strict_int(ARGV[10]) or 0
if min_reserve < 0 then min_reserve = 0 end

local is_initialized = (hits_today ~= nil and hits_today >= 0 and hits_limit ~= nil and hits_limit > 0)
if is_initialized and (not allow_unc_recovery or not unc_flag) then
  return {'already_initialized', tostring(hits_today), tostring(hits_limit), tostring(unc_hits), unc_flag and '1' or '0', '0'}
end

local cd_ms = cooldown_remaining_ms(KEYS[3], now_ms)
if cd_ms > 0 then
  return {'err', 'cooldown', tostring(unc_hits), unc_flag and '1' or '0', tostring(cd_ms), '0', tostring(hits_today or -1), tostring(hits_limit or -1)}
end

if is_initialized then
  -- Bounded uncertainty recovery probe: never bypasses hits_limit, min_reserve,
  -- uncertain_hits, or active reservations.
  if hits_today >= hits_limit then
    return {'err', 'quota_exhausted', tostring(unc_hits), '1', tostring(cd_ms), '0', tostring(hits_today), tostring(hits_limit)}
  end
  local reserved_total = r_live + r_fix + r_sc + r_probe
  local available = (hits_limit - hits_today) - reserved_total - unc_hits
  if available < 0 then available = 0 end
  if available < (min_reserve + reserve_hits) then
    return {'err', 'quota_reserve_reached', tostring(unc_hits), '1', tostring(cd_ms), '0', tostring(hits_today), tostring(hits_limit)}
  end
else
  -- Roll over previous UTC day's unresolved uncertainty once. Wait briefly if any
  -- previous-day reservation is still active so a Day-2 probe cannot clear uncertainty
  -- while that earlier request can still consume Day-2 provider quota.
  local carryover_applied = redis.call('HGET', KEYS[1], 'carryover_applied') == '1'
  if not carryover_applied then
    local p_live, p_fix, p_sc, p_unc_hits, p_unc_flag, _p_ng, _p_ug, p_probe =
      sweep_expired_reservations(KEYS[5], KEYS[6], now_ms, quota_ttl)
    local p_inflight = p_live + p_fix + p_sc + p_probe
    if p_inflight > 0 then
      return {'err', 'prev_day_in_flight', tostring(unc_hits), unc_flag and '1' or '0', tostring(cd_ms), '15000', '-1', '-1'}
    end
    local carryover_unc = 0
    if p_unc_flag or p_unc_hits > 0 then
      carryover_unc = p_unc_hits
    end
    redis.call('HSET', KEYS[1], 'carryover_applied', '1')
    if carryover_unc > 0 then
      next_gen = next_gen + 1
      unc_gen = next_gen
      unc_hits = unc_hits + carryover_unc
      unc_flag = true
      redis.call(
        'HSET', KEYS[1],
        'next_gen', tostring(next_gen),
        'uncertain_gen', tostring(unc_gen),
        'uncertain_hits', tostring(unc_hits),
        'quota_uncertain', '1'
      )
    end
    redis.call('EXPIRE', KEYS[1], quota_ttl)
  end
end

local next_retry_ms = parse_strict_int(redis.call('HGET', KEYS[1], 'probe_next_retry_ms')) or 0
if r_probe > 0 then
  return {'err', 'probe_in_progress', tostring(unc_hits), unc_flag and '1' or '0', tostring(cd_ms), tostring(math.max(0, next_retry_ms - now_ms)), tostring(hits_today or -1), tostring(hits_limit or -1)}
end
if next_retry_ms > now_ms then
  return {'err', 'probe_backoff', tostring(unc_hits), unc_flag and '1' or '0', tostring(cd_ms), tostring(next_retry_ms - now_ms), tostring(hits_today or -1), tostring(hits_limit or -1)}
end

local probe_attempts = (parse_strict_int(redis.call('HGET', KEYS[1], 'probe_attempts')) or 0) + 1
local delays = {300000, 600000, 1800000, 3600000}
local delay_idx = math.min(probe_attempts, #delays)
local retry_delay_ms = delays[delay_idx]

next_gen = next_gen + 1
local exp_ms = now_ms + tonumber(ARGV[4])
local entry = 'quota_probe:' .. tostring(reserve_hits) .. ':' .. tostring(exp_ms) .. ':' .. ARGV[1] .. ':' .. tostring(next_gen)
redis.call(
  'HSET', KEYS[1],
  'next_gen', tostring(next_gen),
  'probe_state', 'probing',
  'probe_attempts', tostring(probe_attempts),
  'probe_next_retry_ms', tostring(now_ms + retry_delay_ms)
)
redis.call('EXPIRE', KEYS[1], quota_ttl)
redis.call('HSET', KEYS[2], ARGV[2], entry)
redis.call('EXPIRE', KEYS[2], quota_ttl)

return {'ok', tostring(next_gen), tostring(unc_hits), unc_flag and '1' or '0', tostring(probe_attempts), tostring(retry_delay_ms), tostring(hits_today or -1), tostring(hits_limit or -1)}
"""

# KEYS: [quota_key] | ARGV: [duration_ms, quota_ttl_s]
_LUA_EXTEND_PROBE_BACKOFF = _LUA_COMMON_HELPERS + r"""
local now_ms = server_now_ms()
local quota_ttl = tonumber(ARGV[2])
local duration_ms = math.max(1000, math.min(tonumber(ARGV[1]), 86400000))
local candidate_ms = now_ms + duration_ms
local cur_ms = parse_strict_int(redis.call('HGET', KEYS[1], 'probe_next_retry_ms')) or 0
if cur_ms > candidate_ms then
  candidate_ms = cur_ms
end
redis.call('HSET', KEYS[1], 'probe_state', 'awaiting_retry', 'probe_next_retry_ms', tostring(candidate_ms))
redis.call('EXPIRE', KEYS[1], quota_ttl)
return tostring(candidate_ms - now_ms)
"""

# KEYS: [quota_key, res_key]
# ARGV: [owner_token, reservation_id, uncertain_hits, quota_ttl_s]
_LUA_RELEASE_RESERVATION = _LUA_COMMON_HELPERS + r"""
local now_ms = server_now_ms()
local quota_ttl = tonumber(ARGV[4])
local r_live, r_fix, r_sc, unc_hits, unc_flag, next_gen, unc_gen, _r_probe =
  sweep_expired_reservations(KEYS[1], KEYS[2], now_ms, quota_ttl)

local existing = redis.call('HGET', KEYS[2], ARGV[2])
local released = 0
local released_kind = ''
if existing then
  local kind, hits_s, _exp_s, owner = string.match(existing, '^([^:]+):([^:]+):([^:]+):([^:]+):')
  if owner == ARGV[1] then
    redis.call('HDEL', KEYS[2], ARGV[2])
    released = 1
    released_kind = kind
    local hits = parse_strict_int(hits_s) or 0
    if kind == 'live' then r_live = math.max(0, r_live - hits)
    elseif kind == 'fixture' then r_fix = math.max(0, r_fix - hits)
    elseif kind == 'scorecard' then r_sc = math.max(0, r_sc - hits) end
  end
end

if released == 1 and released_kind == 'quota_probe' then
  redis.call('HSET', KEYS[1], 'probe_state', 'awaiting_retry')
  redis.call('EXPIRE', KEYS[1], quota_ttl)
end

local add_unc = parse_strict_int(ARGV[3]) or 0
if add_unc > 0 and released == 1 then
  next_gen = next_gen + 1
  unc_gen = next_gen
  unc_hits = unc_hits + add_unc
  unc_flag = true
  redis.call(
    'HSET', KEYS[1],
    'next_gen', tostring(next_gen),
    'uncertain_gen', tostring(unc_gen),
    'uncertain_hits', tostring(unc_hits),
    'quota_uncertain', '1'
  )
  redis.call('EXPIRE', KEYS[1], quota_ttl)
end

local hits_today = parse_strict_int(redis.call('HGET', KEYS[1], 'hits_today'))
local hits_limit = parse_strict_int(redis.call('HGET', KEYS[1], 'hits_limit'))
return {released == 1 and 'released' or 'skipped', tostring(hits_today or -1), tostring(hits_limit or -1), tostring(unc_hits), unc_flag and '1' or '0', tostring(r_live), tostring(r_fix), tostring(r_sc)}
"""

# KEYS: [quota_key, res_key]
# ARGV: [owner_token, reservation_id, op_gen, hits_today_or_empty, hits_limit_or_empty,
#        uncertain_hits_if_missing_today, quota_ttl_s, clear_probe_state ('1'/'0')]
_LUA_RECONCILE_AND_RELEASE = _LUA_COMMON_HELPERS + r"""
local now_ms = server_now_ms()
local quota_ttl = tonumber(ARGV[7])
local r_live, r_fix, r_sc, unc_hits, unc_flag, next_gen, unc_gen, _r_probe =
  sweep_expired_reservations(KEYS[1], KEYS[2], now_ms, quota_ttl)

local existing = redis.call('HGET', KEYS[2], ARGV[2])
local released_kind = ''
if existing then
  local kind, hits_s, _exp_s, owner = string.match(existing, '^([^:]+):([^:]+):([^:]+):([^:]+):')
  if owner == ARGV[1] then
    redis.call('HDEL', KEYS[2], ARGV[2])
    released_kind = kind
    local hits = parse_strict_int(hits_s) or 0
    if kind == 'live' then r_live = math.max(0, r_live - hits)
    elseif kind == 'fixture' then r_fix = math.max(0, r_fix - hits)
    elseif kind == 'scorecard' then r_sc = math.max(0, r_sc - hits) end
  end
end

local op_gen = parse_strict_int(ARGV[3])
local new_today = parse_strict_int(ARGV[4])
local new_limit = parse_strict_int(ARGV[5])
local add_unc = parse_strict_int(ARGV[6]) or 0
local clear_probe = (ARGV[8] == '1') or (released_kind == 'quota_probe')

local cur_today = parse_strict_int(redis.call('HGET', KEYS[1], 'hits_today'))
local cur_limit = parse_strict_int(redis.call('HGET', KEYS[1], 'hits_limit'))
local auth_gen = parse_strict_int(redis.call('HGET', KEYS[1], 'auth_gen')) or 0
local limit_gen = parse_strict_int(redis.call('HGET', KEYS[1], 'limit_gen')) or 0

local pre_unc = (op_gen ~= nil and unc_flag and op_gen < unc_gen)
local accepted_today = false
local accepted_limit = false

if new_today ~= nil and new_today >= 0 and op_gen ~= nil then
  if op_gen >= auth_gen and not pre_unc then
    cur_today = new_today
    auth_gen = op_gen
    accepted_today = true
    redis.call('HSET', KEYS[1], 'hits_today', tostring(cur_today), 'auth_gen', tostring(auth_gen))
    redis.call('EXPIRE', KEYS[1], quota_ttl)
  end
elseif add_unc > 0 then
  next_gen = next_gen + 1
  unc_gen = next_gen
  unc_hits = unc_hits + add_unc
  unc_flag = true
  redis.call(
    'HSET', KEYS[1],
    'next_gen', tostring(next_gen),
    'uncertain_gen', tostring(unc_gen),
    'uncertain_hits', tostring(unc_hits),
    'quota_uncertain', '1'
  )
  redis.call('EXPIRE', KEYS[1], quota_ttl)
end

if new_limit ~= nil and new_limit > 0 and op_gen ~= nil then
  if op_gen >= limit_gen and not pre_unc then
    cur_limit = new_limit
    limit_gen = op_gen
    accepted_limit = true
    redis.call('HSET', KEYS[1], 'hits_limit', tostring(cur_limit), 'limit_gen', tostring(limit_gen))
    redis.call('EXPIRE', KEYS[1], quota_ttl)
  end
end

-- Clear carried-over/prior uncertainty only on complete authoritative telemetry
-- (both hits_today and hits_limit valid and accepted) newer than unc_gen.
if accepted_today and accepted_limit and op_gen ~= nil and op_gen > unc_gen then
  unc_hits = 0
  unc_flag = false
  redis.call('HSET', KEYS[1], 'uncertain_hits', '0', 'quota_uncertain', '0')
  redis.call('EXPIRE', KEYS[1], quota_ttl)
end

if clear_probe then
  if accepted_today and accepted_limit and not unc_flag then
    redis.call(
      'HSET', KEYS[1],
      'probe_state', 'ready',
      'probe_attempts', '0',
      'probe_next_retry_ms', '0'
    )
  else
    redis.call('HSET', KEYS[1], 'probe_state', 'awaiting_retry')
  end
  redis.call('EXPIRE', KEYS[1], quota_ttl)
end

return {'ok', tostring(cur_today or -1), tostring(cur_limit or -1), tostring(unc_hits), unc_flag and '1' or '0', tostring(r_live), tostring(r_fix), tostring(r_sc), tostring(auth_gen), tostring(limit_gen), tostring(unc_gen)}
"""

# KEYS: [quota_key, res_key, cooldown_key] | ARGV: [quota_ttl_s, expected_day]
_LUA_READ_QUOTA = _LUA_COMMON_HELPERS + r"""
local now_ms = server_now_ms()
local srv_day = server_utc_day_str(now_ms)
if ARGV[2] ~= '' and ARGV[2] ~= srv_day then
  return {'day_changed', srv_day}
end
local quota_ttl = tonumber(ARGV[1])
local r_live, r_fix, r_sc, unc_hits, unc_flag, next_gen, unc_gen, r_probe =
  sweep_expired_reservations(KEYS[1], KEYS[2], now_ms, quota_ttl)
local hits_today = parse_strict_int(redis.call('HGET', KEYS[1], 'hits_today'))
local hits_limit = parse_strict_int(redis.call('HGET', KEYS[1], 'hits_limit'))
local auth_gen = parse_strict_int(redis.call('HGET', KEYS[1], 'auth_gen')) or 0
local limit_gen = parse_strict_int(redis.call('HGET', KEYS[1], 'limit_gen')) or 0
local cd_ms = cooldown_remaining_ms(KEYS[3], now_ms)
local probe_state = redis.call('HGET', KEYS[1], 'probe_state') or ''
local next_retry_ms = parse_strict_int(redis.call('HGET', KEYS[1], 'probe_next_retry_ms')) or 0
local probe_retry_ms = math.max(0, next_retry_ms - now_ms)
return {tostring(hits_today or -1), tostring(hits_limit or -1), tostring(unc_hits), unc_flag and '1' or '0', tostring(r_live), tostring(r_fix), tostring(r_sc), tostring(cd_ms), tostring(auth_gen), tostring(limit_gen), tostring(unc_gen), tostring(probe_state), tostring(probe_retry_ms), r_probe > 0 and '1' or '0', srv_day}
"""

# KEYS: [cooldown_key] | ARGV: [duration_ms, reason]
_LUA_SET_COOLDOWN = _LUA_COMMON_HELPERS + r"""
local now_ms = server_now_ms()
local duration_ms = math.max(1000, math.min(tonumber(ARGV[1]), 86400000))
local candidate_until = now_ms + duration_ms
local cur_raw = redis.call('GET', KEYS[1])
if cur_raw then
  local cur_until = parse_strict_int(string.match(tostring(cur_raw), '^([^:]+)'))
  if cur_until ~= nil and cur_until > candidate_until then
    candidate_until = cur_until
  end
end
local ttl_ms = math.max(1000, candidate_until - now_ms)
redis.call('SET', KEYS[1], tostring(candidate_until) .. ':' .. ARGV[2], 'PX', ttl_ms)
return tostring(ttl_ms)
"""

# KEYS: [schedule_key, leader_key]
# ARGV: [expected_leader_val, fence, last_live, last_fixture, last_completed, last_attempted,
#        update_next_live ('1'/'0'), next_live, update_next_fixture ('1'/'0'), next_fixture,
#        scheduler_state, error_category, ttl_s]
_LUA_UPDATE_SCHEDULE = r"""
if redis.call('GET', KEYS[2]) ~= ARGV[1] then
  return {'err', 'not_leader'}
end
local incoming_fence = tonumber(ARGV[2])
local cur_fence = tonumber(redis.call('HGET', KEYS[1], 'fence') or '0')
if incoming_fence < cur_fence then
  return {'err', 'stale_fence'}
end
local function max_iso(field, incoming)
  if incoming == '' then return end
  local cur = redis.call('HGET', KEYS[1], field)
  if not cur or incoming > cur then
    redis.call('HSET', KEYS[1], field, incoming)
  end
end
redis.call('HSET', KEYS[1], 'fence', tostring(incoming_fence))
max_iso('last_live_sync_at', ARGV[3])
max_iso('last_fixture_sync_at', ARGV[4])
max_iso('last_completed_sync_at', ARGV[5])
max_iso('last_attempted_fetch_at', ARGV[6])
if ARGV[7] == '1' then
  redis.call('HSET', KEYS[1], 'next_live_refresh_at', ARGV[8])
end
if ARGV[9] == '1' then
  redis.call('HSET', KEYS[1], 'next_fixture_refresh_at', ARGV[10])
end
if ARGV[11] ~= '' then
  redis.call('HSET', KEYS[1], 'scheduler_state', ARGV[11])
end
redis.call('HSET', KEYS[1], 'error_category', ARGV[12])
if ARGV[14] == '1' then
  redis.call('HSET', KEYS[1], 'quota_key_scope', ARGV[15])
end
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[13]))
return {'ok', tostring(incoming_fence)}
"""

# KEYS: [manual_cooldown_key] | ARGV: [duration_ms, owner_token]
_LUA_CLAIM_MANUAL_REFRESH_COOLDOWN = _LUA_COMMON_HELPERS + r"""
local now_ms = server_now_ms()
local cur_raw = redis.call('GET', KEYS[1])
if cur_raw then
  local cur_until = parse_strict_int(string.match(tostring(cur_raw), '^([^:]+)'))
  if cur_until ~= nil and cur_until > now_ms then
    return {'busy', tostring(cur_until - now_ms)}
  end
end
local duration_ms = math.max(1000, math.min(tonumber(ARGV[1]), 3600000))
local until_ms = now_ms + duration_ms
redis.call('SET', KEYS[1], tostring(until_ms) .. ':' .. ARGV[2], 'PX', duration_ms)
return {'ok', '0'}
"""

# KEYS: [manual_cooldown_key]
_LUA_READ_MANUAL_REFRESH_COOLDOWN = _LUA_COMMON_HELPERS + r"""
local now_ms = server_now_ms()
local cur_raw = redis.call('GET', KEYS[1])
if not cur_raw then return '0' end
local cur_until = parse_strict_int(string.match(tostring(cur_raw), '^([^:]+)'))
if cur_until == nil or cur_until <= now_ms then return '0' end
return tostring(cur_until - now_ms)
"""

# KEYS: [lock_key] | ARGV: [expected_owner_value, ttl_seconds]
_LUA_RENEW_SCORECARD_LOCK = r"""
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
end
return 0
"""

# KEYS: [lock_key] | ARGV: [expected_owner_value]
_LUA_RELEASE_SCORECARD_LOCK = r"""
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""


@dataclass(frozen=True)
class LeaderLease:
    owner_token: str
    fencing_token: int

    @property
    def redis_value(self) -> str:
        return f"{self.owner_token}:{self.fencing_token}"


@dataclass(frozen=True)
class ScorecardLockLease:
    lock_token: str
    fencing_token: int


@dataclass(frozen=True)
class DistributedReservation:
    reservation_id: str
    utc_day: str
    kind: str
    hits: int
    op_generation: int
    owner_token: str
    key_scope: str | None = None


@dataclass(frozen=True)
class SharedQuotaSnapshot:
    hits_today: int | None = None
    hits_limit: int | None = None
    uncertain_hits: int = 0
    quota_uncertain: bool = False
    reserved_live: int = 0
    reserved_fixture: int = 0
    reserved_scorecard: int = 0
    cooldown_remaining_seconds: int = 0
    telemetry_valid: bool = False
    utc_day: str | None = None
    probe_state: str | None = None
    probe_retry_after_seconds: int = 0
    probe_in_flight: bool = False

    @property
    def available_hits(self) -> int | None:
        if not self.telemetry_valid or self.hits_today is None or self.hits_limit is None:
            return None
        reserved = self.reserved_live + self.reserved_fixture + self.reserved_scorecard
        return max(0, (self.hits_limit - self.hits_today) - reserved - self.uncertain_hits)


@dataclass(frozen=True)
class SharedScheduleSnapshot:
    fence: int = 0
    last_live_sync_at: str | None = None
    last_fixture_sync_at: str | None = None
    last_completed_sync_at: str | None = None
    last_attempted_fetch_at: str | None = None
    next_live_refresh_at: str | None = None
    next_fixture_refresh_at: str | None = None
    scheduler_state: str | None = None
    error_category: str | None = None
    quota_key_scope: str | None = None


class CricketDataCoordinator:
    """Atomic Redis coordinator for leader leasing, shared quota, and scorecard locks."""

    def __init__(
        self,
        redis_mgr: RedisManager = redis_manager,
        *,
        quota_key_scope: str | None = None,
    ) -> None:
        self._redis_manager = redis_mgr
        self._owner_token = f"{uuid4().hex}-{secrets.token_hex(4)}"
        self._lease: LeaderLease | None = None
        self._quota_key_scope: str | None = quota_key_scope or None

    @property
    def quota_key_scope(self) -> str | None:
        return self._quota_key_scope

    def set_quota_key_scope(self, key_scope: str | None) -> None:
        self._quota_key_scope = key_scope or None

    @property
    def owner_token(self) -> str:
        return self._owner_token

    @property
    def lease(self) -> LeaderLease | None:
        return self._lease

    @property
    def is_leader(self) -> bool:
        return self._lease is not None

    def _client(self) -> Any | None:
        if not self._redis_manager.is_connected:
            return None
        return self._redis_manager.client

    def _mark_redis_failed(self, failed_client: Any, exc: BaseException) -> None:
        self._redis_manager.mark_connection_failed(
            failed_client=failed_client,
            reason=type(exc).__name__,
        )

    async def ensure_connected(self) -> bool:
        """Ensure the shared Redis client is connected, reconnecting with bounded backoff."""
        return await self._redis_manager.ensure_connected()

    def clear_local_lease(self) -> None:
        self._lease = None

    def clear_local_lease_if_fence(self, fencing_token: int) -> bool:
        """Clear local lease only when it still matches the specified fencing token."""
        lease = self._lease
        if lease is not None and lease.fencing_token == fencing_token:
            self._lease = None
            return True
        return False

    def _clear_lease_if_matches(self, expected_lease: LeaderLease | None) -> None:
        if expected_lease is None or self._lease == expected_lease:
            self._lease = None

    async def acquire_or_renew_leader(
        self,
        *,
        ttl_seconds: int = LEADER_LEASE_TTL_SECONDS,
    ) -> tuple[str, LeaderLease | None]:
        """Atomically acquire or renew leadership.

        Returns one of: ('acquired', lease), ('renewed', lease), ('busy', None), ('unavailable', None).
        """
        client = self._client()
        if client is None:
            self._lease = None
            return "unavailable", None
        try:
            res = await client.eval(
                _LUA_ACQUIRE_LEADER,
                2,
                LEADER_KEY,
                LEADER_FENCE_KEY,
                self._owner_token,
                int(ttl_seconds),
            )
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator leader acquire failed (%s).", type(exc).__name__)
            self._lease = None
            return "unavailable", None

        if not isinstance(res, (list, tuple)) or len(res) < 2:
            self._lease = None
            return "unavailable", None
        status = str(res[0])
        fence = _parse_optional_int(res[1])
        if status in {"acquired", "renewed"} and fence is not None and fence > 0:
            self._lease = LeaderLease(owner_token=self._owner_token, fencing_token=fence)
            return status, self._lease
        self._lease = None
        return "busy", None

    async def renew_leader(
        self,
        *,
        ttl_seconds: int = LEADER_LEASE_TTL_SECONDS,
        expected_lease: LeaderLease | None = None,
    ) -> bool:
        """Renew only if this exact owner:fence value still holds leadership."""
        lease = expected_lease if expected_lease is not None else self._lease
        client = self._client()
        if lease is None or client is None:
            self._clear_lease_if_matches(expected_lease)
            return False
        if expected_lease is not None and self._lease != expected_lease:
            return False
        try:
            ok = await client.eval(
                _LUA_RENEW_LEADER,
                1,
                LEADER_KEY,
                lease.redis_value,
                int(ttl_seconds),
            )
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator leader renew failed (%s).", type(exc).__name__)
            self._clear_lease_if_matches(lease)
            return False
        if int(ok or 0) == 1:
            return True
        self._clear_lease_if_matches(lease)
        return False

    async def release_leader(self, *, expected_lease: LeaderLease | None = None) -> bool:
        """Release leadership atomically only when this instance still owns the lease."""
        if expected_lease is not None:
            lease = expected_lease
            self._clear_lease_if_matches(expected_lease)
        else:
            lease = self._lease
            self._lease = None
        client = self._client()
        if lease is None or client is None:
            return False
        try:
            ok = await client.eval(_LUA_RELEASE_LEADER, 1, LEADER_KEY, lease.redis_value)
            return int(ok or 0) == 1
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator leader release failed (%s).", type(exc).__name__)
            return False

    async def server_utc_day(self) -> str | None:
        """Return the authoritative UTC calendar day (YYYY-MM-DD) from Redis server TIME."""
        client = self._client()
        if client is None:
            return None
        try:
            raw = await client.time()
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator Redis TIME failed (%s).", type(exc).__name__)
            return None
        if not isinstance(raw, (list, tuple)) or len(raw) < 1:
            return None
        secs = _parse_optional_int(raw[0])
        if secs is None or secs < 0:
            return None
        try:
            return datetime.fromtimestamp(secs, tz=timezone.utc).strftime("%Y-%m-%d")
        except (ValueError, OverflowError, OSError):
            return None

    async def seed_quota_if_absent(
        self,
        hits_today: int | None,
        hits_limit: int | None,
        *,
        utc_day: str | None = None,
        uncertain_hits: int = 0,
    ) -> bool:
        """Seed today's Redis quota hash strictly if the key does not exist at all."""
        if (
            isinstance(hits_today, bool)
            or isinstance(hits_limit, bool)
            or not isinstance(hits_today, int)
            or not isinstance(hits_limit, int)
            or hits_today < 0
            or hits_limit <= 0
        ):
            return False
        client = self._client()
        if client is None:
            return False
        explicit_day = utc_day is not None
        if explicit_day:
            day = normalize_utc_day(utc_day)
            if day is None:
                return False
        else:
            day = await self.server_utc_day()
            if day is None:
                return False
        safe_unc = (
            uncertain_hits
            if not isinstance(uncertain_hits, bool) and isinstance(uncertain_hits, int) and uncertain_hits > 0
            else 0
        )
        for attempt in range(2):
            try:
                res = await client.eval(
                    _LUA_SEED_QUOTA_IF_ABSENT,
                    1,
                    quota_key_for_day(day, self._quota_key_scope),
                    str(hits_today),
                    str(hits_limit),
                    QUOTA_KEY_TTL_SECONDS,
                    str(safe_unc),
                    day,
                )
            except (RedisError, OSError, TimeoutError) as exc:
                self._mark_redis_failed(client, exc)
                logger.warning("Cricket coordinator quota seed failed (%s).", type(exc).__name__)
                return False
            if not isinstance(res, (list, tuple)) or len(res) < 1:
                return False
            outcome = str(res[0])
            if outcome == "day_changed":
                srv_day = normalize_utc_day(str(res[1])) if len(res) >= 2 else None
                if explicit_day or srv_day is None or attempt == 1:
                    return False
                day = srv_day
                continue
            return outcome == "seeded"
        return False

    async def read_quota(self, *, utc_day: str | None = None) -> SharedQuotaSnapshot | None:
        """Read today's shared quota state using Redis server UTC day consistently."""
        client = self._client()
        if client is None:
            return None
        explicit_day = utc_day is not None
        if explicit_day:
            day = normalize_utc_day(utc_day)
            if day is None:
                return None
        else:
            day = await self.server_utc_day()
            if day is None:
                return None
        raw: Any = None
        for attempt in range(2):
            try:
                raw = await client.eval(
                    _LUA_READ_QUOTA,
                    3,
                    quota_key_for_day(day, self._quota_key_scope),
                    reservations_key_for_day(day, self._quota_key_scope),
                    COOLDOWN_KEY,
                    QUOTA_KEY_TTL_SECONDS,
                    day,
                )
            except (RedisError, OSError, TimeoutError) as exc:
                self._mark_redis_failed(client, exc)
                logger.warning("Cricket coordinator quota read failed (%s).", type(exc).__name__)
                return None
            if isinstance(raw, (list, tuple)) and len(raw) >= 2 and str(raw[0]) == "day_changed":
                srv_day = normalize_utc_day(str(raw[1]))
                if explicit_day or srv_day is None or attempt == 1:
                    return None
                day = srv_day
                continue
            break
        if not isinstance(raw, (list, tuple)) or len(raw) < 8:
            return None
        raw_today = _parse_optional_int(raw[0])
        raw_limit = _parse_optional_int(raw[1])
        hits_today = raw_today if raw_today is not None and raw_today >= 0 else None
        hits_limit = raw_limit if raw_limit is not None and raw_limit > 0 else None
        cd_ms = _parse_non_negative_int(raw[7])
        probe_state = (str(raw[11]) or None) if len(raw) >= 12 else None
        probe_retry_ms = _parse_non_negative_int(raw[12]) if len(raw) >= 13 else 0
        probe_in_flight = (str(raw[13]) == "1") if len(raw) >= 14 else False
        reported_day = (normalize_utc_day(str(raw[14])) if len(raw) >= 15 else None) or day
        return SharedQuotaSnapshot(
            hits_today=hits_today,
            hits_limit=hits_limit,
            uncertain_hits=_parse_non_negative_int(raw[2]),
            quota_uncertain=(str(raw[3]) == "1"),
            reserved_live=_parse_non_negative_int(raw[4]),
            reserved_fixture=_parse_non_negative_int(raw[5]),
            reserved_scorecard=_parse_non_negative_int(raw[6]),
            cooldown_remaining_seconds=int((cd_ms + 999) // 1000) if cd_ms > 0 else 0,
            telemetry_valid=(hits_today is not None and hits_limit is not None),
            utc_day=reported_day,
            probe_state=probe_state,
            probe_retry_after_seconds=int((probe_retry_ms + 999) // 1000) if probe_retry_ms > 0 else 0,
            probe_in_flight=probe_in_flight,
        )

    async def reserve_daily_quota_probe(
        self,
        *,
        reserve_hits: int = 1,
        require_leader: bool = True,
        utc_day: str | None = None,
        allow_uncertainty_recovery: bool = False,
        min_reserve: int = 0,
        expected_lease: LeaderLease | None = None,
    ) -> tuple[str, DistributedReservation | None, SharedQuotaSnapshot | None]:
        """Atomically claim the single daily UTC or uncertainty-recovery telemetry probe.

        Uses Redis server TIME for UTC-day selection, never fabricates hits_today=0,
        defers briefly while previous-day reservations remain active across midnight,
        rolls over unresolved previous-day uncertainty once, enforces min_reserve and
        hits_limit strictly on uncertainty recovery probes, and enforces probe backoff.
        """
        client = self._client()
        if client is None:
            return "coordination_unavailable", None, None
        active_lease = expected_lease if expected_lease is not None else self._lease
        if require_leader and (active_lease is None or (expected_lease is not None and self._lease != expected_lease)):
            return "not_leader", None, None
        if isinstance(reserve_hits, bool) or not isinstance(reserve_hits, int) or reserve_hits <= 0:
            return "invalid_reservation", None, None
        safe_min_reserve = (
            min_reserve
            if not isinstance(min_reserve, bool) and isinstance(min_reserve, int) and min_reserve >= 0
            else 0
        )

        explicit_day = utc_day is not None
        if explicit_day:
            day = normalize_utc_day(utc_day)
            if day is None:
                return "invalid_utc_day", None, None
        else:
            day = await self.server_utc_day()
            if day is None:
                return "coordination_unavailable", None, None
        reservation_id = uuid4().hex
        expected_leader = active_lease.redis_value if active_lease is not None else ""
        res: Any = None
        for attempt in range(2):
            prev_day = previous_utc_day(day)
            try:
                res = await client.eval(
                    _LUA_RESERVE_QUOTA_PROBE,
                    6,
                    quota_key_for_day(day, self._quota_key_scope),
                    reservations_key_for_day(day, self._quota_key_scope),
                    COOLDOWN_KEY,
                    LEADER_KEY,
                    quota_key_for_day(prev_day, self._quota_key_scope),
                    reservations_key_for_day(prev_day, self._quota_key_scope),
                    self._owner_token,
                    reservation_id,
                    int(reserve_hits),
                    RESERVATION_TTL_SECONDS * 1000,
                    QUOTA_KEY_TTL_SECONDS,
                    "1" if require_leader else "0",
                    expected_leader,
                    day,
                    "1" if allow_uncertainty_recovery else "0",
                    int(safe_min_reserve),
                )
            except (RedisError, OSError, TimeoutError) as exc:
                self._mark_redis_failed(client, exc)
                logger.warning("Cricket coordinator daily quota probe reserve failed (%s).", type(exc).__name__)
                return "coordination_unavailable", None, None

            if isinstance(res, (list, tuple)) and len(res) >= 2 and str(res[0]) == "day_changed":
                srv_day = normalize_utc_day(str(res[1]))
                if explicit_day:
                    return "utc_day_mismatch", None, None
                if srv_day is None or attempt == 1:
                    return "coordination_unavailable", None, None
                day = srv_day
                continue
            break

        if not isinstance(res, (list, tuple)) or len(res) < 6:
            return "coordination_unavailable", None, None

        outcome = str(res[0])
        if outcome == "ok":
            op_gen = _parse_optional_int(res[1])
            if op_gen is None or op_gen <= 0:
                return "coordination_unavailable", None, None
            retry_ms = _parse_non_negative_int(res[5])
            raw_today = _parse_optional_int(res[6]) if len(res) >= 8 else None
            raw_limit = _parse_optional_int(res[7]) if len(res) >= 8 else None
            hits_today = raw_today if raw_today is not None and raw_today >= 0 else None
            hits_limit = raw_limit if raw_limit is not None and raw_limit > 0 else None
            snap = SharedQuotaSnapshot(
                hits_today=hits_today,
                hits_limit=hits_limit,
                uncertain_hits=_parse_non_negative_int(res[2]),
                quota_uncertain=(str(res[3]) == "1"),
                telemetry_valid=(hits_today is not None and hits_limit is not None),
                utc_day=day,
                probe_state="probing",
                probe_retry_after_seconds=int((retry_ms + 999) // 1000) if retry_ms > 0 else 0,
                probe_in_flight=True,
            )
            return (
                "ok",
                DistributedReservation(
                    reservation_id=reservation_id,
                    utc_day=day,
                    kind="quota_probe",
                    hits=reserve_hits,
                    op_generation=op_gen,
                    owner_token=self._owner_token,
                    key_scope=self._quota_key_scope,
                ),
                snap,
            )

        if outcome == "already_initialized":
            raw_today = _parse_optional_int(res[1])
            raw_limit = _parse_optional_int(res[2])
            hits_today = raw_today if raw_today is not None and raw_today >= 0 else None
            hits_limit = raw_limit if raw_limit is not None and raw_limit > 0 else None
            return (
                "already_initialized",
                None,
                SharedQuotaSnapshot(
                    hits_today=hits_today,
                    hits_limit=hits_limit,
                    uncertain_hits=_parse_non_negative_int(res[3]),
                    quota_uncertain=(str(res[4]) == "1"),
                    telemetry_valid=(hits_today is not None and hits_limit is not None),
                    utc_day=day,
                    probe_state="ready",
                ),
            )

        reason = str(res[1])
        if reason == "not_leader":
            self._clear_lease_if_matches(active_lease)
        cd_ms = _parse_non_negative_int(res[4])
        retry_ms = _parse_non_negative_int(res[5])
        raw_today = _parse_optional_int(res[6]) if len(res) >= 8 else None
        raw_limit = _parse_optional_int(res[7]) if len(res) >= 8 else None
        hits_today = raw_today if raw_today is not None and raw_today >= 0 else None
        hits_limit = raw_limit if raw_limit is not None and raw_limit > 0 else None
        return (
            reason,
            None,
            SharedQuotaSnapshot(
                hits_today=hits_today,
                hits_limit=hits_limit,
                uncertain_hits=_parse_non_negative_int(res[2]),
                quota_uncertain=(str(res[3]) == "1"),
                cooldown_remaining_seconds=int((cd_ms + 999) // 1000) if cd_ms > 0 else 0,
                telemetry_valid=(hits_today is not None and hits_limit is not None),
                utc_day=day,
                probe_state="probing" if reason == "probe_in_progress" else "awaiting_retry",
                probe_retry_after_seconds=int((retry_ms + 999) // 1000) if retry_ms > 0 else 0,
                probe_in_flight=(reason == "probe_in_progress"),
            ),
        )

    async def extend_probe_backoff(
        self,
        seconds: float,
        *,
        utc_day: str | None = None,
    ) -> int | None:
        """Extend the daily probe retry deadline monotonically without shortening backoff."""
        client = self._client()
        if client is None:
            return None
        if utc_day is not None:
            day = normalize_utc_day(utc_day)
            if day is None:
                return None
        else:
            day = await self.server_utc_day()
            if day is None:
                return None
        bounded_ms = int(max(1.0, min(float(seconds), float(COOLDOWN_MAX_TTL_SECONDS))) * 1000)
        try:
            rem_ms = await client.eval(
                _LUA_EXTEND_PROBE_BACKOFF,
                1,
                quota_key_for_day(day, self._quota_key_scope),
                str(bounded_ms),
                QUOTA_KEY_TTL_SECONDS,
            )
            parsed = _parse_non_negative_int(rem_ms)
            return int((parsed + 999) // 1000) if parsed > 0 else 0
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator probe backoff update failed (%s).", type(exc).__name__)
            return None

    async def reserve_quota(
        self,
        *,
        kind: str,
        reserve_hits: int,
        min_reserve: int,
        scorecard_required: int = 0,
        require_leader: bool = False,
        force: bool = False,
        utc_day: str | None = None,
        expected_lease: LeaderLease | None = None,
    ) -> tuple[str, DistributedReservation | None, SharedQuotaSnapshot | None]:
        """Atomically reserve quota using Redis server UTC day and leader fencing."""
        client = self._client()
        if client is None:
            return "coordination_unavailable", None, None
        active_lease = expected_lease if expected_lease is not None else self._lease
        if require_leader and (active_lease is None or (expected_lease is not None and self._lease != expected_lease)):
            return "not_leader", None, None
        if isinstance(reserve_hits, bool) or not isinstance(reserve_hits, int) or reserve_hits <= 0:
            return "invalid_reservation", None, None
        if (
            isinstance(min_reserve, bool)
            or not isinstance(min_reserve, int)
            or min_reserve < 0
            or isinstance(scorecard_required, bool)
            or not isinstance(scorecard_required, int)
            or scorecard_required < 0
        ):
            return "invalid_reservation", None, None

        explicit_day = utc_day is not None
        if explicit_day:
            day = normalize_utc_day(utc_day)
            if day is None:
                return "invalid_utc_day", None, None
        else:
            day = await self.server_utc_day()
            if day is None:
                return "coordination_unavailable", None, None
        reservation_id = uuid4().hex
        expected_leader = active_lease.redis_value if active_lease is not None else ""
        res: Any = None
        for attempt in range(2):
            try:
                res = await client.eval(
                    _LUA_RESERVE_QUOTA,
                    4,
                    quota_key_for_day(day, self._quota_key_scope),
                    reservations_key_for_day(day, self._quota_key_scope),
                    COOLDOWN_KEY,
                    LEADER_KEY,
                    self._owner_token,
                    reservation_id,
                    kind,
                    int(reserve_hits),
                    int(max(0, min_reserve)),
                    int(max(0, scorecard_required)),
                    RESERVATION_TTL_SECONDS * 1000,
                    QUOTA_KEY_TTL_SECONDS,
                    "1" if require_leader else "0",
                    expected_leader,
                    "1" if force else "0",
                    day,
                )
            except (RedisError, OSError, TimeoutError) as exc:
                self._mark_redis_failed(client, exc)
                logger.warning("Cricket coordinator quota reserve failed (%s).", type(exc).__name__)
                return "coordination_unavailable", None, None

            if isinstance(res, (list, tuple)) and len(res) >= 2 and str(res[0]) == "day_changed":
                srv_day = normalize_utc_day(str(res[1]))
                if explicit_day:
                    return "utc_day_mismatch", None, None
                if srv_day is None or attempt == 1:
                    return "coordination_unavailable", None, None
                day = srv_day
                continue
            break

        if not isinstance(res, (list, tuple)) or len(res) < 10:
            return "coordination_unavailable", None, None

        outcome = str(res[0])
        if outcome == "ok":
            op_gen = _parse_optional_int(res[1])
            hits_today = _parse_optional_int(res[2])
            hits_limit = _parse_optional_int(res[3])
            if op_gen is None or hits_today is None or hits_today < 0 or hits_limit is None or hits_limit <= 0:
                return "coordination_unavailable", None, None
            snap = SharedQuotaSnapshot(
                hits_today=hits_today,
                hits_limit=hits_limit,
                uncertain_hits=_parse_non_negative_int(res[4]),
                quota_uncertain=(str(res[5]) == "1"),
                reserved_live=_parse_non_negative_int(res[6]),
                reserved_fixture=_parse_non_negative_int(res[7]),
                reserved_scorecard=_parse_non_negative_int(res[8]),
                cooldown_remaining_seconds=0,
                telemetry_valid=True,
                utc_day=day,
            )
            return (
                "ok",
                DistributedReservation(
                    reservation_id=reservation_id,
                    utc_day=day,
                    kind=kind,
                    hits=reserve_hits,
                    op_generation=op_gen,
                    owner_token=self._owner_token,
                    key_scope=self._quota_key_scope,
                ),
                snap,
            )

        reason = str(res[1])
        if reason == "not_leader":
            self._clear_lease_if_matches(active_lease)
        raw_today = _parse_optional_int(res[2])
        raw_limit = _parse_optional_int(res[3])
        hits_today = raw_today if raw_today is not None and raw_today >= 0 else None
        hits_limit = raw_limit if raw_limit is not None and raw_limit > 0 else None
        cd_ms = _parse_non_negative_int(res[9])
        snap = SharedQuotaSnapshot(
            hits_today=hits_today,
            hits_limit=hits_limit,
            uncertain_hits=_parse_non_negative_int(res[4]),
            quota_uncertain=(str(res[5]) == "1"),
            reserved_live=_parse_non_negative_int(res[6]),
            reserved_fixture=_parse_non_negative_int(res[7]),
            reserved_scorecard=_parse_non_negative_int(res[8]),
            cooldown_remaining_seconds=int((cd_ms + 999) // 1000) if cd_ms > 0 else 0,
            telemetry_valid=(hits_today is not None and hits_limit is not None),
            utc_day=day,
        )
        return reason, None, snap

    async def release_reservation(
        self,
        reservation: DistributedReservation,
        *,
        uncertain_hits: int = 0,
    ) -> SharedQuotaSnapshot | None:
        """Atomically release only this owner's reservation, optionally recording uncertain hits."""
        client = self._client()
        if client is None:
            return None
        safe_unc = (
            uncertain_hits
            if not isinstance(uncertain_hits, bool) and isinstance(uncertain_hits, int) and uncertain_hits > 0
            else 0
        )
        try:
            res = await client.eval(
                _LUA_RELEASE_RESERVATION,
                2,
                quota_key_for_day(reservation.utc_day, reservation.key_scope),
                reservations_key_for_day(reservation.utc_day, reservation.key_scope),
                reservation.owner_token,
                reservation.reservation_id,
                str(safe_unc),
                QUOTA_KEY_TTL_SECONDS,
            )
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator reservation release failed (%s).", type(exc).__name__)
            return None
        if not isinstance(res, (list, tuple)) or len(res) < 8:
            return None
        raw_today = _parse_optional_int(res[1])
        raw_limit = _parse_optional_int(res[2])
        hits_today = raw_today if raw_today is not None and raw_today >= 0 else None
        hits_limit = raw_limit if raw_limit is not None and raw_limit > 0 else None
        return SharedQuotaSnapshot(
            hits_today=hits_today,
            hits_limit=hits_limit,
            uncertain_hits=_parse_non_negative_int(res[3]),
            quota_uncertain=(str(res[4]) == "1"),
            reserved_live=_parse_non_negative_int(res[5]),
            reserved_fixture=_parse_non_negative_int(res[6]),
            reserved_scorecard=_parse_non_negative_int(res[7]),
            telemetry_valid=(hits_today is not None and hits_limit is not None),
            utc_day=reservation.utc_day,
        )

    async def reconcile_and_release(
        self,
        reservation: DistributedReservation,
        *,
        hits_today: int | None,
        hits_limit: int | None,
        uncertain_hits_if_missing_today: int = 0,
        clear_probe_state: bool = False,
    ) -> SharedQuotaSnapshot | None:
        """Atomically reconcile authoritative provider quota and release this owner's reservation."""
        client = self._client()
        if client is None:
            return None
        valid_today = (
            not isinstance(hits_today, bool)
            and isinstance(hits_today, int)
            and hits_today >= 0
        )
        valid_limit = (
            not isinstance(hits_limit, bool)
            and isinstance(hits_limit, int)
            and hits_limit > 0
        )
        safe_unc = (
            uncertain_hits_if_missing_today
            if not isinstance(uncertain_hits_if_missing_today, bool)
            and isinstance(uncertain_hits_if_missing_today, int)
            and uncertain_hits_if_missing_today > 0
            else 0
        )
        try:
            res = await client.eval(
                _LUA_RECONCILE_AND_RELEASE,
                2,
                quota_key_for_day(reservation.utc_day, reservation.key_scope),
                reservations_key_for_day(reservation.utc_day, reservation.key_scope),
                reservation.owner_token,
                reservation.reservation_id,
                str(reservation.op_generation),
                str(hits_today) if valid_today else "",
                str(hits_limit) if valid_limit else "",
                str(safe_unc),
                QUOTA_KEY_TTL_SECONDS,
                "1" if clear_probe_state else "0",
            )
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator quota reconcile failed (%s).", type(exc).__name__)
            return None
        if not isinstance(res, (list, tuple)) or len(res) < 8:
            return None
        raw_today = _parse_optional_int(res[1])
        raw_limit = _parse_optional_int(res[2])
        parsed_today = raw_today if raw_today is not None and raw_today >= 0 else None
        parsed_limit = raw_limit if raw_limit is not None and raw_limit > 0 else None
        return SharedQuotaSnapshot(
            hits_today=parsed_today,
            hits_limit=parsed_limit,
            uncertain_hits=_parse_non_negative_int(res[3]),
            quota_uncertain=(str(res[4]) == "1"),
            reserved_live=_parse_non_negative_int(res[5]),
            reserved_fixture=_parse_non_negative_int(res[6]),
            reserved_scorecard=_parse_non_negative_int(res[7]),
            telemetry_valid=(parsed_today is not None and parsed_limit is not None),
            utc_day=reservation.utc_day,
        )

    async def set_cooldown(self, seconds: float, *, reason: str = "provider") -> int | None:
        """Atomically extend shared cooldown (never shortens an existing Retry-After deadline)."""
        client = self._client()
        if client is None:
            return None
        bounded_ms = int(max(1.0, min(float(seconds), float(COOLDOWN_MAX_TTL_SECONDS))) * 1000)
        safe_reason = "".join(ch for ch in reason if ch.isalnum() or ch in {"_", "-"})[:32] or "provider"
        try:
            ttl_ms = await client.eval(
                _LUA_SET_COOLDOWN,
                1,
                COOLDOWN_KEY,
                str(bounded_ms),
                safe_reason,
            )
            parsed = _parse_non_negative_int(ttl_ms)
            return int((parsed + 999) // 1000) if parsed > 0 else 0
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator cooldown write failed (%s).", type(exc).__name__)
            return None

    async def read_manual_refresh_cooldown_remaining_seconds(self) -> int | None:
        """Read remaining shared manual-refresh cooldown (seconds) using Redis server TIME."""
        client = self._client()
        if client is None:
            return None
        try:
            raw_ms = await client.eval(
                _LUA_READ_MANUAL_REFRESH_COOLDOWN,
                1,
                MANUAL_REFRESH_COOLDOWN_KEY,
            )
            parsed = _parse_non_negative_int(raw_ms)
            return int((parsed + 999) // 1000) if parsed > 0 else 0
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning(
                "Cricket coordinator manual refresh cooldown read failed (%s).",
                type(exc).__name__,
            )
            return None

    async def claim_manual_refresh_cooldown(self, seconds: float) -> tuple[str, int]:
        """Atomically claim the shared manual-refresh cooldown across all instances.

        Returns ('ok', 0), ('busy', remaining_seconds), or ('unavailable', 0).
        """
        client = self._client()
        if client is None:
            return "unavailable", 0
        bounded_ms = int(max(1.0, min(float(seconds), 3600.0)) * 1000)
        try:
            res = await client.eval(
                _LUA_CLAIM_MANUAL_REFRESH_COOLDOWN,
                1,
                MANUAL_REFRESH_COOLDOWN_KEY,
                str(bounded_ms),
                self._owner_token,
            )
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning(
                "Cricket coordinator manual refresh cooldown claim failed (%s).",
                type(exc).__name__,
            )
            return "unavailable", 0
        if not isinstance(res, (list, tuple)) or len(res) < 2:
            return "unavailable", 0
        status = str(res[0])
        rem_ms = _parse_non_negative_int(res[1])
        if status == "ok":
            return "ok", 0
        if status == "busy":
            return "busy", int((rem_ms + 999) // 1000) if rem_ms > 0 else 1
        return "unavailable", 0

    async def acquire_scorecard_lock(
        self,
        match_id: str,
        *,
        fencing_token: int,
        ttl_seconds: int = SCORECARD_LOCK_TTL_SECONDS,
    ) -> ScorecardLockLease | None:
        """Atomically acquire a per-match single-flight Redis lock embedding a caller-allocated fence.

        Redis does NOT issue authoritative scorecard fencing tokens; callers allocate the
        durable monotonic token from PostgreSQL before acquiring this lock.
        """
        client = self._client()
        if client is None:
            return None
        if (
            isinstance(fencing_token, bool)
            or not isinstance(fencing_token, int)
            or fencing_token <= 0
            or isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, int)
            or ttl_seconds < 1
        ):
            logger.warning("Cricket coordinator rejected invalid scorecard lock parameters.")
            return None
        lock_token = f"{self._owner_token}:{uuid4().hex}:{fencing_token}"
        try:
            acquired = await client.set(
                scorecard_lock_key(match_id),
                lock_token,
                nx=True,
                ex=ttl_seconds,
            )
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator scorecard lock acquire failed (%s).", type(exc).__name__)
            return None
        if not acquired:
            return None
        return ScorecardLockLease(lock_token=lock_token, fencing_token=fencing_token)

    async def renew_scorecard_lock(
        self,
        match_id: str,
        lock_token: str,
        *,
        ttl_seconds: int = SCORECARD_LOCK_TTL_SECONDS,
    ) -> bool:
        """Atomically renew a per-match lock only if owned by this exact lock_token."""
        client = self._client()
        if client is None or not lock_token:
            return False
        try:
            ok = await client.eval(
                _LUA_RENEW_SCORECARD_LOCK,
                1,
                scorecard_lock_key(match_id),
                lock_token,
                int(ttl_seconds),
            )
            return int(ok or 0) == 1
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator scorecard lock renew failed (%s).", type(exc).__name__)
            return False

    async def release_scorecard_lock(self, match_id: str, lock_token: str) -> bool:
        """Atomically release a per-match lock only if owned by this exact lock_token."""
        client = self._client()
        if client is None or not lock_token:
            return False
        try:
            ok = await client.eval(
                _LUA_RELEASE_SCORECARD_LOCK,
                1,
                scorecard_lock_key(match_id),
                lock_token,
            )
            return int(ok or 0) == 1
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator scorecard lock release failed (%s).", type(exc).__name__)
            return False

    async def read_schedule(self) -> SharedScheduleSnapshot | None:
        client = self._client()
        if client is None:
            return None
        try:
            raw = await client.hgetall(SCHEDULE_KEY)
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator schedule read failed (%s).", type(exc).__name__)
            return None
        if not isinstance(raw, dict):
            return None
        return SharedScheduleSnapshot(
            fence=_parse_non_negative_int(raw.get("fence")),
            last_live_sync_at=raw.get("last_live_sync_at") or None,
            last_fixture_sync_at=raw.get("last_fixture_sync_at") or None,
            last_completed_sync_at=raw.get("last_completed_sync_at") or None,
            last_attempted_fetch_at=raw.get("last_attempted_fetch_at") or None,
            next_live_refresh_at=raw.get("next_live_refresh_at") or None,
            next_fixture_refresh_at=raw.get("next_fixture_refresh_at") or None,
            scheduler_state=raw.get("scheduler_state") or None,
            error_category=raw.get("error_category") or None,
            quota_key_scope=raw.get("quota_key_scope") or None,
        )

    async def update_schedule(
        self,
        *,
        last_live_sync_at: datetime | None = None,
        last_fixture_sync_at: datetime | None = None,
        last_completed_sync_at: datetime | None = None,
        last_attempted_fetch_at: datetime | None = None,
        update_next_live: bool = False,
        next_live_refresh_at: datetime | None = None,
        update_next_fixture: bool = False,
        next_fixture_refresh_at: datetime | None = None,
        scheduler_state: str | None = None,
        error_category: str | None = None,
        update_quota_key_scope: bool = False,
        quota_key_scope: str | None = None,
        expected_lease: LeaderLease | None = None,
    ) -> bool:
        """Update shared scheduler state only if this instance holds valid leader fencing."""
        lease = expected_lease if expected_lease is not None else self._lease
        client = self._client()
        if lease is None or client is None:
            return False
        if expected_lease is not None and self._lease != expected_lease:
            return False

        def _fmt(dt: datetime | None) -> str:
            if not isinstance(dt, datetime):
                return ""
            utc_dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
            return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

        try:
            res = await client.eval(
                _LUA_UPDATE_SCHEDULE,
                2,
                SCHEDULE_KEY,
                LEADER_KEY,
                lease.redis_value,
                str(lease.fencing_token),
                _fmt(last_live_sync_at),
                _fmt(last_fixture_sync_at),
                _fmt(last_completed_sync_at),
                _fmt(last_attempted_fetch_at),
                "1" if update_next_live else "0",
                _fmt(next_live_refresh_at),
                "1" if update_next_fixture else "0",
                _fmt(next_fixture_refresh_at),
                scheduler_state or "",
                error_category or "",
                SCHEDULE_KEY_TTL_SECONDS,
                "1" if update_quota_key_scope else "0",
                quota_key_scope or "",
            )
        except (RedisError, OSError, TimeoutError) as exc:
            self._mark_redis_failed(client, exc)
            logger.warning("Cricket coordinator schedule update failed (%s).", type(exc).__name__)
            return False
        if isinstance(res, (list, tuple)) and res and str(res[0]) == "ok":
            return True
        if isinstance(res, (list, tuple)) and len(res) >= 2 and str(res[1]) in {"not_leader", "stale_fence"}:
            self._clear_lease_if_matches(lease)
        return False
