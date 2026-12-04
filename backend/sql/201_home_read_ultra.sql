-- GH #374 / VI-197 (GH374-5): covering indexes + lean views eliminating remaining
-- cold-cache /api/read/home?leagues=all buffer amplification on multi-edition (115+ editions) seasons.
-- Deliberately omits `-- vega:online` because CREATE INDEX acquires SHARE locks on agg.* tables;
-- infra/aws/deploy.sh stops collection services before running vega.migrate (same contract as 199).
--
-- Covering indexes (Index-Only Scans, eliminating random heap page reads across wide/multi-season agg tables):
-- 1. player_season_stats_home_leaders: turns 400-column agg.player_season_stats season scans into ~400-page IOS.
-- 2. player_grade_editions_home_leaders: turns grade_leaders and leader_grades into pure IOS.
-- 3. player_match_grades_home_week: turns week_apps (minutes >= 60 AND z IS NOT NULL) into pure IOS.
--
-- Lean views (zero unnecessary joins):
-- 4. api.home_match_dates: pure core.matches + core.competition_seasons lookup (no rounds/provider_ids)
--    for indexed matches_season_utc_day window_raw, next_change_kickoffs, and competitions EXISTS checks.
-- 5. api.home_window_matches: lean dirty-standings match metadata (no assets, referees, venues, seasons,
--    competitions, or match/team provider_ids joins) replacing 15-join api.fixtures scans.
-- 6. api.home_team_names: pure core.teams name lookup for upcoming/billboard non-empty name filters.
-- 7. api.home_team_profiles: 1-row-per-team public key, name, and crest lookup for dirty standings.
-- 8. api.home_weekly_grades: pure agg.player_match_grades (z IS NOT NULL AND minutes >= 60) lookup matching
--    player_match_grades_home_week partial covering index; wide core.player_match_stats is deferred to shortlist.
SET LOCAL lock_timeout = '3s';

CREATE INDEX IF NOT EXISTS player_season_stats_home_leaders
  ON agg.player_season_stats (season_id, competition_season_id, player_id)
  INCLUDE (appearances, minutes, goals_sum, assists_sum, xg_sum, xg_n, xa_sum, xa_n)
  WHERE appearances > 0;

CREATE INDEX IF NOT EXISTS player_grade_editions_home_leaders
  ON agg.player_grade_editions (season_id, competition_season_id, player_id)
  INCLUDE (grade_minutes, grade_count, zm_sum);

CREATE INDEX IF NOT EXISTS player_match_grades_home_week
  ON agg.player_match_grades (season_id, match_id, player_id)
  INCLUDE (minutes, z)
  WHERE z IS NOT NULL AND minutes >= 60;

CREATE OR REPLACE VIEW api.home_match_dates AS
SELECT m.id AS match_id,
  m.season_id,
  m.competition_season_id,
  m.match_date AS day,
  m.kickoff_at,
  m.status::text AS status,
  m.home_team_id AS home_internal_id,
  m.away_team_id AS away_internal_id,
  m.home_score::float8 AS score_home,
  m.away_score::float8 AS score_away
FROM core.matches m
JOIN core.competition_seasons cs
  ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL;

CREATE OR REPLACE VIEW api.home_window_matches AS
SELECT m.id AS match_id,
  m.season_id,
  m.competition_season_id,
  coalesce(ck.provider_key, 'l_v' || lpad(cs.competition_id::text, 7, '0')) AS league_id,
  m.match_date AS day,
  m.kickoff_at,
  m.status::text AS status,
  m.has_playoff,
  r.name AS round_name,
  m.home_team_id AS home_internal_id,
  m.away_team_id AS away_internal_id,
  m.home_score::float8 AS score_home,
  m.away_score::float8 AS score_away
FROM core.matches m
JOIN core.competition_seasons cs
  ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
LEFT JOIN core.rounds r ON r.id = m.round_id
LEFT JOIN core.provider_ids ck
  ON ck.entity_type = 'competition' AND ck.provider = 'pitchapi'
 AND ck.entity_id = cs.competition_id AND ck.is_current;

CREATE OR REPLACE VIEW api.home_team_names AS
SELECT t.id AS team_internal_id,
  t.name
FROM core.teams t;

CREATE OR REPLACE VIEW api.home_team_profiles AS
SELECT t.id AS team_internal_id,
  coalesce(tk.provider_key, 't_v' || lpad(t.id::text, 7, '0')) AS team_id,
  t.name,
  a.source_url AS image_url
FROM core.teams t
LEFT JOIN core.assets a ON a.id = t.crest_asset_id
LEFT JOIN core.provider_ids tk
  ON tk.entity_type = 'team' AND tk.provider = 'pitchapi'
 AND tk.entity_id = t.id AND tk.is_current;

CREATE OR REPLACE VIEW api.home_weekly_grades AS
SELECT g.season_id,
  g.match_id,
  g.player_id,
  g.minutes,
  g.z::double precision AS grade_z
FROM agg.player_match_grades g
WHERE g.z IS NOT NULL AND g.minutes >= 60;

GRANT SELECT ON api.home_match_dates, api.home_window_matches, api.home_team_names, api.home_team_profiles, api.home_weekly_grades TO vega_read;
