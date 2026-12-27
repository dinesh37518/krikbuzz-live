-- Krikbuzz Live — Migration 0008: AI Innings Summaries (Bonus G2)
--
-- DRAFTED FOR LOCAL VALIDATION ONLY — DO NOT APPLY TO PRODUCTION SUPABASE
-- WITHOUT EXPLICIT OWNER APPROVAL.
--
-- Forward-only, non-destructive migration preserving migrations 0001–0007.
-- Stores one idempotent summary per (innings_id, source_sequence_boundary),
-- enforces explicit status values, enables RLS, and revokes direct PostgREST access.

CREATE TABLE IF NOT EXISTS public.innings_summaries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    match_id text NOT NULL REFERENCES public.matches(id) ON DELETE RESTRICT,
    innings_id uuid NOT NULL REFERENCES public.innings(id) ON DELETE RESTRICT,
    innings_number smallint NOT NULL CHECK (innings_number >= 1),
    source_sequence_boundary bigint NOT NULL CHECK (source_sequence_boundary >= 0),
    final_score smallint NOT NULL DEFAULT 0 CHECK (final_score >= 0),
    final_wickets smallint NOT NULL DEFAULT 0 CHECK (final_wickets >= 0 AND final_wickets <= 10),
    final_overs text NOT NULL DEFAULT '0.0',
    overview_text text CHECK (overview_text IS NULL OR btrim(overview_text) <> ''),
    highlights_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    status text NOT NULL DEFAULT 'insufficient_data'
        CHECK (status IN ('completed', 'insufficient_data', 'failed')),
    model_name text CHECK (model_name IS NULL OR btrim(model_name) <> ''),
    error_category text CHECK (error_category IS NULL OR btrim(error_category) <> ''),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_innings_summaries_innings_boundary
        UNIQUE (innings_id, source_sequence_boundary),
    CONSTRAINT chk_innings_summaries_completed_highlights
        CHECK (status <> 'completed' OR jsonb_array_length(highlights_json) = 3)
);

CREATE INDEX IF NOT EXISTS idx_innings_summaries_match_id
    ON public.innings_summaries (match_id, innings_number);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_innings_summaries_set_updated_at'
          AND tgrelid = 'public.innings_summaries'::regclass
    ) THEN
        CREATE TRIGGER trg_innings_summaries_set_updated_at
            BEFORE UPDATE ON public.innings_summaries
            FOR EACH ROW
            EXECUTE FUNCTION public.set_updated_at();
    END IF;
END $$;

ALTER TABLE public.innings_summaries ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE public.innings_summaries FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE public.innings_summaries FROM authenticated;
    END IF;
END $$;
