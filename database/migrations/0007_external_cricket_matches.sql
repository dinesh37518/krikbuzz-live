-- Krikbuzz Live — Migration 0007 (DRAFT — NOT APPLIED TO LIVE SUPABASE)
--
-- Forward-only migration isolating external real-world cricket provider matches
-- strictly away from public.matches (keeping match id='demo' and simulator balls separate).
--
-- Access model:
--   - RLS is enabled with no anon/authenticated policies and explicit REVOKE ALL,
--     so Supabase PostgREST/Data API denies direct public access by default.
--   - FastAPI backend connects as the privileged database owner/service role.
--
-- Rollback considerations (manual emergency rollback only if no dependent data is needed):
--   DROP TABLE IF EXISTS public.external_match_scorecards;
--   DROP TABLE IF EXISTS public.external_matches;
--   DROP TABLE IF EXISTS public.cricket_sync_state;

CREATE TABLE IF NOT EXISTS public.external_matches (
    id text PRIMARY KEY,
    provider text NOT NULL CHECK (btrim(provider) <> ''),
    provider_match_id text NOT NULL CHECK (btrim(provider_match_id) <> ''),
    name text NOT NULL CHECK (btrim(name) <> ''),
    match_status text NOT NULL CHECK (match_status IN ('live', 'upcoming', 'completed', 'abandoned', 'postponed', 'unknown')),
    status_text text,
    match_format text NOT NULL DEFAULT 'OTHER' CHECK (match_format IN ('TEST', 'ODI', 'LIST_A', 'T20', 'T10', 'OTHER')),
    category text NOT NULL DEFAULT 'other' CHECK (category IN ('international', 'domestic', 'franchise', 'other')),
    is_womens boolean NOT NULL DEFAULT false,
    tournament_name text,
    country text,
    venue text,
    scheduled_at timestamptz,
    scheduled_has_time boolean NOT NULL DEFAULT true,
    match_number_label text,
    series_match_number integer CHECK (series_match_number IS NULL OR series_match_number >= 1),
    series_total_matches integer CHECK (series_total_matches IS NULL OR series_total_matches >= 2),
    home_team_name text NOT NULL,
    home_team_short text,
    home_team_logo_url text,
    home_team_is_placeholder boolean NOT NULL DEFAULT false,
    away_team_name text NOT NULL,
    away_team_short text,
    away_team_logo_url text,
    away_team_is_placeholder boolean NOT NULL DEFAULT false,
    scores_json jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(scores_json) = 'array'),
    target_runs integer CHECK (target_runs IS NULL OR target_runs >= 0),
    toss_info text,
    result_summary text,
    winner text,
    source_endpoint text,
    source_updated_at timestamptz,
    last_provider_fetch_at timestamptz,
    last_successful_sync_at timestamptz,
    provider_updated_at timestamptz,
    status_confidence text NOT NULL DEFAULT 'unverified'
        CHECK (status_confidence IN ('verified', 'low', 'unverified')),
    status_reason text,
    raw_status_json jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(raw_status_json) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_external_matches_provider_id UNIQUE (provider, provider_match_id),
    CONSTRAINT chk_external_matches_not_demo CHECK (id <> 'demo'),
    CONSTRAINT chk_external_matches_canonical_id CHECK (id = provider || ':' || provider_match_id),
    CONSTRAINT chk_external_matches_series_total_gte_num CHECK (
        series_total_matches IS NULL
        OR series_match_number IS NULL
        OR series_total_matches >= series_match_number
    )
);

CREATE INDEX IF NOT EXISTS idx_external_matches_status_sched
    ON public.external_matches (match_status, scheduled_at ASC);

CREATE INDEX IF NOT EXISTS idx_external_matches_live_sched
    ON public.external_matches (scheduled_at ASC)
    WHERE match_status = 'live';

CREATE INDEX IF NOT EXISTS idx_external_matches_completed_sched
    ON public.external_matches (scheduled_at DESC NULLS LAST)
    WHERE match_status IN ('completed', 'abandoned');

CREATE INDEX IF NOT EXISTS idx_external_matches_format_category
    ON public.external_matches (match_format, category, is_womens);

CREATE INDEX IF NOT EXISTS idx_external_matches_tournament
    ON public.external_matches (tournament_name)
    WHERE tournament_name IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_external_matches_series_sched
    ON public.external_matches (lower(tournament_name), scheduled_at ASC)
    WHERE tournament_name IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_external_matches_home_team_lower
    ON public.external_matches (lower(home_team_name))
    WHERE NOT home_team_is_placeholder;

