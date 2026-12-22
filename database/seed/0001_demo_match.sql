-- Krikbuzz Live — Idempotent Demo Seed (0001_demo_match.sql)
--
-- Seeds:
-- - Two identifiable demo teams (KBS and NTC)
-- - One always-discoverable demo match with stable id = 'demo'
-- - Two initial innings rows starting honestly at 0/0 (0.0 overs)
--
-- Intentionally inserts NO fabricated ball-by-ball records.
-- Safe to execute repeatedly without creating duplicates.

INSERT INTO public.teams (name, short_name, logo_url)
VALUES
    ('Krikbuzz Strikers', 'KBS', NULL),
    ('Neon Titans', 'NTC', NULL)
ON CONFLICT ((upper(btrim(short_name)))) DO NOTHING;

WITH demo_teams AS (
    SELECT
        (SELECT id FROM public.teams WHERE upper(btrim(short_name)) = 'KBS' LIMIT 1) AS home_id,
        (SELECT id FROM public.teams WHERE upper(btrim(short_name)) = 'NTC' LIMIT 1) AS away_id
)
INSERT INTO public.matches (
    id,
    home_team_id,
    away_team_id,
    competition_name,
    venue,
    match_status,
    current_innings,
    scheduled_at
)
SELECT
    'demo',
    home_id,
    away_id,
    'Krikbuzz Demo Series',
    'Krikbuzz Digital Arena',
    'live',
    1,
    TIMESTAMPTZ '2026-12-22 12:00:00+00'
FROM demo_teams
WHERE home_id IS NOT NULL
  AND away_id IS NOT NULL
ON CONFLICT (id) DO NOTHING;

WITH demo_match AS (
    SELECT id, home_team_id, away_team_id
    FROM public.matches
    WHERE id = 'demo'
)
INSERT INTO public.innings (
    match_id,
    innings_number,
    batting_team_id,
    bowling_team_id,
    total_runs,
    wickets,
    legal_balls,
    extras,
    is_completed
)
SELECT id, 1, home_team_id, away_team_id, 0, 0, 0, 0, false FROM demo_match
UNION ALL
SELECT id, 2, away_team_id, home_team_id, 0, 0, 0, 0, false FROM demo_match
ON CONFLICT (match_id, innings_number) DO NOTHING;
