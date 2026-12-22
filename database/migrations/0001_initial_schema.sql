-- Krikbuzz Live — Migration 0001: Initial PostgreSQL Schema
-- Target: Supabase PostgreSQL (15+/17+)
--
-- Notes:
-- - Permanent source of truth for users, teams, matches, innings, and balls.
-- - Uses gen_random_uuid() (built into PostgreSQL 13+).
-- - Uses ON DELETE RESTRICT to protect historical match records from accidental cascades.
-- - Enables Row Level Security (RLS) on all public tables and revokes direct PostgREST
--   anon/authenticated access; all application access goes through the FastAPI backend.

-- 1. Migration history tracking (used by backend/app/db/migrations.py)
CREATE TABLE IF NOT EXISTS public.schema_migrations (
    version text PRIMARY KEY,
    checksum text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
);

-- 2. Utility trigger functions (SECURITY INVOKER, pinned empty search_path)
CREATE OR REPLACE FUNCTION public.set_updated_at()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
BEGIN
    NEW.updated_at := pg_catalog.now();
    RETURN NEW;
END;
$$;

-- 3. users (authentication & hashing implemented in Phase 02)
CREATE TABLE IF NOT EXISTS public.users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL CHECK (btrim(name) <> ''),
    email text NOT NULL CHECK (email = lower(btrim(email)) AND email <> ''),
    password_hash text,
    role text NOT NULL DEFAULT 'fan' CHECK (role IN ('fan', 'admin')),
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_users_email_normalized
    ON public.users (lower(btrim(email)));

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_users_set_updated_at'
          AND tgrelid = 'public.users'::regclass
    ) THEN
        CREATE TRIGGER trg_users_set_updated_at
            BEFORE UPDATE ON public.users
            FOR EACH ROW
            EXECUTE FUNCTION public.set_updated_at();
    END IF;
END $$;

-- 4. teams
CREATE TABLE IF NOT EXISTS public.teams (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL CHECK (btrim(name) <> ''),
    short_name text NOT NULL CHECK (short_name = upper(btrim(short_name)) AND short_name <> ''),
    logo_url text CHECK (logo_url IS NULL OR btrim(logo_url) <> ''),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_teams_short_name_normalized
    ON public.teams (upper(btrim(short_name)));

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_teams_set_updated_at'
          AND tgrelid = 'public.teams'::regclass
    ) THEN
        CREATE TRIGGER trg_teams_set_updated_at
            BEFORE UPDATE ON public.teams
            FOR EACH ROW
            EXECUTE FUNCTION public.set_updated_at();
    END IF;
END $$;

-- 5. matches (stable text identifier so the always-live demo match uses id = 'demo')
CREATE TABLE IF NOT EXISTS public.matches (
    id text PRIMARY KEY CHECK (id ~ '^[a-z0-9][a-z0-9_-]*$'),
    home_team_id uuid NOT NULL REFERENCES public.teams(id) ON DELETE RESTRICT,
    away_team_id uuid NOT NULL REFERENCES public.teams(id) ON DELETE RESTRICT,
    competition_name text NOT NULL CHECK (btrim(competition_name) <> ''),
    venue text NOT NULL CHECK (btrim(venue) <> ''),
    match_status text NOT NULL DEFAULT 'scheduled' CHECK (match_status IN ('scheduled', 'live', 'completed')),
    current_innings smallint NOT NULL DEFAULT 1 CHECK (current_innings >= 1),
    scheduled_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chk_matches_distinct_teams CHECK (home_team_id <> away_team_id)
);

CREATE INDEX IF NOT EXISTS idx_matches_status_scheduled_at
    ON public.matches (match_status, scheduled_at);

CREATE INDEX IF NOT EXISTS idx_matches_home_team_id
    ON public.matches (home_team_id);

CREATE INDEX IF NOT EXISTS idx_matches_away_team_id
    ON public.matches (away_team_id);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_matches_set_updated_at'
          AND tgrelid = 'public.matches'::regclass
    ) THEN
        CREATE TRIGGER trg_matches_set_updated_at
            BEFORE UPDATE ON public.matches
            FOR EACH ROW
            EXECUTE FUNCTION public.set_updated_at();
    END IF;
END $$;

-- 6. innings
CREATE TABLE IF NOT EXISTS public.innings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    match_id text NOT NULL REFERENCES public.matches(id) ON DELETE RESTRICT,
    innings_number smallint NOT NULL CHECK (innings_number >= 1),
    batting_team_id uuid NOT NULL REFERENCES public.teams(id) ON DELETE RESTRICT,
    bowling_team_id uuid NOT NULL REFERENCES public.teams(id) ON DELETE RESTRICT,
    total_runs integer NOT NULL DEFAULT 0 CHECK (total_runs >= 0),
    wickets smallint NOT NULL DEFAULT 0 CHECK (wickets >= 0 AND wickets <= 10),
    legal_balls integer NOT NULL DEFAULT 0 CHECK (legal_balls >= 0),
    extras integer NOT NULL DEFAULT 0 CHECK (extras >= 0),
    is_completed boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chk_innings_distinct_teams CHECK (batting_team_id <> bowling_team_id),
    CONSTRAINT uq_innings_match_number UNIQUE (match_id, innings_number),
    CONSTRAINT uq_innings_id_match UNIQUE (id, match_id)
);

