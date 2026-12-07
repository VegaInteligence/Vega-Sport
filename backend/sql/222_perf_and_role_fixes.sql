-- vega:online
-- RDS performance & split-role security fixes (online: zero table DDL or index locks):
-- 1. agg.match_xpts_v3: mark SECURITY DEFINER with search_path = pg_catalog so public reads
--    of api.match_xpts under vega_read can read core.shots without 42501 permission denied.
-- 2. api.keeper_shot_totals: remove shared multi-season from_shots CTE so caller season_id
--    predicates (/api/players/{id}/faced) prune core.shots and core.opta_player_xmetrics partitions.
-- 3. api.home_importance_v2: push th.team_id IS NULL / ta.team_id IS NULL inside the LATERAL
--    fallback aggregates so core.team_seasons is never probed when agg.team_power matched.
SET LOCAL lock_timeout = '3s';

-- 1. agg.match_xpts_v3: SECURITY DEFINER boundary for api.match_xpts under vega_read.
CREATE OR REPLACE FUNCTION agg.match_xpts_v3(
  season_key smallint,
  match_key integer,
  team_key integer,
  opp_key integer,
  xg_for double precision,
  xg_against double precision
) RETURNS agg.xpts_result
LANGUAGE plpgsql STABLE PARALLEL SAFE SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  p_for double precision[];
  p_against double precision[];
  n_for integer := 0;
  n_against integer := 0;
BEGIN
  IF xg_for IS NULL OR xg_against IS NULL THEN
    RETURN NULL;
  END IF;
  -- Collapse same-team same-minute rebound shots via 1 - prod(1 - p_i).
  WITH match_shots AS (
    SELECT s.team_id,
      coalesce(s.minute, -1) AS minute,
      coalesce(s.minute_added, 0) AS minute_added,
      greatest(0::double precision, least(1::double precision, s.xg::double precision)) AS p
    FROM core.shots s
    WHERE s.season_id = season_key
      AND s.match_id = match_key
      AND s.team_id IN (team_key, opp_key)
      AND s.period IS DISTINCT FROM 'penalties'
      AND s.is_own_goal IS NOT TRUE
      AND s.xg IS NOT NULL
  ),
  collapsed AS (
    SELECT team_id,
      1.0 - exp(sum(ln(greatest(1e-9::double precision, 1.0 - p)))) AS p_seq
    FROM match_shots
    GROUP BY team_id, minute, minute_added
  )
  SELECT
    coalesce(array_agg(p_seq) FILTER (WHERE team_id = team_key), ARRAY[]::double precision[]),
    coalesce(array_agg(p_seq) FILTER (WHERE team_id = opp_key), ARRAY[]::double precision[]),
    count(*) FILTER (WHERE team_id = team_key),
    count(*) FILTER (WHERE team_id = opp_key)
  INTO p_for, p_against, n_for, n_against
  FROM collapsed;

  -- Use shot-by-shot Poisson-Binomial whenever shot coverage matches both sides (allowing true 0-shot sides).
  IF (n_for > 0 OR n_against > 0)
     AND (n_for > 0 OR xg_for = 0)
     AND (n_against > 0 OR xg_against = 0) THEN
    RETURN agg.xpts_shots(p_for, p_against);
  END IF;
  RETURN agg.xpts_v3(xg_for, xg_against);
END
$$;

REVOKE ALL ON FUNCTION agg.match_xpts_v3(smallint, integer, integer, integer, double precision, double precision) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agg.match_xpts_v3(smallint, integer, integer, integer, double precision, double precision) TO vega_calc, vega_read;

-- 2. api.keeper_shot_totals: partition-pruned without shared multi-season CTE materialization.
CREATE OR REPLACE VIEW api.keeper_shot_totals AS
SELECT s.season_id, s.keeper_id AS keeper_key,
  count(*)::integer AS shots,
  (count(*) FILTER (WHERE s.outcome = 'goal'))::integer AS goals,
  sum(s.xgot)::numeric::float8 AS xgot
