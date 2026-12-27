-- Krikbuzz Live — Migration 0013: Durable PostgreSQL Scorecard Fencing Sequence & Column
--
-- DRAFT ONLY — DO NOT APPLY WITHOUT EXPLICIT OWNER APPROVAL.
--
-- Forward-only, additive, non-destructive migration preserving migrations 0001–0012.
-- Resolves Step 5.19 H-519a and Step 5.21 H-521a by replacing volatile Redis fencing-token
-- issuance with a WAL-durable, globally monotonic PostgreSQL BIGINT sequence stored on
-- public.external_match_scorecards. Redis remains strictly the per-match single-flight lock;
-- PostgreSQL is the sole authority for issuing fencing tokens and rejecting stale writes.
--
-- Transaction ownership:
--   - `backend/app/db/migrations.py` executes each migration inside `engine.begin()`,
--     so this file deliberately omits `BEGIN;` / `COMMIT;`.
--   - If executed manually via `psql`, pass `--single-transaction` (`-1`) so DDL,
--     `LOCK TABLE`, `setval()`, and grants commit atomically.
--
-- Dependencies:
--   - Requires migration 0007 (public.external_match_scorecards). Independent of 0012.
--
-- Access model:
--   - Existing RLS and anon/authenticated revocations on public.external_match_scorecards
--     remain unchanged.
--   - All privileges on public.external_match_scorecards_fence_seq are revoked from PUBLIC,
--     anon, and authenticated.
--   - Minimal USAGE privilege (sufficient for nextval() only; no UPDATE/setval/SELECT) is
--     granted to service_role if that role exists. If the backend connects as the migration
--     owner role (e.g. postgres), it already owns the sequence; if production uses a custom
--     non-owner database role, grant USAGE on this sequence to that role only.
--
-- CRITICAL DEPLOYMENT CUTOVER WARNING (do NOT coexist old and new token issuers):
--   MAX(scorecard_fence) in PostgreSQL does NOT capture an uncommitted token that an older
--   Redis-issuing backend instance may have already allocated. Before applying this migration:
--     1. Pause/stop or drain all old backend instances (stop issuing Redis scorecard tokens).
--     2. Wait for in-flight scorecard persistence workers to finish or be safely abandoned.
--     3. Wait out the old Redis scorecard lock TTL (120s) so no stale Redis lock remains.
--     4. Apply migration 0013 (initializes the sequence strictly above MAX(scorecard_fence)).
--     5. Start ONLY the new PostgreSQL-sequence-backed backend instances.
--     6. Optionally delete obsolete `krikbuzz:cricket-coord:scorecard-fence:*` keys in Redis
--        after cutover completes (no new code reads or writes them).
--
-- Rollback (manual emergency rollback only after rolling back backend code):
--   DROP SEQUENCE IF EXISTS public.external_match_scorecards_fence_seq;
--   ALTER TABLE public.external_match_scorecards
--       DROP CONSTRAINT IF EXISTS chk_external_match_scorecards_fence_non_negative;
--   ALTER TABLE public.external_match_scorecards
--       DROP COLUMN IF EXISTS scorecard_fence;

CREATE SEQUENCE IF NOT EXISTS public.external_match_scorecards_fence_seq
    AS bigint
    INCREMENT BY 1
    MINVALUE 1
    CACHE 1;

ALTER TABLE public.external_match_scorecards
    ADD COLUMN IF NOT EXISTS scorecard_fence bigint NOT NULL DEFAULT 0;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'chk_external_match_scorecards_fence_non_negative'
          AND conrelid = 'public.external_match_scorecards'::regclass
    ) THEN
        ALTER TABLE public.external_match_scorecards
            ADD CONSTRAINT chk_external_match_scorecards_fence_non_negative
            CHECK (scorecard_fence >= 0);
    END IF;
END $$;

-- Lock external_match_scorecards briefly so concurrent writers cannot interleave between
-- MAX(scorecard_fence) inspection and setval(). Empty tables and all-zero legacy rows leave
-- the fresh sequence uncalled so the first nextval() returns 1 (> 0). Re-running this block
-- never moves the sequence backward if it is already ahead of MAX(scorecard_fence).
DO $$
DECLARE
    v_max_fence bigint;
    v_last_val bigint;
    v_is_called boolean;
BEGIN
    LOCK TABLE public.external_match_scorecards IN SHARE ROW EXCLUSIVE MODE;
    SELECT COALESCE(MAX(scorecard_fence), 0)
      INTO v_max_fence
      FROM public.external_match_scorecards;
    SELECT last_value, is_called
      INTO v_last_val, v_is_called
      FROM public.external_match_scorecards_fence_seq;
    IF v_max_fence > 0 AND ((NOT v_is_called) OR v_last_val < v_max_fence) THEN
        PERFORM setval('public.external_match_scorecards_fence_seq', v_max_fence, true);
    END IF;
END $$;

REVOKE ALL ON SEQUENCE public.external_match_scorecards_fence_seq FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON SEQUENCE public.external_match_scorecards_fence_seq FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON SEQUENCE public.external_match_scorecards_fence_seq FROM authenticated;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
        GRANT USAGE ON SEQUENCE public.external_match_scorecards_fence_seq TO service_role;
    END IF;
END $$;
