-- Krikbuzz Live — Migration 0012 (DRAFT — NOT APPLIED TO LIVE SUPABASE)
--
-- Forward-only, additive, non-destructive migration preserving migrations 0001–0011,
-- public.matches, public.chat_messages, and public.external_matches unchanged.
--
-- Purpose:
--   1. Create public.external_match_updates to persist deduplicated factual score/status
--      snapshot updates (and optional non-blocking AI snapshot phrasing) strictly derived
--      from committed external provider syncs. This table does NOT fabricate or claim
--      ball-by-ball delivery data.
--   2. Create public.external_match_chat_messages mirroring public.chat_messages plus
--      migration 0011 cursor/tombstone semantics (`seq`, `moderation_rev`, moderation audit
--      fields, RLS, and advisory-lock-friendly sequencing), strictly scoped via FK to
--      public.external_matches(id) so internal/demo and external match chats cannot collide.
--
-- Transaction ownership:
--   - `backend/app/db/migrations.py` executes each migration inside `engine.begin()`,
--     so this file deliberately omits `BEGIN;` / `COMMIT;`.
--   - If executed manually via `psql`, pass `--single-transaction` (`-1`).
--
-- Access model:
--   - RLS is enabled on both tables with ALL privileges revoked from PUBLIC, anon, and
--     authenticated roles (including sequences). Backend FastAPI accesses via server role.
--
-- Dependencies:
--   - Requires migration 0001 (public.users, public.set_updated_at),
--     migration 0005/0006/0011 (chat conventions), and migration 0007
--     (public.external_matches).
--
-- Rollback considerations (manual emergency rollback only):
--   - Drop triggers, tables, and sequences only if no application instance depends on them:
--       DROP TABLE IF EXISTS public.external_match_chat_messages;
--       DROP SEQUENCE IF EXISTS public.external_chat_messages_mod_rev_seq;
--       DROP SEQUENCE IF EXISTS public.external_chat_messages_seq_seq;
--       DROP TABLE IF EXISTS public.external_match_updates;
--       DROP SEQUENCE IF EXISTS public.external_match_updates_seq_seq;

-- =========================================================================
-- 1. External Match Snapshot Updates (score/status changes; NOT ball-by-ball)
-- =========================================================================

CREATE SEQUENCE IF NOT EXISTS public.external_match_updates_seq_seq AS bigint;

CREATE TABLE IF NOT EXISTS public.external_match_updates (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq bigint NOT NULL DEFAULT nextval('public.external_match_updates_seq_seq'),
    match_id text NOT NULL REFERENCES public.external_matches(id) ON DELETE RESTRICT,
    fingerprint text NOT NULL,
    update_kind text NOT NULL DEFAULT 'snapshot'
        CHECK (update_kind IN ('snapshot', 'innings_change', 'status_change', 'result')),
    match_status text NOT NULL
        CHECK (match_status IN ('live', 'upcoming', 'completed', 'abandoned', 'postponed', 'unknown')),
    innings_label text,
    score_summary text,
    headline_text text NOT NULL CHECK (btrim(headline_text) <> ''),
    ai_commentary text,
    ai_model_name text,
    snapshot_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    provider_fetch_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_external_match_updates_seq UNIQUE (seq),
    CONSTRAINT uq_external_match_updates_match_fingerprint UNIQUE (match_id, fingerprint),
    CONSTRAINT chk_external_match_updates_seq_positive CHECK (seq >= 1),
    CONSTRAINT chk_external_match_updates_is_external
        CHECK (match_id <> 'demo' AND position(':' in match_id) > 1),
    CONSTRAINT chk_external_match_updates_fingerprint_nonempty
        CHECK (btrim(fingerprint) <> '')
);

ALTER SEQUENCE public.external_match_updates_seq_seq
    OWNED BY public.external_match_updates.seq;

CREATE INDEX IF NOT EXISTS idx_external_match_updates_match_seq
    ON public.external_match_updates (match_id, seq DESC);

ALTER TABLE public.external_match_updates ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.external_match_updates FROM PUBLIC;
REVOKE ALL ON SEQUENCE public.external_match_updates_seq_seq FROM PUBLIC;

-- =========================================================================
-- 2. External Match Moderated Fan Chat (isolated from public.chat_messages)
-- =========================================================================

