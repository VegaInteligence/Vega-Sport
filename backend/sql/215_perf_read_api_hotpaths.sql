-- Read API hotpath indexes, lean key/metadata views, and single-pass manifest/nation views.
-- Deliberately omits `-- vega:online` because CREATE INDEX acquires SHARE locks on core.* / agg.* tables;
-- infra/aws/deploy.sh stops worker and backfill before running vega.migrate (same contract as 196, 199, 201, 202).
--
-- Targets live production Read API bottlenecks observed on db.t4g.medium (PostgreSQL 18):
-- 1. Covering index on core.provider_ids (entity_type, entity_id) INCLUDE (provider_key) for pitchapi current keys,
--    turning provider_ids LEFT JOINs across manifest, fixtures, rankings, players, clubs, and nations into Index-Only Scans.
-- 2. Partial covering index on agg.player_list_editions for home finishing_stats (eliminates 8s+ 503 on leagues=all)
--    and rollup_cover for /api/read/players directory version & base aggregation.
-- 3. Covering indexes on agg.team_power, agg.player_level, agg.player_power, agg.match_forecasts,
--    agg.match_lineup_forecasts, agg.match_forecast_log, agg.team_elo, core.teams, and core.matches(season_id, match_date, id).
-- 4. Lean key & metadata views (zero unnecessary joins) so COUNT(*), LIMIT/OFFSET page-key discovery, score joins,
--    and validator timestamps run as Index-Only Scans instead of joining 30k+ rows across 5-8 tables.
-- 5. Rewrite api.competitions without 3 correlated subqueries per row; append native_label to api.edition_keys for
--    /api/fixtures season partition pruning; eliminate per-row api.public_id() in api.home_internationals and
--    double-materialization in api.nation_list.
SET LOCAL lock_timeout = '3s';

-- 1. Covering & hotpath indexes ---------------------------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS provider_ids_pitchapi_current
  ON core.provider_ids (entity_type, entity_id)
  INCLUDE (provider_key)
  WHERE provider = 'pitchapi' AND is_current;

CREATE INDEX IF NOT EXISTS teams_country_cover
  ON core.teams (id)
  INCLUDE (country_code)
  WHERE country_code IS NOT NULL;

CREATE INDEX IF NOT EXISTS matches_season_day_id
  ON core.matches (season_id, match_date, id);

CREATE INDEX IF NOT EXISTS player_list_editions_finishing_cover
  ON agg.player_list_editions (season_id, competition_season_id, player_id)
  INCLUDE (finishing_goals, finishing_xg, finishing_count)
  WHERE finishing_count > 0;

CREATE INDEX IF NOT EXISTS player_list_editions_rollup_cover
  ON agg.player_list_editions (season_id, competition_season_id, player_id)
  INCLUDE (matches, total_minutes, unknown_matches, starts, known_starts);

CREATE INDEX IF NOT EXISTS team_power_season_scope_rank
  ON agg.team_power (season_id, scope, rank, team_id)
  INCLUDE (provisional, run_id);

CREATE INDEX IF NOT EXISTS player_level_season_score
  ON agg.player_level (season_id, player_id)
  INCLUDE (score, run_id);

CREATE INDEX IF NOT EXISTS player_power_season_score
  ON agg.player_power (season_id, player_id)
  INCLUDE (score, run_id)
  WHERE eligible OR rank IS NOT NULL;

CREATE INDEX IF NOT EXISTS match_forecasts_season_model
  ON agg.match_forecasts (season_id, model_id);

CREATE INDEX IF NOT EXISTS match_lineup_forecasts_season_computed
  ON agg.match_lineup_forecasts (season_id, computed_at);

CREATE INDEX IF NOT EXISTS match_forecast_log_season_computed
  ON agg.match_forecast_log (season_id, computed_at);

CREATE INDEX IF NOT EXISTS team_elo_team_latest
  ON agg.team_elo (team_id, kickoff_at DESC NULLS LAST)
  INCLUDE (elo_after);

