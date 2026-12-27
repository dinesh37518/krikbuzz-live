-- Krikbuzz Live — Migration 0011 (DRAFT — NOT APPLIED TO LIVE SUPABASE)
--
-- Forward-only, non-destructive migration preserving migrations 0001–0010 and all
-- existing public.chat_messages rows.
--
-- Purpose:
--   1. Add canonical PostgreSQL-generated monotonic BIGINT sequence (`seq`) on
--      public.chat_messages for deterministic cross-instance ordering and cursor
--      pagination (`after_seq` / `before_seq`). Existing rows are backfilled strictly
--      in chronological `(created_at ASC, id ASC)` order before enabling NOT NULL.
--   2. Add monotonic `moderation_rev` BIGINT counter on public.chat_messages (bumped
--      only on moderation state transitions) so reconnecting clients can receive
--      durable removal tombstones (`removed_tombstones` / `removed_message_ids` —
--      UUIDs and revisions only, never rejected message bodies) without clock skew
--      or re-surfacing moderated content.
--   3. Keep `created_at` (PostgreSQL DEFAULT now()) for display timestamps.
--
-- Transaction ownership:
--   - `backend/app/db/migrations.py` executes each migration inside `engine.begin()`,
--     so this file deliberately omits `BEGIN;` / `COMMIT;`.
--   - If running manually via `psql`, pass `--single-transaction` (`-1`) so DDL,
--     `LOCK TABLE`, backfill, and `setval()` execute atomically.
--
-- Access model:
--   - RLS remains enabled on public.chat_messages with anon/authenticated revoked.
--   - Sequences remain restricted to backend database role only.
--
-- Dependencies:
--   - Requires migrations 0005_predictions_and_chat.sql and
--     0006_prediction_bucket_scoring.sql to be applied first.
--
-- Rollback considerations (manual emergency rollback only):
--   - Do not drop columns if application instances depend on cursor sync.
--   - Otherwise:
--       DROP INDEX IF EXISTS public.idx_chat_messages_match_mod_rev;
--       DROP INDEX IF EXISTS public.idx_chat_messages_match_approved_seq;
--       DROP INDEX IF EXISTS public.idx_chat_messages_match_seq;
--       ALTER TABLE public.chat_messages DROP CONSTRAINT IF EXISTS uq_chat_messages_seq;
--       ALTER TABLE public.chat_messages DROP COLUMN IF EXISTS moderation_rev;
--       ALTER TABLE public.chat_messages DROP COLUMN IF EXISTS seq;
--       DROP SEQUENCE IF EXISTS public.chat_messages_mod_rev_seq;
--       DROP SEQUENCE IF EXISTS public.chat_messages_seq_seq;

CREATE SEQUENCE IF NOT EXISTS public.chat_messages_seq_seq AS bigint;
CREATE SEQUENCE IF NOT EXISTS public.chat_messages_mod_rev_seq AS bigint;

ALTER TABLE public.chat_messages
    ADD COLUMN IF NOT EXISTS seq bigint,
    ADD COLUMN IF NOT EXISTS moderation_rev bigint NOT NULL DEFAULT 0;

-- Acquire SHARE ROW EXCLUSIVE lock before backfilling seq and advancing sequences so
-- concurrent INSERT/UPDATE/DELETE writers cannot interleave between backfill and setval().
-- (No BEGIN/COMMIT here because backend/app/db/migrations.py owns the transaction.)
LOCK TABLE public.chat_messages IN SHARE ROW EXCLUSIVE MODE;

-- Deterministically backfill seq for any existing rows in historical order.
WITH ordered AS (
    SELECT
        id,
        row_number() OVER (ORDER BY created_at ASC, id ASC) AS rn
    FROM public.chat_messages
    WHERE seq IS NULL
),
base AS (
    SELECT COALESCE(MAX(seq), 0) AS max_seq
    FROM public.chat_messages
)
UPDATE public.chat_messages AS cm
SET seq = base.max_seq + ordered.rn
FROM ordered, base
WHERE cm.id = ordered.id;

-- Advance seq generator cleanly past the highest existing value.
SELECT setval(
    'public.chat_messages_seq_seq',
    GREATEST(COALESCE((SELECT MAX(seq) FROM public.chat_messages), 0), 1),
    (SELECT EXISTS (SELECT 1 FROM public.chat_messages))
);

-- Advance moderation_rev generator cleanly past any existing revision.
SELECT setval(
    'public.chat_messages_mod_rev_seq',
    GREATEST(COALESCE((SELECT MAX(moderation_rev) FROM public.chat_messages), 0), 1),
    (SELECT COALESCE(MAX(moderation_rev), 0) > 0 FROM public.chat_messages)
);

ALTER TABLE public.chat_messages
    ALTER COLUMN seq SET DEFAULT nextval('public.chat_messages_seq_seq'),
    ALTER COLUMN seq SET NOT NULL;

ALTER SEQUENCE public.chat_messages_seq_seq OWNED BY public.chat_messages.seq;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'uq_chat_messages_seq'
          AND conrelid = 'public.chat_messages'::regclass
    ) THEN
        ALTER TABLE public.chat_messages
            ADD CONSTRAINT uq_chat_messages_seq UNIQUE (seq);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_chat_messages_seq_positive'
          AND conrelid = 'public.chat_messages'::regclass
    ) THEN
        ALTER TABLE public.chat_messages
            ADD CONSTRAINT chk_chat_messages_seq_positive CHECK (seq >= 1);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_chat_messages_mod_rev_non_negative'
          AND conrelid = 'public.chat_messages'::regclass
    ) THEN
        ALTER TABLE public.chat_messages
            ADD CONSTRAINT chk_chat_messages_mod_rev_non_negative CHECK (moderation_rev >= 0);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_chat_messages_match_seq
    ON public.chat_messages (match_id, seq DESC);

CREATE INDEX IF NOT EXISTS idx_chat_messages_match_approved_seq
    ON public.chat_messages (match_id, seq DESC)
    WHERE moderation_status = 'approved';

CREATE INDEX IF NOT EXISTS idx_chat_messages_match_mod_rev
    ON public.chat_messages (match_id, moderation_rev DESC)
    WHERE moderation_rev > 0;

ALTER TABLE public.chat_messages ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON SEQUENCE public.chat_messages_seq_seq FROM PUBLIC;
REVOKE ALL ON SEQUENCE public.chat_messages_mod_rev_seq FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE public.chat_messages FROM anon;
        REVOKE ALL ON SEQUENCE public.chat_messages_seq_seq FROM anon;
        REVOKE ALL ON SEQUENCE public.chat_messages_mod_rev_seq FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE public.chat_messages FROM authenticated;
        REVOKE ALL ON SEQUENCE public.chat_messages_seq_seq FROM authenticated;
        REVOKE ALL ON SEQUENCE public.chat_messages_mod_rev_seq FROM authenticated;
    END IF;
END $$;
