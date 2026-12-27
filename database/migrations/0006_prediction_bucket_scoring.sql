-- Krikbuzz Live — Migration 0006: Bucket-based prediction scoring & fail-closed chat moderation
--
-- Forward-only, non-destructive migration preserving migrations 0001–0005 and all existing rows.
-- 1. Adds predicted_bucket and actual_bucket ('0-5' | '6-10' | '11+') to public.predictions,
--    deterministically migrates any existing integer predictions, and makes predicted_runs nullable
--    so legacy data is preserved while new submissions store buckets exclusively.
-- 2. Extends public.chat_messages moderation_status to include 'pending_review' and 'rejected'
--    plus audited admin review metadata (reviewed_by, reviewed_at) with covering FK index.

ALTER TABLE public.predictions
    ADD COLUMN IF NOT EXISTS predicted_bucket text,
    ADD COLUMN IF NOT EXISTS actual_bucket text;

UPDATE public.predictions
SET predicted_bucket = CASE
    WHEN predicted_runs <= 5 THEN '0-5'
    WHEN predicted_runs <= 10 THEN '6-10'
    ELSE '11+'
END
WHERE predicted_bucket IS NULL;

UPDATE public.predictions
SET actual_bucket = CASE
    WHEN actual_runs <= 5 THEN '0-5'
    WHEN actual_runs <= 10 THEN '6-10'
    ELSE '11+'
END
WHERE actual_runs IS NOT NULL AND actual_bucket IS NULL;

ALTER TABLE public.predictions
    ALTER COLUMN predicted_runs DROP NOT NULL,
    ALTER COLUMN predicted_bucket SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_predictions_predicted_bucket'
          AND conrelid = 'public.predictions'::regclass
    ) THEN
        ALTER TABLE public.predictions
            ADD CONSTRAINT chk_predictions_predicted_bucket
            CHECK (predicted_bucket IN ('0-5', '6-10', '11+'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_predictions_actual_bucket'
          AND conrelid = 'public.predictions'::regclass
    ) THEN
        ALTER TABLE public.predictions
            ADD CONSTRAINT chk_predictions_actual_bucket
            CHECK (actual_bucket IS NULL OR actual_bucket IN ('0-5', '6-10', '11+'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_predictions_scored_bucket'
          AND conrelid = 'public.predictions'::regclass
    ) THEN
        ALTER TABLE public.predictions
            ADD CONSTRAINT chk_predictions_scored_bucket
            CHECK (status <> 'scored' OR actual_bucket IS NOT NULL);
    END IF;
END $$;

ALTER TABLE public.chat_messages
    ADD COLUMN IF NOT EXISTS reviewed_by uuid REFERENCES public.users(id) ON DELETE RESTRICT,
    ADD COLUMN IF NOT EXISTS reviewed_at timestamptz;

CREATE INDEX IF NOT EXISTS idx_chat_messages_reviewed_by
    ON public.chat_messages (reviewed_by)
    WHERE reviewed_by IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_chat_messages_moderation_created
    ON public.chat_messages (moderation_status, created_at DESC);

ALTER TABLE public.chat_messages
    DROP CONSTRAINT IF EXISTS chat_messages_moderation_status_check;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_chat_messages_moderation_status'
          AND conrelid = 'public.chat_messages'::regclass
    ) THEN
        ALTER TABLE public.chat_messages
            ADD CONSTRAINT chk_chat_messages_moderation_status
            CHECK (moderation_status IN ('approved', 'pending_review', 'flagged', 'rejected', 'removed'));
    END IF;
END $$;

ALTER TABLE public.predictions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.chat_messages ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE public.predictions FROM anon;
        REVOKE ALL ON TABLE public.chat_messages FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE public.predictions FROM authenticated;
        REVOKE ALL ON TABLE public.chat_messages FROM authenticated;
    END IF;
END $$;
