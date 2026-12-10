-- Home, home-favourites, and substitutions read-API hotpath indexes & lean views (follow-up to 215/216/217).
-- Deliberately omits `-- vega:online` because CREATE INDEX acquires SHARE locks on core.* / agg.* tables;
-- infra/aws/deploy.sh stops worker and backfill before running vega.migrate (same contract as 196, 199, 201, 202, 215, 216, 217).
--
-- Targets live production bottlenecks & deploy smoke-check failures on db.t4g.medium (PostgreSQL 18):
-- 1. (season_id, [scope,] run_id) indexes on agg.team_power, agg.player_level, and agg.player_power so
--    freshness validators stop scanning 200+ historical runs x 35,000 rows (~600-2,000 ms -> <1 ms).
-- 2. Partial covering index player_match_stats_player_season_played_cover + matches_season_id_meta_cover
--    so /api/read/home leader_raw/leader_apps (~1,600 cold wide heap pages -> 0 heap fetches) and
--    /api/read/home-favourites followed_played run as Index-Only Scans.
-- 3. Partial covering indexes lineup_players_subs_cover, player_match_stats_played_goals_cover & match_events_change_cover
--    + single-pass api.team_change_matches (1 match_events scan per match instead of 3) for /api/teams/{id}/substitutions
--    (eliminating 3,857 ms Step 11c budget exceedance).
-- 4. Lean views api.home_leader_matches, api.home_finishing_stats, and api.home_player_played; append `grade`
--    to api.home_graded_appearances; eliminate SECURITY DEFINER api.public_id() in api.player_identities & api.team_identities.
-- 5. Tighter autovacuum/insert scale factors on agg.player_season_stats, agg.player_grade_editions, and
--    agg.player_list_editions so visibility maps stay clean for zero-heap-fetch Index-Only Scans.
SET LOCAL lock_timeout = '3s';

-- 1. Targeted covering & run-lookup indexes ---------------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS team_power_season_scope_run
  ON agg.team_power (season_id, scope, run_id);

CREATE INDEX IF NOT EXISTS player_level_season_run
  ON agg.player_level (season_id, run_id);

CREATE INDEX IF NOT EXISTS player_power_season_run
  ON agg.player_power (season_id, run_id)
  WHERE eligible OR rank IS NOT NULL;

CREATE INDEX IF NOT EXISTS player_match_stats_player_season_played_cover
  ON core.player_match_stats (player_id, season_id, match_id)
  INCLUDE (team_id, minutes_played)
  WHERE minutes_played > 0;

CREATE INDEX IF NOT EXISTS matches_season_id_meta_cover
  ON core.matches (season_id, id)
  INCLUDE (competition_season_id, match_date, kickoff_at);

CREATE INDEX IF NOT EXISTS lineup_players_subs_cover
  ON core.lineup_players (season_id, match_id, team_id, player_id)
  WHERE is_starter IS FALSE;

CREATE INDEX IF NOT EXISTS player_match_stats_played_goals_cover
  ON core.player_match_stats (season_id, match_id, player_id)
  INCLUDE (minutes_played, goals, assists)
  WHERE minutes_played > 0;

CREATE INDEX IF NOT EXISTS match_events_change_cover
  ON core.match_events (season_id, match_id, seq)
  INCLUDE (team_id, event_type, minute, period)
  WHERE event_type IN ('goal', 'substitution');

-- Keep visibility maps fresh on daily-rewritten wide aggregate tables for zero-heap-fetch Index-Only Scans.
ALTER TABLE agg.player_season_stats
  SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_vacuum_insert_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_grade_editions
  SET (fillfactor = 80, autovacuum_vacuum_scale_factor = 0.02, autovacuum_vacuum_insert_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);
ALTER TABLE agg.player_list_editions
  SET (autovacuum_vacuum_insert_scale_factor = 0.02);

