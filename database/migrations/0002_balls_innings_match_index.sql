-- Krikbuzz Live — Migration 0002: Index composite FK balls(innings_id, match_id)
--
-- Addresses the Supabase Performance Advisor notice (lint 0001_unindexed_foreign_keys)
-- on fk_balls_innings_match(innings_id, match_id) without modifying applied migration 0001.
-- Preserves all existing rows safely.

CREATE INDEX IF NOT EXISTS idx_balls_innings_id_match_id
    ON public.balls (innings_id, match_id);
