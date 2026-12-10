-- Players & clubs read-API hotpath indexes and lean views (follow-up to 215).
-- Deliberately omits `-- vega:online` because CREATE INDEX acquires SHARE locks on core.* / agg.* tables;
-- infra/aws/deploy.sh stops worker and backfill before running vega.migrate (same contract as 196, 199, 201, 202, 215, 216).
--
-- Targets live /joueurs and /clubs slowness observed on db.t4g.medium (PostgreSQL 18):
-- 1. Covering indexes on core.lineup_players & core.player_match_stats for (player_id, season_id, match_id)
--    so api.player_match_keys runs as pure Index-Only Scans on /api/read/player.
-- 2. Covering indexes on agg.player_list_teams & agg.player_list_positions for per-player LATERAL probes,
--    early team_filter lookups, and position-group role aggregation on /api/read/players?detail=profile&whole=1.
-- 3. Append inline public-ID columns (team_public_id, player_public_id, keeper_public_id) to api.match_shots
--    via scalar subqueries hitting provider_ids_pitchapi_current (skipped when unselected, no SECURITY DEFINER barrier).
-- 4. Lean api.match_player_summary view replacing 10-table api.player_appearances scans inside match-record.mjs
--    and /api/matches/{id}/summary coverage counts.
-- 5. Lean api.club_directory_sides view replacing 16-table api.club_match_sides scans inside /api/read/clubs dirty_sides.
SET LOCAL lock_timeout = '3s';

-- 1. Covering & hotpath indexes ---------------------------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS lineup_players_player_season
  ON core.lineup_players (player_id, season_id, match_id);

CREATE INDEX IF NOT EXISTS player_match_stats_player_season_match
  ON core.player_match_stats (player_id, season_id, match_id);

CREATE INDEX IF NOT EXISTS player_list_teams_season_player_cover
  ON agg.player_list_teams (season_id, player_id, competition_season_id)
  INCLUDE (team_id, first_order);

CREATE INDEX IF NOT EXISTS player_list_positions_season_player_cover
  ON agg.player_list_positions (season_id, player_id, competition_season_id)
  INCLUDE (position_number, minutes, first_order);

CREATE INDEX IF NOT EXISTS player_list_teams_season_edition_team_cover
  ON agg.player_list_teams (season_id, competition_season_id, team_id)
  INCLUDE (player_id);

CREATE INDEX IF NOT EXISTS player_list_positions_season_edition_cover
  ON agg.player_list_positions (season_id, competition_season_id, player_id)
  INCLUDE (position_number, minutes, first_order);

-- 2. Optimized existing view (strictly column-compatible) -------------------------------------------------------------
-- Appends team_public_id, player_public_id, keeper_public_id at the end as scalar subqueries on
-- provider_ids_pitchapi_current: zero overhead when unselected (home.mjs, clubs.mjs), inline IOS when selected
-- (match-record.mjs, matches.mjs), and preserves NULLs identically to api.public_id().
CREATE OR REPLACE VIEW api.match_shots AS
SELECT s.season_id, s.match_id, s.shot_no, coalesce(s.provider_shot_key, s.shot_no::text) AS id,
  s.team_id, s.player_id, p.name AS player_name, s.keeper_id, k.name AS keeper_name,
  s.outcome::text AS type, s.body_part::text AS shot_type, s.situation::text AS situation,
  s.period::text AS period, s.x::numeric::float8 AS x, s.y::numeric::float8 AS y,
  s.xg::numeric::float8 AS xg, s.xgot::numeric::float8 AS xgot,
  s.minute::float8 AS minute, s.minute_added::float8 AS minute_added,
  s.goal_crossed_y::numeric::float8 AS goal_crossed_y, s.goal_crossed_z::numeric::float8 AS goal_crossed_z,
  s.blocked_x::numeric::float8 AS blocked_x, s.blocked_y::numeric::float8 AS blocked_y,
  (s.outcome = 'goal') AS is_goal, s.is_own_goal, s.is_on_target, s.is_blocked, s.is_inside_box AS inside_box,
  CASE WHEN s.team_id IS NOT NULL THEN coalesce(
    (SELECT tk.provider_key FROM core.provider_ids tk
      WHERE tk.entity_type = 'team' AND tk.entity_id = s.team_id AND tk.provider = 'pitchapi' AND tk.is_current),
    't_v' || lpad(s.team_id::text, 7, '0')) END AS team_public_id,
  CASE WHEN s.player_id IS NOT NULL THEN coalesce(
    (SELECT pk.provider_key FROM core.provider_ids pk
      WHERE pk.entity_type = 'player' AND pk.entity_id = s.player_id AND pk.provider = 'pitchapi' AND pk.is_current),
    'p_v' || lpad(s.player_id::text, 7, '0')) END AS player_public_id,
  CASE WHEN s.keeper_id IS NOT NULL THEN coalesce(
    (SELECT kk.provider_key FROM core.provider_ids kk
      WHERE kk.entity_type = 'player' AND kk.entity_id = s.keeper_id AND kk.provider = 'pitchapi' AND kk.is_current),
    'p_v' || lpad(s.keeper_id::text, 7, '0')) END AS keeper_public_id