-- 2. Optimized existing views (strictly column-compatible) ------------------------------------------------------------
-- Single-pass match_events scan per match (1 LATERAL scan instead of 3), preserving exact 206 columns & penalty exclusion.
CREATE OR REPLACE VIEW api.team_change_matches AS
SELECT m.season_id, m.home_team_id AS team_key, m.id AS match_key, m.competition_season_id,
  ev.change_minute,
  ev.scored_then::smallint AS goals_for_then, ev.conceded_then::smallint AS goals_against_then,
  m.home_score AS goals_for, m.away_score AS goals_against,
  ev.scored_total = m.home_score AND ev.conceded_total = m.away_score AS complete
FROM core.matches m
JOIN LATERAL (
  WITH e AS MATERIALIZED (
    SELECT seq, team_id, event_type, minute, period
    FROM core.match_events
    WHERE season_id = m.season_id AND match_id = m.id
      AND event_type IN ('goal', 'substitution')
      AND (event_type = 'goal' OR team_id = m.home_team_id)
  ), f AS (
    SELECT seq, minute FROM e WHERE event_type = 'substitution' ORDER BY seq LIMIT 1
  )
  SELECT f.minute AS change_minute,
    count(*) FILTER (WHERE e.event_type = 'goal' AND e.period IS DISTINCT FROM 'penalties' AND e.seq < f.seq AND e.team_id = m.home_team_id) AS scored_then,
    count(*) FILTER (WHERE e.event_type = 'goal' AND e.period IS DISTINCT FROM 'penalties' AND e.seq < f.seq AND e.team_id = m.away_team_id) AS conceded_then,
    count(*) FILTER (WHERE e.event_type = 'goal' AND e.period IS DISTINCT FROM 'penalties' AND e.team_id = m.home_team_id) AS scored_total,
    count(*) FILTER (WHERE e.event_type = 'goal' AND e.period IS DISTINCT FROM 'penalties' AND e.team_id = m.away_team_id) AS conceded_total
  FROM f LEFT JOIN e ON true
  GROUP BY f.seq, f.minute
) ev ON true
WHERE m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
UNION ALL
SELECT m.season_id, m.away_team_id AS team_key, m.id AS match_key, m.competition_season_id,
  ev.change_minute,
  ev.scored_then::smallint AS goals_for_then, ev.conceded_then::smallint AS goals_against_then,
  m.away_score AS goals_for, m.home_score AS goals_against,
  ev.scored_total = m.away_score AND ev.conceded_total = m.home_score AS complete
FROM core.matches m
JOIN LATERAL (
  WITH e AS MATERIALIZED (
    SELECT seq, team_id, event_type, minute, period
    FROM core.match_events
    WHERE season_id = m.season_id AND match_id = m.id
      AND event_type IN ('goal', 'substitution')
      AND (event_type = 'goal' OR team_id = m.away_team_id)
  ), f AS (
    SELECT seq, minute FROM e WHERE event_type = 'substitution' ORDER BY seq LIMIT 1
  )
  SELECT f.minute AS change_minute,
    count(*) FILTER (WHERE e.event_type = 'goal' AND e.period IS DISTINCT FROM 'penalties' AND e.seq < f.seq AND e.team_id = m.away_team_id) AS scored_then,
    count(*) FILTER (WHERE e.event_type = 'goal' AND e.period IS DISTINCT FROM 'penalties' AND e.seq < f.seq AND e.team_id = m.home_team_id) AS conceded_then,
    count(*) FILTER (WHERE e.event_type = 'goal' AND e.period IS DISTINCT FROM 'penalties' AND e.team_id = m.away_team_id) AS scored_total,
    count(*) FILTER (WHERE e.event_type = 'goal' AND e.period IS DISTINCT FROM 'penalties' AND e.team_id = m.home_team_id) AS conceded_total
  FROM f LEFT JOIN e ON true
  GROUP BY f.seq, f.minute
) ev ON true
WHERE m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL;

-- Replace per-row SECURITY DEFINER api.public_id() with LEFT JOIN core.provider_ids (uses provider_ids_pitchapi_current IOS).
CREATE OR REPLACE VIEW api.player_identities AS
SELECT p.id AS player_key,
  coalesce(pk.provider_key, 'p_v' || lpad(p.id::text, 7, '0')) AS player_id,
  p.name,
  ph.source_url AS image_url
