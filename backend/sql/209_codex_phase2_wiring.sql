-- Codex review fixes (Lot C, PR #415): Phase 2 RDS production wiring.
-- 1. Fix api.keeper_shot_totals Opta fallback to count saves + goals_conceded (never player's own shots_on_target).
-- 2. Add agg.match_xpts_v3() (shot-by-shot agg.xpts_shots with same-minute rebound collapse + agg.xpts_v3 fallback)
--    and update api.match_xpts to share the exact same law as calculator.py.
-- 3. Make agg.match_zonal_ppda and agg.team_match_stats_enriched LATERAL pushdown-safe for production RDS.
SET LOCAL lock_timeout = '3s';

-- 1. api.keeper_shot_totals: Opta fallback uses true shots-on-target faced (saves + goals_conceded) from player_match_stats.
CREATE OR REPLACE VIEW api.keeper_shot_totals AS
WITH from_shots AS (
  SELECT s.season_id, s.keeper_id AS keeper_key,
    count(*)::integer AS shots,
    (count(*) FILTER (WHERE s.outcome = 'goal'))::integer AS goals,
    sum(s.xgot)::numeric::float8 AS xgot
  FROM core.shots s
  JOIN core.matches m ON m.season_id = s.season_id AND m.id = s.match_id AND m.status = 'finished'
  WHERE s.keeper_id IS NOT NULL AND s.is_own_goal IS NOT TRUE AND s.is_on_target
    AND s.is_blocked IS NOT TRUE AND s.xgot IS NOT NULL AND s.period IS DISTINCT FROM 'penalties'
  GROUP BY s.season_id, s.keeper_id
),
from_opta AS (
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
      SELECT 1 FROM from_shots fs WHERE fs.season_id = x.season_id AND fs.keeper_key = x.player_id
    )
  GROUP BY x.season_id, x.player_id
  HAVING sum(pms.saves + pms.goals_conceded) > 0
     AND sum(coalesce(x.xgot_faced, pms.goals_conceded + coalesce(x.gsaa, 0))) > 0
)
SELECT season_id, keeper_key, shots, goals, xgot FROM from_shots
UNION ALL
SELECT season_id, keeper_key, shots, goals, xgot FROM from_opta;
GRANT SELECT ON api.keeper_shot_totals TO vega_read;

-- 2. Shot-by-shot Poisson-Binomial xPts with same-minute rebound collapse (fallback to agg.xpts_v3 when shot xG is absent).
CREATE OR REPLACE FUNCTION agg.match_xpts_v3(
  season_key smallint,
  match_key integer,
  team_key integer,
  opp_key integer,
  xg_for double precision,
  xg_against double precision
) RETURNS agg.xpts_result
LANGUAGE plpgsql STABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
DECLARE
  p_for double precision[];
  p_against double precision[];
  n_for integer := 0;
  n_against integer := 0;
BEGIN
  IF xg_for IS NULL OR xg_against IS NULL THEN
    RETURN NULL;
  END IF;
  -- Collapse consecutive same-team same-minute rebound shots via 1 - prod(1 - p_i).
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
GRANT EXECUTE ON FUNCTION agg.match_xpts_v3(smallint, integer, integer, integer, double precision, double precision) TO vega_calc, vega_read;

-- 3. Align api.match_xpts with calculator.py's shot-by-shot / v3 law.
CREATE OR REPLACE VIEW api.match_xpts AS
SELECT o.season_id, o.match_id, o.team_id, p.team_id AS opponent_id, o.xg, p.xg AS xg_against,
  x.p_win, x.p_draw, x.p_loss, x.xpts
FROM core.team_match_stats o
JOIN core.team_match_stats p ON p.season_id = o.season_id AND p.match_id = o.match_id
  AND p.period = o.period AND p.team_id <> o.team_id
CROSS JOIN LATERAL agg.match_xpts_v3(o.season_id, o.match_id, o.team_id, p.team_id, o.xg, p.xg) x
WHERE o.period = 'all';
GRANT SELECT ON api.match_xpts TO vega_read;

-- 4. LATERAL pushdown-safe zonal PPDA and enriched team stats views so edition rebuilds stay O(edition matches).
CREATE OR REPLACE VIEW agg.match_zonal_ppda AS
SELECT s.season_id, s.match_id, s.team_id,
  z.opp_passes_def60,
  z.def_actions_att60,
  z.opp_passes_def60 / nullif(z.def_actions_att60, 0) AS zonal_ppda
FROM (
  SELECT season_id, id AS match_id, home_team_id AS team_id, away_team_id AS opp_id
  FROM core.matches WHERE status = 'finished' AND home_team_id IS NOT NULL AND away_team_id IS NOT NULL
  UNION ALL
  SELECT season_id, id AS match_id, away_team_id AS team_id, home_team_id AS opp_id
  FROM core.matches WHERE status = 'finished' AND home_team_id IS NOT NULL AND away_team_id IS NOT NULL
) s
JOIN LATERAL (
  SELECT
    count(*) FILTER (WHERE a.team_id = s.opp_id AND a.type_code = 1 AND a.outcome_code = 1 AND a.x <= 60)::double precision AS opp_passes_def60,
    count(*) FILTER (WHERE a.team_id = s.team_id AND a.type_code IN (4, 7, 8, 45) AND a.x >= 40)::double precision AS def_actions_att60,
    count(*) AS total_actions
  FROM core.match_actions a
  WHERE a.season_id = s.season_id AND a.match_id = s.match_id AND a.team_id IN (s.team_id, s.opp_id)
) z ON z.total_actions > 0;

CREATE OR REPLACE VIEW agg.team_match_stats_enriched AS
SELECT s.season_id, s.match_id, s.team_id, s.period,
  coalesce(s.possession_pct, CASE WHEN pa.total_passes > 0 THEN 100.0 * pa.team_passes / pa.total_passes END)::real AS possession_pct,
  coalesce(s.big_chances, ss.shot_big_chances) AS big_chances,
  coalesce(s.xg_open_play, ss.shot_xg_open)::real AS xg_open_play,
  coalesce(s.xg_set_play, ss.shot_xg_set)::real AS xg_set_play
FROM core.team_match_stats s
LEFT JOIN LATERAL (
  SELECT
    count(*) FILTER (WHERE a.team_id = s.team_id AND a.type_code = 1 AND a.outcome_code = 1)::double precision AS team_passes,
    count(*) FILTER (WHERE a.type_code = 1 AND a.outcome_code = 1)::double precision AS total_passes
  FROM core.match_actions a
  WHERE s.possession_pct IS NULL AND a.season_id = s.season_id AND a.match_id = s.match_id AND a.team_id IS NOT NULL
) pa ON true
LEFT JOIN LATERAL (
  SELECT
    sum(sh.xg) FILTER (WHERE coalesce(sh.situation::text, 'regular_play') IN ('regular_play', 'fast_break', 'individual_play')) AS shot_xg_open,
    sum(sh.xg) FILTER (WHERE sh.situation::text IN ('from_corner', 'set_piece', 'free_kick', 'throw_in_set_piece')) AS shot_xg_set,
    count(*) FILTER (WHERE sh.xg >= 0.30 AND sh.is_own_goal IS NOT TRUE)::smallint AS shot_big_chances
  FROM core.shots sh
  WHERE (s.big_chances IS NULL OR s.xg_open_play IS NULL OR s.xg_set_play IS NULL)
    AND sh.season_id = s.season_id AND sh.match_id = s.match_id AND sh.team_id = s.team_id
    AND sh.xg IS NOT NULL AND sh.period IS DISTINCT FROM 'penalties'
) ss ON true
WHERE s.period = 'all';

GRANT SELECT ON agg.match_zonal_ppda, agg.team_match_stats_enriched TO vega_calc, vega_read;
