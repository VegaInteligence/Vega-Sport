-- GH #374 / VI-197: eliminate /api/read/home?leagues=all 8 s statement_timeout (503 DATA_UNAVAILABLE)
-- on multi-edition (115+ editions, 22,000+ matches) seasons under db.t4g.medium cold cache.
-- Note: deliberately NOT marked `-- vega:online` because CREATE INDEX on core.matches takes a SHARE lock;
-- infra/aws/deploy.sh stops worker and backfill before applying this migration.
--
-- 1. Covering expression index on core.matches for UTC-day range scans used by windowed /api/read/home
--    and /api/read/home-local queries (matches_season_utc_day), replacing full-season api.fixtures scans.
-- 2. Lean base-table views for /api/read/home:
--    - api.home_match_meta: lightweight match metadata (season, edition, league_id, day, kickoff_at,
--      status, round_name) without teams/assets/referees/venues/match-key joins, for leader_apps,
--      champions_stages, competitions, and windowed match-id discovery.
--    - api.home_graded_appearances: inner join of agg.player_match_grades (z IS NOT NULL) and
--      core.player_match_stats (without players/teams/assets/match_zeros joins) for week_apps.
--    - api.home_player_names: direct player id -> name lookup for the small potw/others tie-break shortlist.
SET LOCAL lock_timeout = '3s';

CREATE INDEX IF NOT EXISTS matches_season_utc_day
  ON core.matches (
    season_id,
    (coalesce(match_date, (kickoff_at AT TIME ZONE 'UTC')::date)),
    competition_season_id,
    id
  );

CREATE OR REPLACE VIEW api.home_match_meta AS
SELECT m.id AS match_id,
  m.season_id,
  m.competition_season_id,
  coalesce(ck.provider_key, 'l_v' || lpad(cs.competition_id::text, 7, '0')) AS league_id,
  m.match_date AS day,
  m.kickoff_at,
  m.status::text AS status,
  r.name AS round_name
FROM core.matches m
JOIN core.competition_seasons cs
  ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
LEFT JOIN core.rounds r ON r.id = m.round_id
LEFT JOIN core.provider_ids ck
  ON ck.entity_type = 'competition' AND ck.provider = 'pitchapi'
 AND ck.entity_id = cs.competition_id AND ck.is_current;

CREATE OR REPLACE VIEW api.home_graded_appearances AS
SELECT g.season_id,
  g.match_id,
  g.player_id,
  s.minutes_played::double precision AS minutes,
  s.goals::double precision AS goals,
  g.z::double precision AS grade_z
FROM agg.player_match_grades g
JOIN core.player_match_stats s
  ON s.season_id = g.season_id AND s.match_id = g.match_id AND s.player_id = g.player_id
WHERE g.z IS NOT NULL;

CREATE OR REPLACE VIEW api.home_player_names AS
SELECT p.id AS player_id,
  p.name
FROM core.players p;

GRANT SELECT ON api.home_match_meta, api.home_graded_appearances, api.home_player_names TO vega_read;