FROM core.shots s
JOIN core.matches m ON m.season_id = s.season_id AND m.id = s.match_id AND m.status = 'finished'
WHERE s.keeper_id IS NOT NULL AND s.is_own_goal IS NOT TRUE AND s.is_on_target
  AND s.is_blocked IS NOT TRUE AND s.xgot IS NOT NULL AND s.period IS DISTINCT FROM 'penalties'
GROUP BY s.season_id, s.keeper_id
UNION ALL
SELECT x.season_id, x.player_id AS keeper_key,
  sum(pms.saves + pms.goals_conceded)::integer AS shots,
  sum(pms.goals_conceded)::integer AS goals,
  sum(coalesce(x.xgot_faced, pms.goals_conceded + coalesce(x.gsaa, 0)))::numeric::float8 AS xgot
FROM core.opta_player_xmetrics x
JOIN core.matches m ON m.season_id = x.season_id AND m.id = x.match_id AND m.status = 'finished'
JOIN core.player_match_stats pms
  ON pms.season_id = x.season_id AND pms.match_id = x.match_id AND pms.player_id = x.player_id
WHERE (x.xgot_faced IS NOT NULL OR x.gsaa IS NOT NULL)
  AND pms.saves IS NOT NULL AND pms.goals_conceded IS NOT NULL
  AND NOT EXISTS (
    SELECT 1
    FROM core.shots s
    JOIN core.matches m2 ON m2.season_id = s.season_id AND m2.id = s.match_id AND m2.status = 'finished'
    WHERE s.season_id = x.season_id AND s.keeper_id = x.player_id
      AND s.is_own_goal IS NOT TRUE AND s.is_on_target
      AND s.is_blocked IS NOT TRUE AND s.xgot IS NOT NULL AND s.period IS DISTINCT FROM 'penalties'
  )
GROUP BY x.season_id, x.player_id
HAVING sum(pms.saves + pms.goals_conceded) > 0
   AND sum(coalesce(x.xgot_faced, pms.goals_conceded + coalesce(x.gsaa, 0))) > 0;

GRANT SELECT ON api.keeper_shot_totals TO vega_read;