FROM core.shots s
LEFT JOIN core.players p ON p.id = s.player_id
LEFT JOIN core.players k ON k.id = s.keeper_id;

-- 3. Lean player-summary & club-directory views -----------------------------------------------------------------------
-- Minimal per-match player coverage & public-id rows (drops matches/seasons/competitions/players/assets/teams joins).
CREATE OR REPLACE VIEW api.match_player_summary AS
SELECT s.season_id,
  s.match_id,
  s.player_id,
  coalesce(
    (SELECT pk.provider_key FROM core.provider_ids pk
      WHERE pk.entity_type = 'player' AND pk.entity_id = s.player_id AND pk.provider = 'pitchapi' AND pk.is_current),
    'p_v' || lpad(s.player_id::text, 7, '0')) AS player_public_id,
  s.minutes_played::double precision AS minutes,
  COALESCE(s.xg, CASE WHEN s.touches IS NOT NULL AND z.xg THEN 0 ELSE NULL::integer END::real)::numeric::double precision AS xg,
  COALESCE(s.xa, CASE WHEN s.touches IS NOT NULL AND z.xa THEN 0 ELSE NULL::integer END::real)::numeric::double precision AS xa,
  CASE
    WHEN g.minutes >= 20 OR abs(g.z) >= 1::double precision
    THEN 100::double precision / (1::double precision + power(10::double precision, (- g.z) / 4.0::double precision))
    ELSE NULL::double precision
  END AS grade
FROM core.player_match_stats s
LEFT JOIN agg.match_zeros z ON z.season_id = s.season_id AND z.match_id = s.match_id
LEFT JOIN agg.player_match_grades g ON g.season_id = s.season_id AND g.match_id = s.match_id AND g.player_id = s.player_id
UNION ALL
SELECT lp.season_id,
  lp.match_id,
  lp.player_id,
  coalesce(
    (SELECT pk.provider_key FROM core.provider_ids pk
      WHERE pk.entity_type = 'player' AND pk.entity_id = lp.player_id AND pk.provider = 'pitchapi' AND pk.is_current),
    'p_v' || lpad(lp.player_id::text, 7, '0')) AS player_public_id,
  NULL::double precision AS minutes,
  NULL::double precision AS xg,
  NULL::double precision AS xa,
  NULL::double precision AS grade
FROM core.lineup_players lp
WHERE NOT EXISTS (
  SELECT 1 FROM core.player_match_stats x
  WHERE x.season_id = lp.season_id AND x.match_id = lp.match_id AND x.player_id = lp.player_id
);

-- Lean dirty-edition club directory sides (drops lineups x3, team_match_stats x2, match_coverage, seasons, home/away teams).
CREATE OR REPLACE VIEW api.club_directory_sides AS
SELECT m.id AS match_id,
  m.season_id,
  m.competition_season_id,
  coalesce(ck.provider_key, 'l_v' || lpad(cs.competition_id::text, 7, '0')) AS league_id,
  c.name AS league,
  c.country_code AS league_country,
  m.match_date AS date,
  m.kickoff_at AS time_utc,
  x.side,
  x.team_id,
  coalesce(tk.provider_key, 't_v' || lpad(x.team_id::text, 7, '0')) AS team_public_id,
  t.name,
  ti.source_url AS image_url,
  t.country_code AS country,
  x.own,
  x.against,
  (m.status = 'finished' AND x.own IS NOT NULL AND x.against IS NOT NULL) AS scored
FROM core.matches m
JOIN core.competition_seasons cs
  ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
JOIN core.competitions c ON c.id = cs.competition_id
CROSS JOIN LATERAL (VALUES
  ('home', m.home_team_id, m.home_score, m.away_score),
  ('away', m.away_team_id, m.away_score, m.home_score)
) AS x(side, team_id, own, against)
LEFT JOIN core.teams t ON t.id = x.team_id
LEFT JOIN core.assets ti ON ti.id = t.crest_asset_id
LEFT JOIN core.provider_ids tk
  ON tk.entity_type = 'team' AND tk.entity_id = x.team_id AND tk.provider = 'pitchapi' AND tk.is_current
LEFT JOIN core.provider_ids ck
  ON ck.entity_type = 'competition' AND ck.entity_id = cs.competition_id AND ck.provider = 'pitchapi' AND ck.is_current
WHERE m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL AND m.home_team_id <> m.away_team_id;

-- 4. Reader grants & data-version dependency tracking -----------------------------------------------------------------
GRANT SELECT ON
  api.match_shots,
  api.match_player_summary,
  api.club_directory_sides
TO vega_read;

SELECT ops.track_data_changes();
