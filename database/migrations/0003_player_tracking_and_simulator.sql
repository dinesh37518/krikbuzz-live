-- Krikbuzz Live — Migration 0003: Structured player tracking and simulator state
--
-- Forward-only, non-destructive migration preserving migrations 0001 and 0002.
-- Adds dedicated striker, non-striker, bowler, and is_simulated columns so ordinary
-- player data never lives inside dismissal_details. Non-demo rows remain NULL.

-- 1. Structured match overs limit (used for innings completion rules)
ALTER TABLE public.matches
    ADD COLUMN IF NOT EXISTS overs_limit smallint NOT NULL DEFAULT 20
        CHECK (overs_limit >= 1 AND overs_limit <= 50);

-- 2. Current innings crease state & target tracking
ALTER TABLE public.innings
    ADD COLUMN IF NOT EXISTS striker_name text
        CHECK (striker_name IS NULL OR btrim(striker_name) <> ''),
    ADD COLUMN IF NOT EXISTS non_striker_name text
        CHECK (non_striker_name IS NULL OR btrim(non_striker_name) <> ''),
    ADD COLUMN IF NOT EXISTS bowler_name text
        CHECK (bowler_name IS NULL OR btrim(bowler_name) <> ''),
    ADD COLUMN IF NOT EXISTS next_batter_index smallint NOT NULL DEFAULT 2
        CHECK (next_batter_index >= 0),
    ADD COLUMN IF NOT EXISTS target_runs integer
        CHECK (target_runs IS NULL OR target_runs >= 1);

-- 3. Per-ball structured player tracking & explicit simulation marker
ALTER TABLE public.balls
    ADD COLUMN IF NOT EXISTS striker_name text
        CHECK (striker_name IS NULL OR btrim(striker_name) <> ''),
    ADD COLUMN IF NOT EXISTS non_striker_name text
        CHECK (non_striker_name IS NULL OR btrim(non_striker_name) <> ''),
    ADD COLUMN IF NOT EXISTS bowler_name text
        CHECK (bowler_name IS NULL OR btrim(bowler_name) <> ''),
    ADD COLUMN IF NOT EXISTS is_simulated boolean NOT NULL DEFAULT false;