-- 2. Optimized existing views (strictly column-compatible) ------------------------------------------------------------
CREATE OR REPLACE VIEW api.competitions AS
WITH cs_agg AS (
  SELECT cs.competition_id,
    array_agg(cs.native_label ORDER BY cs.season_id DESC, cs.id DESC)
      FILTER (WHERE cs.archive_key IS NULL AND cs.cup_key IS NULL) AS seasons,
    bool_or(cs.archive_key IS NOT NULL OR cs.cup_key IS NOT NULL) AS has_archive_or_cup,
    bool_or(cs.archive_key IS NULL AND cs.cup_key IS NULL) AS has_regular
  FROM core.competition_seasons cs
  GROUP BY cs.competition_id
)
SELECT coalesce(cp.provider_key, 'l_v' || lpad(c.id::text, 7, '0')) AS id,
  c.name, c.country_code AS country, c.kind::text AS kind,
  lg.source_url AS image_url,
  cs.seasons
FROM core.competitions c
LEFT JOIN cs_agg cs ON cs.competition_id = c.id
LEFT JOIN core.assets lg ON lg.id = c.logo_asset_id
LEFT JOIN core.provider_ids cp
  ON cp.entity_type = 'competition' AND cp.provider = 'pitchapi' AND cp.entity_id = c.id AND cp.is_current
WHERE coalesce(cs.has_archive_or_cup, false) = false
   OR coalesce(cs.has_regular, false) = true;

-- Appends native_label last (existing columns 1..5 unchanged) so /api/fixtures can push season_id filters.
CREATE OR REPLACE VIEW api.edition_keys AS
SELECT cs.id AS competition_season_id, cs.season_id, se.label AS season,
  coalesce(cp.provider_key, 'l_v' || lpad(cs.competition_id::text, 7, '0')) AS league_id,
  c.name AS league,
  cs.native_label
FROM core.competition_seasons cs
JOIN core.seasons se ON se.id = cs.season_id
JOIN core.competitions c ON c.id = cs.competition_id
LEFT JOIN core.provider_ids cp
  ON cp.entity_type = 'competition' AND cp.provider = 'pitchapi' AND cp.entity_id = cs.competition_id AND cp.is_current;