FROM core.players p
LEFT JOIN core.assets ph ON ph.id = p.photo_asset_id
LEFT JOIN core.provider_ids pk
  ON pk.entity_type = 'player' AND pk.entity_id = p.id AND pk.provider = 'pitchapi' AND pk.is_current;

CREATE OR REPLACE VIEW api.team_identities AS
SELECT t.id AS team_key,
  coalesce(tk.provider_key, 't_v' || lpad(t.id::text, 7, '0')) AS team_id,
  t.name
FROM core.teams t
LEFT JOIN core.provider_ids tk
  ON tk.entity_type = 'team' AND tk.entity_id = t.id AND tk.provider = 'pitchapi' AND tk.is_current;

-- Append `grade` (same eligibility formula as api.player_appearances / api.home_player_matches) so potw recent_performances
-- can read grades directly without scanning 45 leaders x 40 matches in api.home_player_matches.
CREATE OR REPLACE VIEW api.home_graded_appearances AS
SELECT g.season_id,
  g.match_id,
  g.player_id,
  s.minutes_played::double precision AS minutes,
  s.goals::double precision AS goals,
  g.z::double precision AS grade_z,
  CASE
    WHEN g.minutes >= 20 OR abs(g.z) >= 1::double precision
    THEN 100::double precision / (1::double precision + power(10::double precision, (- g.z) / 4.0::double precision))
    ELSE NULL::double precision
  END AS grade
FROM agg.player_match_grades g
JOIN core.player_match_stats s
  ON s.season_id = g.season_id AND s.match_id = g.match_id AND s.player_id = g.player_id
WHERE g.z IS NOT NULL;

-- 3. Lean home & home-favourites views --------------------------------------------------------------------------------
-- Pure Index-Only Scan view for /api/read/home leader_raw (drops players/assets/teams/match_zeros/player_match_grades).
CREATE OR REPLACE VIEW api.home_leader_matches AS
SELECT s.season_id,
  s.match_id,
  s.player_id,
  s.team_id,
  s.minutes_played::double precision AS minutes
FROM core.player_match_stats s
WHERE s.minutes_played > 0;

-- Zero-join finishing stats directly on agg.player_list_editions (matches player_list_editions_finishing_cover IOS).
CREATE OR REPLACE VIEW api.home_finishing_stats AS
SELECT r.season_id,
  r.competition_season_id,
  r.player_id,
  r.finishing_goals,
  r.finishing_xg,
  r.finishing_count
FROM agg.player_list_editions r
WHERE r.finishing_count > 0;

-- Single-branch played appearances for /api/read/home-favourites (drops lineup_players UNION ALL anti-join,
-- match_zeros, player_match_grades, seasons, players, and assets; preserves lp.team_id fallback when s.team_id IS NULL).
CREATE OR REPLACE VIEW api.home_player_played AS
SELECT s.season_id,
  s.match_id,
  s.player_id,
  coalesce(s.team_id, lp.team_id) AS team_id,
  m.match_date AS date,
  t.name AS team,
  t.is_national AS team_is_national,
  c.country_code AS country,
  coalesce(cp.provider_key, 'l_v' || lpad(cs.competition_id::text, 7, '0')) AS league_id
FROM core.player_match_stats s
LEFT JOIN core.lineup_players lp
  ON lp.season_id = s.season_id AND lp.match_id = s.match_id AND lp.player_id = s.player_id AND s.team_id IS NULL
JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id
JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.season_id = s.season_id
JOIN core.competitions c ON c.id = cs.competition_id
LEFT JOIN core.teams t ON t.id = coalesce(s.team_id, lp.team_id)
LEFT JOIN core.provider_ids cp
  ON cp.entity_type = 'competition' AND cp.entity_id = cs.competition_id AND cp.provider = 'pitchapi' AND cp.is_current
WHERE s.minutes_played > 0;

-- 4. Reader grants & data-version dependency tracking -----------------------------------------------------------------
GRANT SELECT ON
  api.team_change_matches,
  api.player_identities,
  api.team_identities,
  api.home_graded_appearances,
  api.home_leader_matches,
  api.home_finishing_stats,
  api.home_player_played
TO vega_read;

SELECT ops.track_data_changes();
