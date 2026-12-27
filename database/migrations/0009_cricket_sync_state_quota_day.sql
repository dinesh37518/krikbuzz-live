-- Krikbuzz Live — Migration 0009: UTC Quota Day Tracking on cricket_sync_state
--
-- DRAFT ONLY — DO NOT APPLY WITHOUT EXPLICIT OWNER APPROVAL.
--
-- Forward-only, non-destructive migration preserving migrations 0001–0008.
-- Fixes Step 4.3 Critical Finding C1 by associating hits_today with its explicit
-- UTC calendar day so cross-day updates never apply plain GREATEST(hits_today).
--
-- Backward compatibility & deployment order:
--   1. Existing rows retain NULL quota_utc_day safely (no breaking NOT NULL/CHECK).
--   2. Backend persistence dynamically checks for this column via information_schema.columns;
--      it works safely both before and after this migration is applied.
--   3. Apply this migration before expecting explicit DB-backed UTC-day resets across restarts;
--      existing external_matches, external_match_scorecards, matches, and balls are untouched.
--
-- Rollback (manual emergency rollback only if no longer needed):
--   ALTER TABLE public.cricket_sync_state DROP COLUMN IF EXISTS quota_utc_day;

ALTER TABLE public.cricket_sync_state
    ADD COLUMN IF NOT EXISTS quota_utc_day date;
