-- Krikbuzz Live — Migration 0005: Over-based predictions and moderated fan chat
--
-- Forward-only, non-destructive migration preserving migrations 0001–0004.
-- Creates public.predictions and public.chat_messages with strict checks,
-- covering foreign-key indexes, updated_at triggers, RLS enabled, and
-- anon/authenticated privileges revoked for backend-only FastAPI access.

CREATE TABLE IF NOT EXISTS public.predictions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    match_id text NOT NULL REFERENCES public.matches(id) ON DELETE RESTRICT,
    innings_id uuid NOT NULL,
    user_id uuid NOT NULL REFERENCES public.users(id) ON DELETE RESTRICT,
    target_over_number integer NOT NULL CHECK (target_over_number >= 0),
    predicted_runs integer NOT NULL CHECK (predicted_runs >= 0 AND predicted_runs <= 60),
    actual_runs integer CHECK (actual_runs IS NULL OR actual_runs >= 0),
    points_awarded integer NOT NULL DEFAULT 0 CHECK (points_awarded >= 0),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'scored', 'void')),
    scored_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT fk_predictions_innings_match
        FOREIGN KEY (innings_id, match_id)
        REFERENCES public.innings(id, match_id)
        ON DELETE RESTRICT,
    CONSTRAINT uq_predictions_user_innings_over
        UNIQUE (user_id, innings_id, target_over_number),
    CONSTRAINT chk_predictions_scored_actual
        CHECK (status <> 'scored' OR actual_runs IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_predictions_innings_match_over_status
    ON public.predictions (innings_id, match_id, target_over_number, status);

CREATE INDEX IF NOT EXISTS idx_predictions_match_status_points
    ON public.predictions (match_id, status, points_awarded DESC);

CREATE TABLE IF NOT EXISTS public.chat_messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    match_id text NOT NULL REFERENCES public.matches(id) ON DELETE RESTRICT,
    user_id uuid NOT NULL REFERENCES public.users(id) ON DELETE RESTRICT,
    body text NOT NULL CHECK (btrim(body) <> '' AND char_length(body) <= 400),
    moderation_status text NOT NULL DEFAULT 'approved'
        CHECK (moderation_status IN ('approved', 'flagged', 'removed')),
    moderation_reason text CHECK (moderation_reason IS NULL OR btrim(moderation_reason) <> ''),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_match_created
    ON public.chat_messages (match_id, created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_chat_messages_user_id
    ON public.chat_messages (user_id);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_predictions_set_updated_at'
          AND tgrelid = 'public.predictions'::regclass
    ) THEN
        CREATE TRIGGER trg_predictions_set_updated_at
            BEFORE UPDATE ON public.predictions
            FOR EACH ROW
            EXECUTE FUNCTION public.set_updated_at();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_chat_messages_set_updated_at'
          AND tgrelid = 'public.chat_messages'::regclass
    ) THEN
        CREATE TRIGGER trg_chat_messages_set_updated_at
            BEFORE UPDATE ON public.chat_messages
            FOR EACH ROW
            EXECUTE FUNCTION public.set_updated_at();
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