CREATE SEQUENCE IF NOT EXISTS public.external_chat_messages_seq_seq AS bigint;
CREATE SEQUENCE IF NOT EXISTS public.external_chat_messages_mod_rev_seq AS bigint;

CREATE TABLE IF NOT EXISTS public.external_match_chat_messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    match_id text NOT NULL REFERENCES public.external_matches(id) ON DELETE RESTRICT,
    user_id uuid NOT NULL REFERENCES public.users(id) ON DELETE RESTRICT,
    body text NOT NULL CHECK (btrim(body) <> '' AND char_length(body) <= 400),
    moderation_status text NOT NULL DEFAULT 'approved'
        CHECK (moderation_status IN ('approved', 'pending_review', 'flagged', 'rejected', 'removed')),
    moderation_reason text CHECK (moderation_reason IS NULL OR btrim(moderation_reason) <> ''),
    reviewed_by uuid REFERENCES public.users(id) ON DELETE RESTRICT,
    reviewed_at timestamptz,
    seq bigint NOT NULL DEFAULT nextval('public.external_chat_messages_seq_seq'),
    moderation_rev bigint NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_external_chat_messages_seq UNIQUE (seq),
    CONSTRAINT chk_external_chat_messages_seq_positive CHECK (seq >= 1),
    CONSTRAINT chk_external_chat_messages_mod_rev_non_negative CHECK (moderation_rev >= 0),
    CONSTRAINT chk_external_chat_messages_is_external
        CHECK (match_id <> 'demo' AND position(':' in match_id) > 1)
);

ALTER SEQUENCE public.external_chat_messages_seq_seq
    OWNED BY public.external_match_chat_messages.seq;

CREATE INDEX IF NOT EXISTS idx_ext_chat_match_created
    ON public.external_match_chat_messages (match_id, created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_ext_chat_user_id
    ON public.external_match_chat_messages (user_id);

CREATE INDEX IF NOT EXISTS idx_ext_chat_reviewed_by
    ON public.external_match_chat_messages (reviewed_by)
    WHERE reviewed_by IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_ext_chat_moderation_created
    ON public.external_match_chat_messages (moderation_status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_ext_chat_match_seq
    ON public.external_match_chat_messages (match_id, seq DESC);

CREATE INDEX IF NOT EXISTS idx_ext_chat_match_approved_seq
    ON public.external_match_chat_messages (match_id, seq DESC)
    WHERE moderation_status = 'approved';

CREATE INDEX IF NOT EXISTS idx_ext_chat_match_mod_rev
    ON public.external_match_chat_messages (match_id, moderation_rev DESC)
    WHERE moderation_rev > 0;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_external_chat_messages_set_updated_at'
          AND tgrelid = 'public.external_match_chat_messages'::regclass
    ) THEN
        CREATE TRIGGER trg_external_chat_messages_set_updated_at
            BEFORE UPDATE ON public.external_match_chat_messages
            FOR EACH ROW
            EXECUTE FUNCTION public.set_updated_at();
    END IF;
END $$;

ALTER TABLE public.external_match_chat_messages ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.external_match_chat_messages FROM PUBLIC;
REVOKE ALL ON SEQUENCE public.external_chat_messages_seq_seq FROM PUBLIC;
REVOKE ALL ON SEQUENCE public.external_chat_messages_mod_rev_seq FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE public.external_match_updates FROM anon;
        REVOKE ALL ON SEQUENCE public.external_match_updates_seq_seq FROM anon;
        REVOKE ALL ON TABLE public.external_match_chat_messages FROM anon;
        REVOKE ALL ON SEQUENCE public.external_chat_messages_seq_seq FROM anon;
        REVOKE ALL ON SEQUENCE public.external_chat_messages_mod_rev_seq FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE public.external_match_updates FROM authenticated;
        REVOKE ALL ON SEQUENCE public.external_match_updates_seq_seq FROM authenticated;
        REVOKE ALL ON TABLE public.external_match_chat_messages FROM authenticated;
        REVOKE ALL ON SEQUENCE public.external_chat_messages_seq_seq FROM authenticated;
        REVOKE ALL ON SEQUENCE public.external_chat_messages_mod_rev_seq FROM authenticated;
    END IF;
END $$;
