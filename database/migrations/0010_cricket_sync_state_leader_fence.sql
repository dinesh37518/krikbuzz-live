-- Krikbuzz Live — Migration 0010: Monotonic Leader Fencing Token on cricket_sync_state
--
-- DRAFT ONLY — DO NOT APPLY WITHOUT EXPLICIT OWNER APPROVAL.
--
-- Forward-only, non-destructive migration preserving migrations 0001–0009.
-- Fixes Step 4.3 High Finding H3 (PostgreSQL fencing) by storing the Redis-issued
-- monotonic leader fencing token on public.cricket_sync_state so stale leaders
-- cannot overwrite sync state or match snapshots committed by a newer leader.
--
-- Backward compatibility & deployment order:
--   1. Existing rows receive leader_fence = 0 (metadata-only default in PostgreSQL 11+),
--      so the first active Redis leader lease (fence >= 1) advances 0 -> 1 cleanly.
--   2. Backend persistence dynamically detects this column via information_schema.columns.
--      While this migration is unapplied, fenced leader-owned DB writes fail closed
--      (no unfenced overwrite of cricket_sync_state or external_matches).
--   3. Existing RLS (enabled, deny-by-default) and REVOKE ALL grants for anon/authenticated
--      remain intact. Existing external_matches, external_match_scorecards, matches, and
--      balls tables are untouched.
--
-- Rollback (manual emergency rollback only if no longer needed):
--   ALTER TABLE public.cricket_sync_state
--       DROP CONSTRAINT IF EXISTS chk_cricket_sync_state_leader_fence_non_negative;
--   ALTER TABLE public.cricket_sync_state
--       DROP COLUMN IF EXISTS leader_fence;

ALTER TABLE public.cricket_sync_state
    ADD COLUMN IF NOT EXISTS leader_fence bigint NOT NULL DEFAULT 0;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'chk_cricket_sync_state_leader_fence_non_negative'
          AND conrelid = 'public.cricket_sync_state'::regclass
    ) THEN
        ALTER TABLE public.cricket_sync_state
            ADD CONSTRAINT chk_cricket_sync_state_leader_fence_non_negative
            CHECK (leader_fence >= 0);
    END IF;
END $$;