-- Replace per-row SECURITY DEFINER api.public_id() with LEFT JOIN core.provider_ids (uses provider_ids_pitchapi_current).
CREATE OR REPLACE FUNCTION api.home_internationals(start_day date, end_day date)
RETURNS TABLE(match_id text, match_date date, tournament text, home_id text, home_name text, home_score integer,
  home_page boolean, away_id text, away_name text, away_score integer, away_page boolean)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH editions AS MATERIALIZED (
    SELECT cs.id, split_part(cs.cup_key, ':', 2) AS competition, left(cs.cup_key, 11) = 'openligadb:' AS fast
    FROM core.competition_seasons cs
    WHERE cs.cup_key LIKE 'nations-results:%' OR cs.cup_key LIKE 'openligadb:nations-league:%'
  ), played AS MATERIALIZED (
    SELECT m.id, coalesce(m.match_date, (m.kickoff_at AT TIME ZONE 'Europe/Paris')::date) AS d,
      coalesce(h.merged_into, h.id) AS home, coalesce(a.merged_into, a.id) AS away, m.home_score, m.away_score,
      CASE WHEN e.competition = 'nations-league' THEN 'UEFA Nations League'
           WHEN e.competition = 'internationals' THEN r.name ELSE cs.cup_name END AS tournament, e.fast
    FROM editions e
    JOIN core.competition_seasons cs ON cs.id = e.id
    JOIN core.matches m ON m.competition_season_id = e.id
    JOIN core.teams h ON h.id = m.home_team_id
    JOIN core.teams a ON a.id = m.away_team_id
    LEFT JOIN core.rounds r ON r.id = m.round_id
    WHERE m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
      AND coalesce(m.match_date, (m.kickoff_at AT TIME ZONE 'Europe/Paris')::date) BETWEEN start_day AND end_day
  ), once AS (
    SELECT DISTINCT ON (p.d, least(p.home, p.away), greatest(p.home, p.away)) p.*
    FROM played p ORDER BY p.d, least(p.home, p.away), greatest(p.home, p.away), p.fast DESC, p.id
  ), elo AS MATERIALIZED (
    SELECT o.*, eh.elo AS home_elo, ea.elo AS away_elo
    FROM once o
    LEFT JOIN LATERAL (SELECT x.elo_after::float8 AS elo FROM agg.team_elo x WHERE x.team_id = o.home
      ORDER BY x.kickoff_at DESC NULLS LAST LIMIT 1) eh ON true
    LEFT JOIN LATERAL (SELECT x.elo_after::float8 AS elo FROM agg.team_elo x WHERE x.team_id = o.away
      ORDER BY x.kickoff_at DESC NULLS LAST LIMIT 1) ea ON true
  ), strength AS (
    SELECT e.*, (coalesce(e.home_elo, w.low) + coalesce(e.away_elo, w.low)) / 2 AS mean
    FROM elo e CROSS JOIN (SELECT min(least(home_elo, away_elo)) AS low FROM elo) w
  ), ranked AS (
    SELECT s.*, dense_rank() OVER (ORDER BY s.d DESC) AS day_number,
      row_number() OVER (PARTITION BY s.d ORDER BY s.mean DESC NULLS LAST, s.id) AS daily_number
    FROM strength s
  )
  SELECT coalesce(mk.provider_key, 'm_v' || lpad(k.id::text, 7, '0')), k.d, k.tournament,
    coalesce(hk.provider_key, 't_v' || lpad(k.home::text, 7, '0')), h.name, k.home_score::integer, coalesce(h.is_national, false),
    coalesce(ak.provider_key, 't_v' || lpad(k.away::text, 7, '0')), a.name, k.away_score::integer, coalesce(a.is_national, false)
  FROM ranked k
  JOIN core.teams h ON h.id = k.home
  JOIN core.teams a ON a.id = k.away
  LEFT JOIN core.provider_ids mk ON mk.entity_type = 'match' AND mk.provider = 'pitchapi' AND mk.entity_id = k.id AND mk.is_current
  LEFT JOIN core.provider_ids hk ON hk.entity_type = 'team' AND hk.provider = 'pitchapi' AND hk.entity_id = k.home AND hk.is_current
  LEFT JOIN core.provider_ids ak ON ak.entity_type = 'team' AND ak.provider = 'pitchapi' AND ak.entity_id = k.away AND ak.is_current
  WHERE k.day_number <= 4 AND k.daily_number <= 8
  ORDER BY k.d DESC, k.daily_number
$$;

