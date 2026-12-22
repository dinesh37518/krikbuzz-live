-- Krikbuzz Live — Migration 0004: Persisted AI ball commentary
--
-- Forward-only, non-destructive migration preserving migrations 0001–0003.
-- Enforces idempotency (one commentary record per ball/sequence), tracks explicit
-- generation status ('pending' | 'completed' | 'failed'), enables RLS, and revokes
-- direct PostgREST access for anon/authenticated roles.

CREATE TABLE IF NOT EXISTS public.ball_commentary (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    match_id text NOT NULL REFERENCES public.matches(id) ON DELETE RESTRICT,
    ball_id uuid NOT NULL REFERENCES public.balls(id) ON DELETE RESTRICT,
    sequence_number bigint NOT NULL CHECK (sequence_number >= 1),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'completed', 'failed')),
    commentary text CHECK (commentary IS NULL OR btrim(commentary) <> ''),
    model_name text CHECK (model_name IS NULL OR btrim(model_name) <> ''),
    attempts smallint NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    error_category text CHECK (error_category IS NULL OR btrim(error_category) <> ''),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_ball_commentary_match_sequence UNIQUE (match_id, sequence_number),
    CONSTRAINT uq_ball_commentary_ball_id UNIQUE (ball_id),
    CONSTRAINT chk_ball_commentary_completed_text CHECK (
        status <> 'completed' OR commentary IS NOT NULL
    )
);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_ball_commentary_set_updated_at'
          AND tgrelid = 'public.ball_commentary'::regclass
    ) THEN
        CREATE TRIGGER trg_ball_commentary_set_updated_at
            BEFORE UPDATE ON public.ball_commentary
            FOR EACH ROW
            EXECUTE FUNCTION public.set_updated_at();
    END IF;
END $$;

ALTER TABLE public.ball_commentary ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE public.ball_commentary FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE public.ball_commentary FROM authenticated;
    END IF;
END $$;