-- 3. api.home_importance_v2: guard LATERAL team_seasons fallback inside WHERE so matched teams short-circuit.
CREATE OR REPLACE FUNCTION api.home_importance_v2(season smallint, match_ids integer[])
RETURNS TABLE(match_id integer, weight double precision, home_win double precision, draw double precision, away_win double precision)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH picked AS MATERIALIZED (
    SELECT m.id, m.season_id, m.competition_season_id, m.round_id, m.home_team_id, m.away_team_id, coalesce(m.is_neutral, false) AS neutral
    FROM core.matches m WHERE m.id = ANY(match_ids) AND m.season_id = season
  ), latest_run AS MATERIALIZED (
    SELECT r.elo_home_advantage::double precision AS home FROM agg.power_runs r
    WHERE r.kind = 'elo' AND r.status = 'published' AND r.elo_home_advantage IS NOT NULL
    ORDER BY r.finished_at DESC NULLS LAST, r.id DESC LIMIT 1
  ), sides AS (
    SELECT p.*, cs.competition_id,
      coalesce(
        pr.multiplier,
        CASE
          WHEN co.name ~* '(u1[5-9]|u2[0-3]|youth|qualif|prelim)' THEN NULL
          WHEN cs.cup_key = 'world-cup-history' OR co.name ~* '^(fifa )?world cup$' THEN 1.30::numeric
          WHEN cs.cup_key IN ('euro', 'afcon', 'copa-america', 'asian-cup', 'gold-cup')
            OR co.name ~* '(uefa euro|european championship|copa am[eé]rica|africa cup of nations|afcon|afc asian cup|concacaf gold cup)' THEN 1.20::numeric
          WHEN cs.cup_key IN ('UEFA_1_champions-league', 'copa-libertadores', 'concacaf-champions', 'caf-champions-league')
            OR co.name ~* '(champions league|copa libertadores|concacaf champions)' THEN 1.15::numeric
          WHEN cs.cup_key = 'club-world-cup' OR co.name ~* 'club world cup' THEN 1.10::numeric
          WHEN cs.cup_key IN ('UEFA_1_europa-league', 'copa-sudamericana')
            OR co.name ~* '(europa league|copa sudamericana)' THEN 1.08::numeric
          WHEN cs.cup_key = 'nations-league'
            OR co.name ~* '(nations league|^fa cup$|coupe de france|copa del rey|dfb[- ]pokal|coppa italia)' THEN 1.05::numeric
          WHEN cs.cup_key = 'UEFA_1_conference-league'
            OR co.name ~* 'conference league' THEN 1.04::numeric
        END,
        1
      )::double precision * coalesce(rd.multiplier, 1)::double precision AS stakes,
      coalesce(th.elo::numeric::double precision, lh.level, lc.level::numeric::double precision) AS home_rating,
      coalesce(ta.elo::numeric::double precision, la.level, lc.level::numeric::double precision) AS away_rating,
      coalesce(rh.elo_home_advantage, ra.elo_home_advantage)::double precision AS run_home,
      CASE WHEN h.is_national AND a.is_national THEN 'nations' ELSE 'clubs' END AS scope
    FROM picked p
    JOIN core.competition_seasons cs ON cs.id = p.competition_season_id
    JOIN core.competitions co ON co.id = cs.competition_id
    LEFT JOIN core.provider_ids ck ON ck.entity_type = 'competition' AND ck.entity_id = cs.competition_id
      AND ck.provider = 'pitchapi' AND ck.is_current
    LEFT JOIN core.home_stakes pr ON pr.kind = 'prestige' AND pr.key = ck.provider_key
    LEFT JOIN core.rounds r ON r.id = p.round_id
    LEFT JOIN core.home_stakes rd ON rd.kind = 'round' AND rd.key = api.home_round_v2(r.stage::text, r.name)
    LEFT JOIN core.teams h ON h.id = p.home_team_id
    LEFT JOIN core.teams a ON a.id = p.away_team_id
    LEFT JOIN agg.team_power th ON th.season_id = p.season_id AND th.team_id = p.home_team_id
    LEFT JOIN agg.team_power ta ON ta.season_id = p.season_id AND ta.team_id = p.away_team_id
    LEFT JOIN agg.power_runs rh ON rh.id = th.run_id
    LEFT JOIN agg.power_runs ra ON ra.id = ta.run_id
    LEFT JOIN agg.league_levels lc ON lc.competition_id = cs.competition_id
    LEFT JOIN LATERAL (
      SELECT max(l.level)::numeric::double precision AS level FROM core.team_seasons ts
      JOIN core.competition_seasons c2 ON c2.id = ts.competition_season_id AND c2.season_id = p.season_id
      JOIN core.competitions co2 ON co2.id = c2.competition_id AND co2.kind = 'league'
      JOIN agg.league_levels l ON l.competition_id = c2.competition_id
      WHERE th.team_id IS NULL AND ts.team_id = p.home_team_id) lh ON th.team_id IS NULL
    LEFT JOIN LATERAL (
      SELECT max(l.level)::numeric::double precision AS level FROM core.team_seasons ts
      JOIN core.competition_seasons c2 ON c2.id = ts.competition_season_id AND c2.season_id = p.season_id
      JOIN core.competitions co2 ON co2.id = c2.competition_id AND co2.kind = 'league'
      JOIN agg.league_levels l ON l.competition_id = c2.competition_id
      WHERE ta.team_id IS NULL AND ts.team_id = p.away_team_id) la ON ta.team_id IS NULL
  )
  SELECT s.id,
    api.home_weight_v2(
      s.stakes, s.home_rating, s.away_rating, sc.centre, sc.divisor,
      f.home_win::double precision, f.away_win::double precision,
      CASE WHEN s.neutral THEN 0.0::double precision ELSE coalesce(s.run_home, (SELECT home FROM latest_run), 60.0::double precision) END
    ),
    f.home_win::double precision, f.draw::double precision, f.away_win::double precision
  FROM sides s
  JOIN core.home_level_scales sc ON sc.scope = s.scope
  LEFT JOIN agg.match_forecasts f ON f.match_id = s.id AND f.season_id = s.season_id
$$;

REVOKE ALL ON FUNCTION api.home_importance_v2(smallint, integer[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.home_importance_v2(smallint, integer[]) TO vega_read;

SELECT ops.track_data_changes();