CREATE INDEX IF NOT EXISTS idx_external_matches_away_team_lower
    ON public.external_matches (lower(away_team_name))
    WHERE NOT away_team_is_placeholder;

CREATE TABLE IF NOT EXISTS public.external_match_scorecards (
    match_id text PRIMARY KEY REFERENCES public.external_matches(id) ON DELETE RESTRICT,
    innings_json jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(innings_json) = 'array'),
    partnerships_json jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(partnerships_json) = 'array'),
    ball_by_ball_available boolean NOT NULL DEFAULT false,
    ball_by_ball_json jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(ball_by_ball_json) = 'array'),
    toss_info text,
    result_summary text,
    winner text,
    player_of_the_match text,
    progress_json jsonb CHECK (progress_json IS NULL OR jsonb_typeof(progress_json) = 'object'),
    fetched_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.cricket_sync_state (
    provider text PRIMARY KEY,
    status text NOT NULL DEFAULT 'idle'
        CHECK (status IN ('not_configured', 'idle', 'healthy', 'stale', 'rate_limited', 'unavailable')),
    last_live_sync_at timestamptz,
    last_fixture_sync_at timestamptz,
    last_completed_sync_at timestamptz,
    last_attempted_fetch_at timestamptz,
    next_live_refresh_at timestamptz,
    scheduler_state text NOT NULL DEFAULT 'idle'
        CHECK (scheduler_state IN ('running', 'idle', 'stopped', 'paused_quota', 'backing_off')),
    hits_today integer CHECK (hits_today IS NULL OR hits_today >= 0),
    hits_limit integer CHECK (hits_limit IS NULL OR hits_limit >= 0),
    error_category text,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION public.sanitize_external_match_series_metadata()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
BEGIN
    IF NEW.series_match_number IS NOT NULL
       AND NEW.series_total_matches IS NOT NULL
       AND NEW.series_total_matches < NEW.series_match_number THEN
        IF TG_OP = 'UPDATE' THEN
            IF OLD.series_match_number IS NOT NULL
               AND OLD.series_total_matches IS NOT NULL
               AND OLD.series_total_matches >= OLD.series_match_number THEN
                NEW.series_match_number := OLD.series_match_number;
                NEW.series_total_matches := OLD.series_total_matches;
            ELSIF OLD.series_match_number IS NOT NULL AND OLD.series_total_matches IS NULL THEN
                NEW.series_match_number := OLD.series_match_number;
                NEW.series_total_matches := NULL;
            ELSIF OLD.series_total_matches IS NOT NULL AND OLD.series_match_number IS NULL THEN
                NEW.series_match_number := NULL;
                NEW.series_total_matches := OLD.series_total_matches;
            ELSE
                NEW.series_total_matches := NULL;
            END IF;
        ELSE
            NEW.series_total_matches := NULL;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_external_matches_sanitize_series'
          AND tgrelid = 'public.external_matches'::regclass
    ) THEN
        CREATE TRIGGER trg_external_matches_sanitize_series
            BEFORE INSERT OR UPDATE ON public.external_matches
            FOR EACH ROW
            EXECUTE FUNCTION public.sanitize_external_match_series_metadata();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_external_matches_set_updated_at'
          AND tgrelid = 'public.external_matches'::regclass
    ) THEN
        CREATE TRIGGER trg_external_matches_set_updated_at
            BEFORE UPDATE ON public.external_matches
            FOR EACH ROW
            EXECUTE FUNCTION public.set_updated_at();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_external_match_scorecards_set_updated_at'
          AND tgrelid = 'public.external_match_scorecards'::regclass
    ) THEN
        CREATE TRIGGER trg_external_match_scorecards_set_updated_at
            BEFORE UPDATE ON public.external_match_scorecards
            FOR EACH ROW
            EXECUTE FUNCTION public.set_updated_at();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_cricket_sync_state_set_updated_at'
          AND tgrelid = 'public.cricket_sync_state'::regclass
    ) THEN
        CREATE TRIGGER trg_cricket_sync_state_set_updated_at
            BEFORE UPDATE ON public.cricket_sync_state
            FOR EACH ROW
            EXECUTE FUNCTION public.set_updated_at();
    END IF;
END $$;

ALTER TABLE public.external_matches ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.external_match_scorecards ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.cricket_sync_state ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE public.external_matches FROM anon;
        REVOKE ALL ON TABLE public.external_match_scorecards FROM anon;
        REVOKE ALL ON TABLE public.cricket_sync_state FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE public.external_matches FROM authenticated;
        REVOKE ALL ON TABLE public.external_match_scorecards FROM authenticated;
        REVOKE ALL ON TABLE public.cricket_sync_state FROM authenticated;
    END IF;
END $$;