-- Deduplicate unique national matches before joining competition_seasons and running adjacent-day dedup.
CREATE OR REPLACE FUNCTION api.nation_list(season_key smallint)
RETURNS TABLE(team_id text, team_key integer, name text, image_url text, matches integer, last_match date,
  elo float8, elo_at date, rank integer, season_elo float8, elo_change float8, season_matches integer,
  wins integer, draws integer, losses integer, result_sum float8, expected_sum float8)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH nations AS MATERIALIZED (
    SELECT t.id, t.name, t.crest_asset_id FROM core.teams t WHERE t.is_national AND t.merged_into IS NULL
  ), unique_games AS MATERIALIZED (
    SELECT g.match, g.d, g.h, g.v, least(g.h, g.v) AS a, greatest(g.h, g.v) AS b, g.edition,
      coalesce(cs.cup_key IS NULL AND cs.archive_key IS NULL, true) AS native,
      coalesce(CASE WHEN g.h <= g.v THEN g.hs ELSE g.vs END, -1) AS score_a,
      coalesce(CASE WHEN g.h <= g.v THEN g.vs ELSE g.hs END, -1) AS score_b,
      g.played, g.home_is_nat, g.away_is_nat
    FROM (
      SELECT m.id AS match, coalesce(m.match_date, m.kickoff_at::date) AS d, m.home_team_id AS h,
        m.away_team_id AS v, m.home_score AS hs, m.away_score AS vs, m.competition_season_id AS edition,
        (m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL) AS played,
        true AS home_is_nat,
        EXISTS (SELECT 1 FROM nations an WHERE an.id = m.away_team_id) AS away_is_nat
      FROM nations n JOIN core.matches m ON m.home_team_id = n.id
      UNION ALL
      SELECT m.id, coalesce(m.match_date, m.kickoff_at::date), m.home_team_id, m.away_team_id, m.home_score,
        m.away_score, m.competition_season_id,
        (m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL),
        false AS home_is_nat,
        true AS away_is_nat
      FROM nations n JOIN core.matches m ON m.away_team_id = n.id
      WHERE NOT EXISTS (SELECT 1 FROM nations hn WHERE hn.id = m.home_team_id)
    ) g
    LEFT JOIN core.competition_seasons cs ON cs.id = g.edition
  ), adjacent AS MATERIALIZED (
    SELECT x.a, x.b, x.score_a, x.score_b, x.w
    FROM (
      SELECT g.a, g.b, g.score_a, g.score_b, g.d AS w, g.d, g.edition FROM unique_games g WHERE g.d IS NOT NULL AND g.edition IS NOT NULL
      UNION ALL
      SELECT g.a, g.b, g.score_a, g.score_b, g.d - 1, g.d, g.edition FROM unique_games g WHERE g.d IS NOT NULL AND g.edition IS NOT NULL
    ) x
    GROUP BY x.a, x.b, x.score_a, x.score_b, x.w
    HAVING min(x.d) <> max(x.d) AND min(x.edition) <> max(x.edition)
  ), candidates AS MATERIALIZED (
    SELECT g.* FROM unique_games g WHERE EXISTS (
      SELECT 1 FROM adjacent j WHERE j.a = g.a AND j.b = g.b AND j.score_a = g.score_a AND j.score_b = g.score_b
        AND (g.d = j.w OR g.d = j.w + 1))
  ), absorbed AS MATERIALIZED (
    SELECT g.match FROM candidates g JOIN candidates k
      ON k.a = g.a AND k.b = g.b AND k.d = g.d + 1 AND k.score_a = g.score_a AND k.score_b = g.score_b
     AND k.edition <> g.edition AND (k.native > g.native OR (k.native = g.native AND k.match < g.match))
    UNION
    SELECT g.match FROM candidates g JOIN candidates k
      ON k.a = g.a AND k.b = g.b AND k.d = g.d - 1 AND k.score_a = g.score_a AND k.score_b = g.score_b
     AND k.edition <> g.edition AND (k.native > g.native OR (k.native = g.native AND k.match < g.match))
  ), surviving_sides AS (
    SELECT g.h AS team, g.d, g.a, g.b,
      CASE WHEN g.d IS NULL OR g.a IS NULL OR g.b IS NULL THEN g.match END AS solo,
      g.played
    FROM unique_games g
    WHERE g.home_is_nat AND NOT EXISTS (SELECT 1 FROM absorbed x WHERE x.match = g.match)
    UNION ALL
    SELECT g.v AS team, g.d, g.a, g.b,
      CASE WHEN g.d IS NULL OR g.a IS NULL OR g.b IS NULL THEN g.match END AS solo,
      g.played
    FROM unique_games g
    WHERE g.away_is_nat AND (NOT g.home_is_nat OR g.v IS DISTINCT FROM g.h)
      AND NOT EXISTS (SELECT 1 FROM absorbed x WHERE x.match = g.match)
  ), played AS MATERIALIZED (
    SELECT k.team, count(*)::integer AS matches, max(k.d) FILTER (WHERE k.played) AS last_match
    FROM (
      SELECT s.team, s.d, s.a, s.b, s.solo, bool_or(s.played) AS played
      FROM surviving_sides s
      GROUP BY 1, 2, 3, 4, 5
    ) k
    GROUP BY k.team
  )
  SELECT coalesce(tk.provider_key, 't_v' || lpad(n.id::text, 7, '0')), n.id, n.name, cr.source_url, p.matches, p.last_match,
    e.elo_after::numeric::float8, e.kickoff_at::date,
    tp.rank, tp.elo::numeric::float8, tp.elo_change::numeric::float8, tp.matches, tp.wins, tp.draws, tp.losses,
    tp.result_sum::numeric::float8, tp.expected_sum::numeric::float8
  FROM nations n
  JOIN played p ON p.team = n.id
  LEFT JOIN core.provider_ids tk ON tk.entity_type = 'team' AND tk.provider = 'pitchapi' AND tk.entity_id = n.id AND tk.is_current
  LEFT JOIN core.assets cr ON cr.id = n.crest_asset_id
  LEFT JOIN LATERAL (
    SELECT x.elo_after, x.kickoff_at FROM agg.team_elo x WHERE x.team_id = n.id ORDER BY x.kickoff_at DESC NULLS LAST LIMIT 1
  ) e ON true
  LEFT JOIN agg.team_power tp ON tp.season_id = season_key AND tp.team_id = n.id AND tp.scope = 'nations'