-- uq_innings_match_number already indexes (match_id, innings_number) for match lookups.
CREATE INDEX IF NOT EXISTS idx_innings_batting_team_id
    ON public.innings (batting_team_id);

CREATE INDEX IF NOT EXISTS idx_innings_bowling_team_id
    ON public.innings (bowling_team_id);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_innings_set_updated_at'
          AND tgrelid = 'public.innings'::regclass
    ) THEN
        CREATE TRIGGER trg_innings_set_updated_at
            BEFORE UPDATE ON public.innings
            FOR EACH ROW
            EXECUTE FUNCTION public.set_updated_at();
    END IF;
END $$;

-- 7. balls (append-only delivery ledger; authoritative basis for scorecards & replay)
CREATE TABLE IF NOT EXISTS public.balls (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    match_id text NOT NULL REFERENCES public.matches(id) ON DELETE RESTRICT,
    innings_id uuid NOT NULL,
    sequence_number bigint NOT NULL CHECK (sequence_number >= 1),
    over_number integer NOT NULL CHECK (over_number >= 0),
    ball_in_over smallint NOT NULL CHECK (ball_in_over >= 1),
    batsman_runs smallint NOT NULL DEFAULT 0 CHECK (batsman_runs >= 0),
    extras smallint NOT NULL DEFAULT 0 CHECK (extras >= 0),
    total_runs smallint NOT NULL DEFAULT 0 CHECK (total_runs >= 0),
    extra_type text CHECK (
        extra_type IS NULL
        OR extra_type IN ('wide', 'no_ball', 'bye', 'leg_bye', 'penalty')
    ),
    is_wicket boolean NOT NULL DEFAULT false,
    wicket_type text CHECK (
        wicket_type IS NULL
        OR wicket_type IN (
            'bowled',
            'caught',
            'lbw',
            'run_out',
            'stumped',
            'hit_wicket',
            'retired_out',
            'obstructing_the_field',
            'timed_out',
            'hit_ball_twice'
        )
    ),
    is_legal_delivery boolean NOT NULL DEFAULT true,
    dismissal_details jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT fk_balls_innings_match
        FOREIGN KEY (innings_id, match_id)
        REFERENCES public.innings(id, match_id)
        ON DELETE RESTRICT,
    CONSTRAINT uq_balls_match_sequence UNIQUE (match_id, sequence_number),
    CONSTRAINT uq_balls_innings_position UNIQUE (innings_id, over_number, ball_in_over),
    CONSTRAINT chk_balls_total_runs_sum CHECK (total_runs = batsman_runs + extras),
    CONSTRAINT chk_balls_illegal_extras CHECK (
        extra_type IS NULL
        OR extra_type NOT IN ('wide', 'no_ball')
        OR is_legal_delivery = false
    ),
    CONSTRAINT chk_balls_wicket_type_requires_wicket CHECK (
        wicket_type IS NULL OR is_wicket = true
    )
);

-- uq_balls_match_sequence indexes (match_id, sequence_number) and match_id FK.
-- uq_balls_innings_position indexes (innings_id, over_number, ball_in_over) and innings_id FK.

-- Enforce strictly increasing sequence numbers per match under concurrent inserts.
CREATE OR REPLACE FUNCTION public.enforce_monotonic_ball_sequence()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
DECLARE
    current_max_seq bigint;
BEGIN
    -- Serialize inserts per match to prevent sequence races without table-wide locking.
    PERFORM 1
    FROM public.matches
    WHERE id = NEW.match_id
    FOR UPDATE;

    SELECT COALESCE(MAX(b.sequence_number), 0)
    INTO current_max_seq
    FROM public.balls AS b
    WHERE b.match_id = NEW.match_id;

    IF NEW.sequence_number <= current_max_seq THEN
        RAISE EXCEPTION
            'Ball sequence_number % must be greater than current maximum % for match %',
            NEW.sequence_number,
            current_max_seq,
            NEW.match_id
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END;
$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_balls_monotonic_sequence'
          AND tgrelid = 'public.balls'::regclass
    ) THEN
        CREATE TRIGGER trg_balls_monotonic_sequence
            BEFORE INSERT ON public.balls
            FOR EACH ROW
            EXECUTE FUNCTION public.enforce_monotonic_ball_sequence();
    END IF;
END $$;

-- 8. Supabase RLS & Data API privilege hardening (backend-only access model)
ALTER TABLE public.schema_migrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.teams ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.matches ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.innings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.balls ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE
            public.schema_migrations,
            public.users,
            public.teams,
            public.matches,
            public.innings,
            public.balls
        FROM anon;
        REVOKE EXECUTE ON FUNCTION public.set_updated_at() FROM anon;
        REVOKE EXECUTE ON FUNCTION public.enforce_monotonic_ball_sequence() FROM anon;
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE
            public.schema_migrations,
            public.users,
            public.teams,
            public.matches,
            public.innings,
            public.balls
        FROM authenticated;
        REVOKE EXECUTE ON FUNCTION public.set_updated_at() FROM authenticated;
        REVOKE EXECUTE ON FUNCTION public.enforce_monotonic_ball_sequence() FROM authenticated;
    END IF;
END $$;

REVOKE EXECUTE ON FUNCTION public.set_updated_at() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION public.enforce_monotonic_ball_sequence() FROM PUBLIC;