$$;

-- 3. Lean key & metadata views (zero unnecessary joins) ---------------------------------------------------------------
CREATE OR REPLACE VIEW api.award_race_keys AS
SELECT a.season_id, a.player_id AS player_key, a.rank, a.run_id
FROM agg.player_award a;

CREATE OR REPLACE VIEW api.player_levels_keys AS
SELECT p.season_id, p.player_id AS player_key, p.universe, p.position, p.rank,
  p.score::numeric::float8 AS score, p.run_id
FROM agg.player_level p;

CREATE OR REPLACE VIEW api.power_clubs_keys AS
SELECT p.season_id, p.scope, p.team_id AS team_key, p.rank, p.provisional, p.run_id
FROM agg.team_power p;

CREATE OR REPLACE VIEW api.power_players_keys AS
SELECT p.season_id, p.player_id AS player_key, p.universe, p.role, p.rank, p.role_rank,
  p.score::numeric::float8 AS score, p.eligible, p.linked, p.top_division,
  p.index::numeric::float8 AS index, p.index_season::numeric::float8 AS index_season, p.run_id
FROM agg.player_power p
WHERE p.eligible OR p.rank IS NOT NULL;

CREATE OR REPLACE VIEW api.power_run_times AS
SELECT r.id, r.kind, r.season_id, r.status, r.finished_at
FROM agg.power_runs r;

CREATE OR REPLACE VIEW api.level_run_times AS
SELECT r.id, r.season_id, r.version, r.status, r.finished_at
FROM agg.level_runs r;

CREATE OR REPLACE VIEW api.award_run_times AS
SELECT r.id, r.season_id, r.version, r.status, r.finished_at
FROM agg.award_runs r;

CREATE OR REPLACE VIEW api.match_forecasts_meta AS
SELECT f.season_id, o.fitted_at
FROM agg.match_forecasts f
JOIN agg.forecast_models o ON o.id = f.model_id;

CREATE OR REPLACE VIEW api.match_forecast_log_meta AS
SELECT l.match_id AS match_key, l.season_id, l.computed_at
FROM agg.match_forecast_log l;

-- 4. Reader grants & data-version dependency tracking -----------------------------------------------------------------
GRANT SELECT ON
  api.competitions,
  api.edition_keys,
  api.award_race_keys,
  api.player_levels_keys,
  api.power_clubs_keys,
  api.power_players_keys,
  api.power_run_times,
  api.level_run_times,
  api.award_run_times,
  api.match_forecasts_meta,
  api.match_forecast_log_meta
TO vega_read;

REVOKE ALL ON FUNCTION api.home_internationals(date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.home_internationals(date, date) TO vega_read;
REVOKE ALL ON FUNCTION api.nation_list(smallint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.nation_list(smallint) TO vega_read;

SELECT ops.track_data_changes();
