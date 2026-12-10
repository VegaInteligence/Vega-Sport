-- Phase 2 (GH #411 / VI-215): Unified RDS model upgrades
-- (xG v3 log_distance, xPts v3 Poisson-Binomial + xW/xD/xL, zonal PPDA & Opta club backfill,
-- native Opta xMetrics table/view, GK/outfield embedding subspace, and Opta keeper_shot_totals backfill).
SET LOCAL lock_timeout = '3s';

-- 1. xG v3 monotone convex basis column on agg.xg_models
ALTER TABLE agg.xg_models
  ADD COLUMN IF NOT EXISTS log_distance double precision NOT NULL DEFAULT 0;

-- 2. xPts v3: persist xW / xD / xL on agg.team_season_stats and provide floor-free & shot-by-shot functions
ALTER TABLE agg.team_season_stats
  ADD COLUMN IF NOT EXISTS xw_total real,
  ADD COLUMN IF NOT EXISTS xd_total real,
  ADD COLUMN IF NOT EXISTS xl_total real;

CREATE OR REPLACE FUNCTION agg.xpts_v3(xg_for double precision, xg_against double precision)
RETURNS agg.xpts_result LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
DECLARE
  a double precision;
  b double precision;
  pa double precision[] := ARRAY[]::double precision[];
  pb double precision[] := ARRAY[]::double precision[];
  p double precision;
  n integer;
  k integer;
  below double precision;
  win double precision := 0;
  draw double precision := 0;
  loss double precision := 0;
  total double precision;
BEGIN
  IF xg_for IS NULL OR xg_against IS NULL OR xg_for < 0 OR xg_against < 0
     OR xg_for IN ('NaN'::double precision, 'Infinity'::double precision)
     OR xg_against IN ('NaN'::double precision, 'Infinity'::double precision)
     OR xg_for > 100 OR xg_against > 100 THEN
    RETURN NULL;
  END IF;
  -- Exact 0-shot handling (no 0.01 floor!)
  IF xg_for = 0 AND xg_against = 0 THEN
    RETURN ROW(0::double precision, 1::double precision, 0::double precision, 1::double precision)::agg.xpts_result;
  END IF;
  a := xg_for;
  b := xg_against;
  IF a = 0 THEN
    pa := ARRAY[1::double precision];
  ELSE
    n := ceil(a + 12 * sqrt(a) + 12);
    p := exp(-a);
    FOR k IN 0..n LOOP
      pa := pa || p;
      p := p * a / (k + 1);
    END LOOP;
  END IF;
  IF b = 0 THEN
    pb := ARRAY[1::double precision];
  ELSE
    n := ceil(b + 12 * sqrt(b) + 12);
    p := exp(-b);
    FOR k IN 0..n LOOP
      pb := pb || p;
      p := p * b / (k + 1);
    END LOOP;
  END IF;
  below := 0;
  FOR k IN 1..array_length(pa, 1) LOOP
    win := win + pa[k] * below;
    IF k <= array_length(pb, 1) THEN below := below + pb[k]; END IF;
  END LOOP;
  below := 0;
  FOR k IN 1..array_length(pb, 1) LOOP
    loss := loss + pb[k] * below;
    IF k <= array_length(pa, 1) THEN below := below + pa[k]; END IF;
  END LOOP;
  FOR k IN 1..least(array_length(pa, 1), array_length(pb, 1)) LOOP
    draw := draw + pa[k] * pb[k];
  END LOOP;
  total := win + draw + loss;
  IF NOT (total > 0) OR total = 'Infinity'::double precision THEN
    RETURN NULL;
  END IF;
  RETURN ROW(win / total, draw / total, loss / total, (3 * win + draw) / total)::agg.xpts_result;
END
$$;

CREATE OR REPLACE FUNCTION agg.xpts_shots(p_for double precision[], p_against double precision[])
RETURNS agg.xpts_result LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
DECLARE
  pa double precision[] := ARRAY[1::double precision];
  pb double precision[] := ARRAY[1::double precision];
  nxt double precision[];
  prob double precision;
  q double precision;
  i integer;
  j integer;
  win double precision := 0;
  draw double precision := 0;
  loss double precision := 0;
  total double precision;
BEGIN
  IF p_for IS NOT NULL AND array_length(p_for, 1) IS NOT NULL THEN
    FOR i IN 1..array_length(p_for, 1) LOOP
      prob := greatest(0::double precision, least(1::double precision, coalesce(p_for[i], 0::double precision)));
      q := 1 - prob;
      nxt := array_fill(0::double precision, ARRAY[array_length(pa, 1) + 1]);
      FOR j IN 1..array_length(pa, 1) LOOP
        nxt[j] := nxt[j] + pa[j] * q;
        nxt[j + 1] := nxt[j + 1] + pa[j] * prob;
      END LOOP;
      pa := nxt;
    END LOOP;
  END IF;
  IF p_against IS NOT NULL AND array_length(p_against, 1) IS NOT NULL THEN
    FOR i IN 1..array_length(p_against, 1) LOOP
      prob := greatest(0::double precision, least(1::double precision, coalesce(p_against[i], 0::double precision)));
      q := 1 - prob;
      nxt := array_fill(0::double precision, ARRAY[array_length(pb, 1) + 1]);
      FOR j IN 1..array_length(pb, 1) LOOP
        nxt[j] := nxt[j] + pb[j] * q;
        nxt[j + 1] := nxt[j + 1] + pb[j] * prob;
      END LOOP;
      pb := nxt;
    END LOOP;
  END IF;
  FOR i IN 1..array_length(pa, 1) LOOP
    FOR j IN 1..array_length(pb, 1) LOOP
      IF i > j THEN win := win + pa[i] * pb[j];
      ELSIF i = j THEN draw := draw + pa[i] * pb[j];
      ELSE loss := loss + pa[i] * pb[j];
      END IF;
    END LOOP;
  END LOOP;
  total := win + draw + loss;
  IF NOT (total > 0) THEN RETURN NULL; END IF;
  RETURN ROW(win / total, draw / total, loss / total, (3 * win + draw) / total)::agg.xpts_result;
END
$$;
GRANT EXECUTE ON FUNCTION agg.xpts_v3(double precision, double precision) TO vega_calc, vega_read;
GRANT EXECUTE ON FUNCTION agg.xpts_shots(double precision[], double precision[]) TO vega_calc, vega_read;

-- 3. True zonal PPDA (opponent passes completed in x <= 60 / defensive actions in x >= 40) from core.match_actions
CREATE OR REPLACE VIEW agg.match_zonal_ppda AS
WITH sides AS (
  SELECT season_id, id AS match_id, home_team_id AS team_id, away_team_id AS opp_id FROM core.matches WHERE status = 'finished'
  UNION ALL
  SELECT season_id, id AS match_id, away_team_id AS team_id, home_team_id AS opp_id FROM core.matches WHERE status = 'finished'
),
counts AS (
  SELECT s.season_id, s.match_id, s.team_id,
    count(*) FILTER (WHERE a.team_id = s.opp_id AND a.type_code = 1 AND a.outcome_code = 1 AND a.x <= 60)::double precision AS opp_passes_def60,
    count(*) FILTER (WHERE a.team_id = s.team_id AND a.type_code IN (4, 7, 8, 45) AND a.x >= 40)::double precision AS def_actions_att60
  FROM sides s
  JOIN core.match_actions a ON a.season_id = s.season_id AND a.match_id = s.match_id AND a.team_id IN (s.team_id, s.opp_id)
  GROUP BY s.season_id, s.match_id, s.team_id
)
SELECT season_id, match_id, team_id, opp_passes_def60, def_actions_att60,
  opp_passes_def60 / nullif(def_actions_att60, 0) AS zonal_ppda
FROM counts;

-- 4. Opta club indicator backfill view (possession_pct, big_chances, xg_open_play, xg_set_play)
CREATE OR REPLACE VIEW agg.team_match_stats_enriched AS
WITH pass_totals AS (
  SELECT season_id, match_id, team_id,
    count(*) FILTER (WHERE type_code = 1 AND outcome_code = 1)::double precision AS comp_passes
  FROM core.match_actions
  WHERE team_id IS NOT NULL
  GROUP BY season_id, match_id, team_id
),
match_passes AS (
  SELECT season_id, match_id, sum(comp_passes) AS total_passes FROM pass_totals GROUP BY season_id, match_id
),
shot_splits AS (
  SELECT season_id, match_id, team_id,
    sum(xg) FILTER (WHERE coalesce(situation::text, 'regular_play') IN ('regular_play', 'fast_break', 'individual_play')) AS shot_xg_open,
    sum(xg) FILTER (WHERE situation::text IN ('from_corner', 'set_piece', 'free_kick', 'throw_in_set_piece')) AS shot_xg_set,
    count(*) FILTER (WHERE xg >= 0.30 AND is_own_goal IS NOT TRUE)::smallint AS shot_big_chances
  FROM core.shots
  WHERE team_id IS NOT NULL AND xg IS NOT NULL AND period IS DISTINCT FROM 'penalties'
  GROUP BY season_id, match_id, team_id
)
SELECT s.season_id, s.match_id, s.team_id, s.period,
  coalesce(s.possession_pct, CASE WHEN mp.total_passes > 0 THEN 100.0 * pt.comp_passes / mp.total_passes END)::real AS possession_pct,
  coalesce(s.big_chances, ss.shot_big_chances) AS big_chances,
  coalesce(s.xg_open_play, ss.shot_xg_open)::real AS xg_open_play,
  coalesce(s.xg_set_play, ss.shot_xg_set)::real AS xg_set_play
FROM core.team_match_stats s
LEFT JOIN pass_totals pt ON pt.season_id = s.season_id AND pt.match_id = s.match_id AND pt.team_id = s.team_id
LEFT JOIN match_passes mp ON mp.season_id = s.season_id AND mp.match_id = s.match_id
LEFT JOIN shot_splits ss ON ss.season_id = s.season_id AND ss.match_id = s.match_id AND ss.team_id = s.team_id
WHERE s.period = 'all';

GRANT SELECT ON agg.match_zonal_ppda, agg.team_match_stats_enriched TO vega_calc, vega_read;

-- 5. Native Opta xMetrics table & read view (separately labelled from PitchAPI VAEP/PV/xT)
CREATE TABLE IF NOT EXISTS agg.player_opta_xmetrics (
  season_id smallint NOT NULL REFERENCES core.seasons,
  player_id integer NOT NULL REFERENCES core.players ON DELETE CASCADE,
  competition_id integer REFERENCES core.competitions,
  role text,
  minutes integer NOT NULL CHECK (minutes >= 0),
  source text NOT NULL DEFAULT 'opta_xmetrics',
  chain_xg_p90 real,
  xpass_overperf_p90 real,
  placement_added_p90 real,
  aerial_woe_p90 real,
  takeon_woe_p90 real,
  tackle_poss_woe_p90 real,
  version text NOT NULL,
  computed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (season_id, player_id)
);
GRANT SELECT, INSERT, UPDATE, DELETE ON agg.player_opta_xmetrics TO vega_calc;

CREATE OR REPLACE VIEW api.player_opta_xmetrics AS
SELECT x.season_id, x.player_id AS player_key, api.public_id('player', x.player_id) AS player_id,
  x.competition_id AS competition_key, x.role, x.minutes, x.source,
  x.chain_xg_p90::float8 AS chain_xg_p90, x.xpass_overperf_p90::float8 AS xpass_overperf_p90,
  x.placement_added_p90::float8 AS placement_added_p90, x.aerial_woe_p90::float8 AS aerial_woe_p90,
  x.takeon_woe_p90::float8 AS takeon_woe_p90, x.tackle_poss_woe_p90::float8 AS tackle_poss_woe_p90,
  x.version, x.computed_at
FROM agg.player_opta_xmetrics x;
GRANT SELECT ON api.player_opta_xmetrics TO vega_read;

-- 6. Embedding v3: GK vs outfield subspace column
ALTER TABLE agg.player_embeddings
  ADD COLUMN IF NOT EXISTS subspace text NOT NULL DEFAULT 'outfield' CHECK (subspace IN ('outfield', 'goalkeeper'));

CREATE OR REPLACE VIEW api.player_embedding_vectors AS
SELECT e.season_id, e.player_id AS player_key, e.women,
  e.e1::float8 AS e1, e.e2::float8 AS e2, e.e3::float8 AS e3, e.e4::float8 AS e4, e.e5::float8 AS e5,
  e.e6::float8 AS e6, e.e7::float8 AS e7, e.e8::float8 AS e8, e.e9::float8 AS e9, e.e10::float8 AS e10,
  e.subspace
FROM agg.player_embeddings e;
GRANT SELECT ON api.player_embedding_vectors TO vega_read;

-- 7. /faced Opta gsaa / xgot_faced backfill when core.shots has no rows for a keeper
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
    coalesce(sum(x.shots_on_target), count(*) FILTER (WHERE x.xgot_faced IS NOT NULL))::integer AS shots,
    coalesce(sum(x.goals_conceded), 0)::integer AS goals,
    sum(coalesce(x.xgot_faced, coalesce(x.goals_conceded, 0) + coalesce(x.gsaa, 0)))::numeric::float8 AS xgot
  FROM core.opta_player_xmetrics x
  JOIN core.matches m ON m.season_id = x.season_id AND m.id = x.match_id AND m.status = 'finished'
  WHERE (x.xgot_faced IS NOT NULL OR x.gsaa IS NOT NULL)
    AND NOT EXISTS (
      SELECT 1 FROM from_shots fs WHERE fs.season_id = x.season_id AND fs.keeper_key = x.player_id
    )
  GROUP BY x.season_id, x.player_id
  HAVING sum(coalesce(x.xgot_faced, coalesce(x.goals_conceded, 0) + coalesce(x.gsaa, 0))) > 0
)
SELECT season_id, keeper_key, shots, goals, xgot FROM from_shots
UNION ALL
SELECT season_id, keeper_key, shots, goals, xgot FROM from_opta;
GRANT SELECT ON api.keeper_shot_totals TO vega_read;

-- 8. Expose red_pm at the tail of api.team_season (preserving all 783 baseline columns in order)
CREATE OR REPLACE VIEW api.team_season AS
SELECT t.team_id,
  t.competition_season_id,
  t.season_id,
  t.matches,
  t.won,
  t.drawn,
  t.lost,
  t.goals_for,
  t.goals_against,
  t.points,
  t.clean_sheets,
  t.xpts,
  t.xpts_matches,
  t.has_goals_for,
  t.has_goals_against,
  t.has_xg_for,
  t.has_xg_against,
  t.keeper_xgot_against,
  t.keeper_goals_against,
  t.keeper_matches,
  t.placement_sum,
  t.placement_matches,
  t.for_total_shots_sum,
  t.for_total_shots_n,
  t.for_shots_on_target_sum,
  t.for_shots_on_target_n,
  t.for_shots_off_target_sum,
  t.for_shots_off_target_n,
  t.for_blocked_shots_sum,
  t.for_blocked_shots_n,
  t.for_shots_woodwork_sum,
  t.for_shots_woodwork_n,
  t.for_shots_inside_box_sum,
  t.for_shots_inside_box_n,
  t.for_shots_outside_box_sum,
  t.for_shots_outside_box_n,
  t.for_big_chances_sum,
  t.for_big_chances_n,
  t.for_big_chances_missed_sum,
  t.for_big_chances_missed_n,
  t.for_passes_sum,
  t.for_passes_n,
  t.for_accurate_passes_sum,
  t.for_accurate_passes_n,
  t.for_own_half_passes_sum,
  t.for_own_half_passes_n,
  t.for_opposition_half_passes_sum,
  t.for_opposition_half_passes_n,
  t.for_long_balls_accurate_sum,
  t.for_long_balls_accurate_n,
  t.for_accurate_crosses_sum,
  t.for_accurate_crosses_n,
  t.for_touches_opp_box_sum,
  t.for_touches_opp_box_n,
  t.for_corners_sum,
  t.for_corners_n,
  t.for_offsides_sum,
  t.for_offsides_n,
  t.for_throw_ins_sum,
  t.for_throw_ins_n,
  t.for_tackles_sum,
  t.for_tackles_n,
  t.for_interceptions_sum,
  t.for_interceptions_n,
  t.for_clearances_sum,
  t.for_clearances_n,
  t.for_shot_blocks_sum,
  t.for_shot_blocks_n,
  t.for_keeper_saves_sum,
  t.for_keeper_saves_n,
  t.for_duels_won_sum,
  t.for_duels_won_n,
  t.for_ground_duels_won_sum,
  t.for_ground_duels_won_n,
  t.for_aerials_won_sum,
  t.for_aerials_won_n,
  t.for_dribbles_succeeded_sum,
  t.for_dribbles_succeeded_n,
  t.for_fouls_sum,
  t.for_fouls_n,
  t.for_yellow_cards_sum,
  t.for_yellow_cards_n,
  t.for_red_cards_sum,
  t.for_red_cards_n,
  t.for_sprints_sum,
  t.for_sprints_n,
  t.for_xg_sum,
  t.for_xg_n,
  t.for_npxg_sum,
  t.for_npxg_n,
  t.for_xgot_sum,
  t.for_xgot_n,
  t.for_xg_open_play_sum,
  t.for_xg_open_play_n,
  t.for_xg_set_play_sum,
  t.for_xg_set_play_n,
  t.for_possession_pct_sum,
  t.for_possession_pct_n,
  t.for_long_balls_pct_sum,
  t.for_long_balls_pct_n,
  t.for_crosses_pct_sum,
  t.for_crosses_pct_n,
  t.for_ground_duels_pct_sum,
  t.for_ground_duels_pct_n,
  t.for_aerials_pct_sum,
  t.for_aerials_pct_n,
  t.for_dribbles_pct_sum,
  t.for_dribbles_pct_n,
  t.for_distance_m_sum,
  t.for_distance_m_n,
  t.for_walking_m_sum,
  t.for_walking_m_n,
  t.for_running_m_sum,
  t.for_running_m_n,
  t.for_sprinting_m_sum,
  t.for_sprinting_m_n,
  t.for_accurate_passes_pct_sum,
  t.for_accurate_passes_pct_n,
  t.for_adv_actions_sum,
  t.for_adv_actions_n,
  t.for_adv_passes_sum,
  t.for_adv_passes_n,
  t.for_adv_progressive_passes_sum,
  t.for_adv_progressive_passes_n,
  t.for_adv_passes_into_box_sum,
  t.for_adv_passes_into_box_n,
  t.for_adv_key_passes_sum,
  t.for_adv_key_passes_n,
  t.for_adv_assists_sum,
  t.for_adv_assists_n,
  t.for_adv_through_balls_sum,
  t.for_adv_through_balls_n,
  t.for_adv_crosses_sum,
  t.for_adv_crosses_n,
  t.for_adv_switches_sum,
  t.for_adv_switches_n,
  t.for_adv_carries_sum,
  t.for_adv_carries_n,
  t.for_adv_progressive_carries_sum,
  t.for_adv_progressive_carries_n,
  t.for_adv_carries_into_final_third_sum,
  t.for_adv_carries_into_final_third_n,
  t.for_adv_carries_into_box_sum,
  t.for_adv_carries_into_box_n,
  t.for_adv_take_ons_sum,
  t.for_adv_take_ons_n,
  t.for_adv_take_ons_won_sum,
  t.for_adv_take_ons_won_n,
  t.for_adv_miscontrols_sum,
  t.for_adv_miscontrols_n,
  t.for_adv_dispossessed_sum,
  t.for_adv_dispossessed_n,
  t.for_adv_sca_sum,
  t.for_adv_sca_n,
  t.for_adv_gca_sum,
  t.for_adv_gca_n,
  t.for_adv_second_assists_sum,
  t.for_adv_second_assists_n,
  t.for_adv_sca_pass_live_sum,
  t.for_adv_sca_pass_live_n,
  t.for_adv_sca_pass_dead_sum,
  t.for_adv_sca_pass_dead_n,
  t.for_adv_sca_take_on_sum,
  t.for_adv_sca_take_on_n,
  t.for_adv_sca_shot_sum,
  t.for_adv_sca_shot_n,
  t.for_adv_sca_defensive_sum,
  t.for_adv_sca_defensive_n,
  t.for_adv_tackles_sum,
  t.for_adv_tackles_n,
  t.for_adv_interceptions_sum,
  t.for_adv_interceptions_n,
  t.for_adv_blocks_sum,
  t.for_adv_blocks_n,
  t.for_adv_clearances_sum,
  t.for_adv_clearances_n,
  t.for_adv_duels_won_sum,
  t.for_adv_duels_won_n,
  t.for_adv_aerials_sum,
  t.for_adv_aerials_n,
  t.for_adv_aerials_won_sum,
  t.for_adv_aerials_won_n,
  t.for_adv_sca_foul_drawn_sum,
  t.for_adv_sca_foul_drawn_n,
  t.for_adv_opponent_passes_sum,
  t.for_adv_opponent_passes_n,
  t.for_adv_defensive_actions_sum,
  t.for_adv_defensive_actions_n,
  t.for_adv_challenges_sum,
  t.for_adv_challenges_n,
  t.for_adv_high_turnovers_sum,
  t.for_adv_high_turnovers_n,
  t.for_adv_counterpress_regains_5s_sum,
  t.for_adv_counterpress_regains_5s_n,
  t.for_adv_final_third_entries_sum,
  t.for_adv_final_third_entries_n,
  t.for_adv_box_entries_sum,
  t.for_adv_box_entries_n,
  t.for_adv_buildup_attacks_sum,
  t.for_adv_buildup_attacks_n,
  t.for_adv_direct_attacks_sum,
  t.for_adv_direct_attacks_n,
  t.for_adv_xt_total_sum,
  t.for_adv_xt_total_n,
  t.for_adv_vaep_total_sum,
  t.for_adv_vaep_total_n,
  t.for_adv_vaep_offensive_sum,
  t.for_adv_vaep_offensive_n,
  t.for_adv_vaep_defensive_sum,
  t.for_adv_vaep_defensive_n,
  t.for_adv_pv_total_sum,
  t.for_adv_pv_total_n,
  t.for_adv_pv_offensive_sum,
  t.for_adv_pv_offensive_n,
  t.for_adv_pv_defensive_sum,
  t.for_adv_pv_defensive_n,
  t.for_adv_pass_accuracy_wsum,
  t.for_adv_pass_accuracy_w,
  t.for_adv_pass_accuracy_n,
  t.for_adv_progressive_pass_distance_sum,
  t.for_adv_progressive_pass_distance_n,
  t.for_adv_carry_distance_sum,
  t.for_adv_carry_distance_n,
  t.for_adv_progressive_carry_distance_sum,
  t.for_adv_progressive_carry_distance_n,
  t.for_adv_xag_sum,
  t.for_adv_xag_n,
  t.for_adv_ppda_sum,
  t.for_adv_ppda_n,
  t.for_adv_avg_defensive_action_x_wsum,
  t.for_adv_avg_defensive_action_x_w,
  t.for_adv_avg_defensive_action_x_n,
  t.for_adv_ball_recovery_time_sum,
  t.for_adv_ball_recovery_time_n,
  t.for_adv_possession_pct_sum,
  t.for_adv_possession_pct_n,
  t.for_adv_field_tilt_sum,
  t.for_adv_field_tilt_n,
  t.for_adv_avg_action_x_wsum,
  t.for_adv_avg_action_x_w,
  t.for_adv_avg_action_x_n,
  t.for_adv_passes_per_sequence_sum,
  t.for_adv_passes_per_sequence_n,
  t.for_adv_sequence_time_sum,
  t.for_adv_sequence_time_n,
  t.for_adv_direct_speed_sum,
  t.for_adv_direct_speed_n,
  t.for_pass_completion_num,
  t.for_pass_completion_den,
  t.for_pass_completion_n,
  t.for_shot_accuracy_num,
  t.for_shot_accuracy_den,
  t.for_shot_accuracy_n,
  t.for_ppda_num,
  t.for_ppda_den,
  t.for_ppda_n,
  t.for_adv_take_on_success_num,
  t.for_adv_take_on_success_den,
  t.for_adv_take_on_success_n,
  t.for_adv_aerial_success_num,
  t.for_adv_aerial_success_den,
  t.for_adv_aerial_success_n,
  t.against_total_shots_sum,
  t.against_total_shots_n,
  t.against_shots_on_target_sum,
  t.against_shots_on_target_n,
  t.against_shots_off_target_sum,
  t.against_shots_off_target_n,
  t.against_blocked_shots_sum,
  t.against_blocked_shots_n,
  t.against_shots_woodwork_sum,
  t.against_shots_woodwork_n,
  t.against_shots_inside_box_sum,
  t.against_shots_inside_box_n,
  t.against_shots_outside_box_sum,
  t.against_shots_outside_box_n,
  t.against_big_chances_sum,
  t.against_big_chances_n,
  t.against_big_chances_missed_sum,
  t.against_big_chances_missed_n,
  t.against_passes_sum,
  t.against_passes_n,
  t.against_accurate_passes_sum,
  t.against_accurate_passes_n,
  t.against_own_half_passes_sum,
  t.against_own_half_passes_n,
  t.against_opposition_half_passes_sum,
  t.against_opposition_half_passes_n,
  t.against_long_balls_accurate_sum,
  t.against_long_balls_accurate_n,
  t.against_accurate_crosses_sum,
  t.against_accurate_crosses_n,
  t.against_touches_opp_box_sum,
  t.against_touches_opp_box_n,
  t.against_corners_sum,
  t.against_corners_n,
  t.against_offsides_sum,
  t.against_offsides_n,
  t.against_throw_ins_sum,
  t.against_throw_ins_n,
  t.against_tackles_sum,
  t.against_tackles_n,
  t.against_interceptions_sum,
  t.against_interceptions_n,
  t.against_clearances_sum,
  t.against_clearances_n,
  t.against_shot_blocks_sum,
  t.against_shot_blocks_n,
  t.against_keeper_saves_sum,
  t.against_keeper_saves_n,
  t.against_duels_won_sum,
  t.against_duels_won_n,
  t.against_ground_duels_won_sum,
  t.against_ground_duels_won_n,
  t.against_aerials_won_sum,
  t.against_aerials_won_n,
  t.against_dribbles_succeeded_sum,
  t.against_dribbles_succeeded_n,
  t.against_fouls_sum,
  t.against_fouls_n,
  t.against_yellow_cards_sum,
  t.against_yellow_cards_n,
  t.against_red_cards_sum,
  t.against_red_cards_n,
  t.against_sprints_sum,
  t.against_sprints_n,
  t.against_xg_sum,
  t.against_xg_n,
  t.against_npxg_sum,
  t.against_npxg_n,
  t.against_xgot_sum,
  t.against_xgot_n,
  t.against_xg_open_play_sum,
  t.against_xg_open_play_n,
  t.against_xg_set_play_sum,
  t.against_xg_set_play_n,
  t.against_possession_pct_sum,
  t.against_possession_pct_n,
  t.against_long_balls_pct_sum,
  t.against_long_balls_pct_n,
  t.against_crosses_pct_sum,
  t.against_crosses_pct_n,
  t.against_ground_duels_pct_sum,
  t.against_ground_duels_pct_n,
  t.against_aerials_pct_sum,
  t.against_aerials_pct_n,
  t.against_dribbles_pct_sum,
  t.against_dribbles_pct_n,
  t.against_distance_m_sum,
  t.against_distance_m_n,
  t.against_walking_m_sum,
  t.against_walking_m_n,
  t.against_running_m_sum,
  t.against_running_m_n,
  t.against_sprinting_m_sum,
  t.against_sprinting_m_n,
  t.against_accurate_passes_pct_sum,
  t.against_accurate_passes_pct_n,
  t.against_adv_actions_sum,
  t.against_adv_actions_n,
  t.against_adv_passes_sum,
  t.against_adv_passes_n,
  t.against_adv_progressive_passes_sum,
  t.against_adv_progressive_passes_n,
  t.against_adv_passes_into_box_sum,
  t.against_adv_passes_into_box_n,
  t.against_adv_key_passes_sum,
  t.against_adv_key_passes_n,
  t.against_adv_assists_sum,
  t.against_adv_assists_n,
  t.against_adv_through_balls_sum,
  t.against_adv_through_balls_n,
  t.against_adv_crosses_sum,
  t.against_adv_crosses_n,
  t.against_adv_switches_sum,
  t.against_adv_switches_n,
  t.against_adv_carries_sum,
  t.against_adv_carries_n,
  t.against_adv_progressive_carries_sum,
  t.against_adv_progressive_carries_n,
  t.against_adv_carries_into_final_third_sum,
  t.against_adv_carries_into_final_third_n,
  t.against_adv_carries_into_box_sum,
  t.against_adv_carries_into_box_n,
  t.against_adv_take_ons_sum,
  t.against_adv_take_ons_n,
  t.against_adv_take_ons_won_sum,
  t.against_adv_take_ons_won_n,
  t.against_adv_miscontrols_sum,
  t.against_adv_miscontrols_n,
  t.against_adv_dispossessed_sum,
  t.against_adv_dispossessed_n,
  t.against_adv_sca_sum,
  t.against_adv_sca_n,
  t.against_adv_gca_sum,
  t.against_adv_gca_n,
  t.against_adv_second_assists_sum,
  t.against_adv_second_assists_n,
  t.against_adv_sca_pass_live_sum,
  t.against_adv_sca_pass_live_n,
  t.against_adv_sca_pass_dead_sum,
  t.against_adv_sca_pass_dead_n,
  t.against_adv_sca_take_on_sum,
  t.against_adv_sca_take_on_n,
  t.against_adv_sca_shot_sum,
  t.against_adv_sca_shot_n,
  t.against_adv_sca_defensive_sum,
  t.against_adv_sca_defensive_n,
  t.against_adv_tackles_sum,
  t.against_adv_tackles_n,
  t.against_adv_interceptions_sum,
  t.against_adv_interceptions_n,
  t.against_adv_blocks_sum,
  t.against_adv_blocks_n,
  t.against_adv_clearances_sum,
  t.against_adv_clearances_n,
  t.against_adv_duels_won_sum,
  t.against_adv_duels_won_n,
  t.against_adv_aerials_sum,
  t.against_adv_aerials_n,
  t.against_adv_aerials_won_sum,
  t.against_adv_aerials_won_n,
  t.against_adv_sca_foul_drawn_sum,
  t.against_adv_sca_foul_drawn_n,
  t.against_adv_opponent_passes_sum,
  t.against_adv_opponent_passes_n,
  t.against_adv_defensive_actions_sum,
  t.against_adv_defensive_actions_n,
  t.against_adv_challenges_sum,
  t.against_adv_challenges_n,
  t.against_adv_high_turnovers_sum,
  t.against_adv_high_turnovers_n,
  t.against_adv_counterpress_regains_5s_sum,
  t.against_adv_counterpress_regains_5s_n,
  t.against_adv_final_third_entries_sum,
  t.against_adv_final_third_entries_n,
  t.against_adv_box_entries_sum,
  t.against_adv_box_entries_n,
  t.against_adv_buildup_attacks_sum,
  t.against_adv_buildup_attacks_n,
  t.against_adv_direct_attacks_sum,
  t.against_adv_direct_attacks_n,
  t.against_adv_xt_total_sum,
  t.against_adv_xt_total_n,
  t.against_adv_vaep_total_sum,
  t.against_adv_vaep_total_n,
  t.against_adv_vaep_offensive_sum,
  t.against_adv_vaep_offensive_n,
  t.against_adv_vaep_defensive_sum,
  t.against_adv_vaep_defensive_n,
  t.against_adv_pv_total_sum,
  t.against_adv_pv_total_n,
  t.against_adv_pv_offensive_sum,
  t.against_adv_pv_offensive_n,
  t.against_adv_pv_defensive_sum,
  t.against_adv_pv_defensive_n,
  t.against_adv_pass_accuracy_wsum,
  t.against_adv_pass_accuracy_w,
  t.against_adv_pass_accuracy_n,
  t.against_adv_progressive_pass_distance_sum,
  t.against_adv_progressive_pass_distance_n,
  t.against_adv_carry_distance_sum,
  t.against_adv_carry_distance_n,
  t.against_adv_progressive_carry_distance_sum,
  t.against_adv_progressive_carry_distance_n,
  t.against_adv_xag_sum,
  t.against_adv_xag_n,
  t.against_adv_ppda_sum,
  t.against_adv_ppda_n,
  t.against_adv_avg_defensive_action_x_wsum,
  t.against_adv_avg_defensive_action_x_w,
  t.against_adv_avg_defensive_action_x_n,
  t.against_adv_ball_recovery_time_sum,
  t.against_adv_ball_recovery_time_n,
  t.against_adv_possession_pct_sum,
  t.against_adv_possession_pct_n,
  t.against_adv_field_tilt_sum,
  t.against_adv_field_tilt_n,
  t.against_adv_avg_action_x_wsum,
  t.against_adv_avg_action_x_w,
  t.against_adv_avg_action_x_n,
  t.against_adv_passes_per_sequence_sum,
  t.against_adv_passes_per_sequence_n,
  t.against_adv_sequence_time_sum,
  t.against_adv_sequence_time_n,
  t.against_adv_direct_speed_sum,
  t.against_adv_direct_speed_n,
  t.against_pass_completion_num,
  t.against_pass_completion_den,
  t.against_pass_completion_n,
  t.against_shot_accuracy_num,
  t.against_shot_accuracy_den,
  t.against_shot_accuracy_n,
  t.against_ppda_num,
  t.against_ppda_den,
  t.against_ppda_n,
  t.against_adv_take_on_success_num,
  t.against_adv_take_on_success_den,
  t.against_adv_take_on_success_n,
  t.against_adv_aerial_success_num,
  t.against_adv_aerial_success_den,
  t.against_adv_aerial_success_n,
  t.updated_at,
  api.public_id('team', t.team_id) AS team_public_id,
  tm.name AS team_name,
  t.points::double precision / nullif(t.matches, 0) AS ppm,
  t.xpts / nullif(t.xpts_matches, 0) AS xpts_pm,
  t.goals_for::double precision / nullif(t.matches, 0) AS goals_for_pm,
  t.goals_against::double precision / nullif(t.matches, 0) AS goals_against_pm,
  t.for_xg_sum / nullif(t.for_xg_n, 0) AS xg_pm,
  t.for_npxg_sum / nullif(t.for_npxg_n, 0) AS npxg_pm,
  t.for_xg_open_play_sum / nullif(t.for_xg_open_play_n, 0) AS xg_open_pm,
  t.for_big_chances_sum::double precision / nullif(t.for_big_chances_n, 0) AS big_chances_pm,
  t.for_total_shots_sum::double precision / nullif(t.for_total_shots_n, 0) AS shots_pm,
  t.for_shots_on_target_sum::double precision / nullif(t.for_shots_on_target_n, 0) AS shots_on_target_pm,
  t.pair_xg_per_shot_num / nullif(t.pair_xg_per_shot_den, 0) AS xg_per_shot,
  core.pct(t.pair_box_shots_num, t.pair_box_shots_den) AS box_shots_pct,
  t.for_touches_opp_box_sum::double precision / nullif(t.for_touches_opp_box_n, 0) AS touches_box_pm,
  t.pair_finishing_sum / nullif(t.pair_finishing_n, 0) AS finishing_pm,
  t.pair_keeper_sum / nullif(t.pair_keeper_n, 0) AS keeper_pm,
  core.pct(t.pair_conversion_num, t.pair_conversion_den) AS conversion_pct,
  t.against_xg_sum / nullif(t.against_xg_n, 0) AS xga_pm,
  t.against_npxg_sum / nullif(t.against_npxg_n, 0) AS npxga_pm,
  t.against_total_shots_sum::double precision / nullif(t.against_total_shots_n, 0) AS shots_against_pm,
  t.against_big_chances_sum::double precision / nullif(t.against_big_chances_n, 0) AS big_chances_against_pm,
  t.against_touches_opp_box_sum::double precision / nullif(t.against_touches_opp_box_n, 0) AS touches_box_against_pm,
  t.against_shots_on_target_sum::double precision / nullif(t.against_shots_on_target_n, 0) AS shots_on_target_against_pm,
  t.against_xg_open_play_sum / nullif(t.against_xg_open_play_n, 0) AS xg_open_against_pm,
  t.against_passes_sum::double precision / nullif(t.against_passes_n, 0) AS passes_against_pm,
  t.for_xgot_sum / nullif(t.for_xgot_n, 0) AS xgot_pm,
  t.placement_sum / nullif(t.placement_matches, 0) AS placement_pm,
  core.pct(t.clean_sheets, t.matches) AS clean_sheets_pct,
  t.for_possession_pct_sum / nullif(t.for_possession_pct_n, 0) AS possession_pct,
  t.for_passes_sum::double precision / nullif(t.for_passes_n, 0) AS passes_pm,
  core.pct(t.for_pass_completion_num, t.for_pass_completion_den) AS pass_accuracy_pct,
  core.pct(t.pair_field_tilt_num, t.pair_field_tilt_den) AS field_tilt_pct,
  core.pct(t.pair_box_share_num, t.pair_box_share_den) AS box_share_pct,
  core.pct(t.pair_directness_num, t.pair_directness_den) AS directness_pct,
  t.for_accurate_crosses_sum::double precision / nullif(t.for_accurate_crosses_n, 0) AS crosses_pm,
  t.pair_ppda_num / nullif(t.pair_ppda_den, 0) AS ppda_approx,
  t.pair_def_actions_sum / nullif(t.pair_def_actions_n, 0) * 50 / nullif(100 - t.pair_def_actions_possession / nullif(t.pair_def_actions_n, 0), 0) AS def_actions_adj,
  core.pct(t.pair_duels_num, t.pair_duels_den) AS duels_pct,
  core.pct(t.pair_aerials_num, t.pair_aerials_den) AS aerials_pct,
  t.for_fouls_sum::double precision / nullif(t.for_fouls_n, 0) AS fouls_pm,
  t.for_xg_set_play_sum / nullif(t.for_xg_set_play_n, 0) AS xg_set_pm,
  t.against_xg_set_play_sum / nullif(t.against_xg_set_play_n, 0) AS xg_set_against_pm,
  core.pct(t.pair_set_share_num, t.pair_set_share_den) AS set_share_pct,
  t.for_corners_sum::double precision / nullif(t.for_corners_n, 0) AS corners_pm,
  t.against_corners_sum::double precision / nullif(t.against_corners_n, 0) AS corners_against_pm,
  t.for_yellow_cards_sum::double precision / nullif(t.for_yellow_cards_n, 0) AS yellow_pm,
  t.for_red_cards_sum AS red_total,
  t.for_total_shots_sum / nullif(t.for_total_shots_n, 0)::double precision AS for_total_shots_pm,
  t.for_shots_on_target_sum / nullif(t.for_shots_on_target_n, 0)::double precision AS for_shots_on_target_pm,
  t.for_shots_off_target_sum / nullif(t.for_shots_off_target_n, 0)::double precision AS for_shots_off_target_pm,
  t.for_blocked_shots_sum / nullif(t.for_blocked_shots_n, 0)::double precision AS for_blocked_shots_pm,
  t.for_shots_woodwork_sum / nullif(t.for_shots_woodwork_n, 0)::double precision AS for_shots_woodwork_pm,
  t.for_shots_inside_box_sum / nullif(t.for_shots_inside_box_n, 0)::double precision AS for_shots_inside_box_pm,
  t.for_shots_outside_box_sum / nullif(t.for_shots_outside_box_n, 0)::double precision AS for_shots_outside_box_pm,
  t.for_big_chances_sum / nullif(t.for_big_chances_n, 0)::double precision AS for_big_chances_pm,
  t.for_big_chances_missed_sum / nullif(t.for_big_chances_missed_n, 0)::double precision AS for_big_chances_missed_pm,
  t.for_passes_sum / nullif(t.for_passes_n, 0)::double precision AS for_passes_pm,
  t.for_accurate_passes_sum / nullif(t.for_accurate_passes_n, 0)::double precision AS for_accurate_passes_pm,
  t.for_own_half_passes_sum / nullif(t.for_own_half_passes_n, 0)::double precision AS for_own_half_passes_pm,
  t.for_opposition_half_passes_sum / nullif(t.for_opposition_half_passes_n, 0)::double precision AS for_opposition_half_passes_pm,
  t.for_long_balls_accurate_sum / nullif(t.for_long_balls_accurate_n, 0)::double precision AS for_long_balls_accurate_pm,
  t.for_accurate_crosses_sum / nullif(t.for_accurate_crosses_n, 0)::double precision AS for_accurate_crosses_pm,
  t.for_touches_opp_box_sum / nullif(t.for_touches_opp_box_n, 0)::double precision AS for_touches_opp_box_pm,
  t.for_corners_sum / nullif(t.for_corners_n, 0)::double precision AS for_corners_pm,
  t.for_offsides_sum / nullif(t.for_offsides_n, 0)::double precision AS for_offsides_pm,
  t.for_throw_ins_sum / nullif(t.for_throw_ins_n, 0)::double precision AS for_throw_ins_pm,
  t.for_tackles_sum / nullif(t.for_tackles_n, 0)::double precision AS for_tackles_pm,
  t.for_interceptions_sum / nullif(t.for_interceptions_n, 0)::double precision AS for_interceptions_pm,
  t.for_clearances_sum / nullif(t.for_clearances_n, 0)::double precision AS for_clearances_pm,
  t.for_shot_blocks_sum / nullif(t.for_shot_blocks_n, 0)::double precision AS for_shot_blocks_pm,
  t.for_keeper_saves_sum / nullif(t.for_keeper_saves_n, 0)::double precision AS for_keeper_saves_pm,
  t.for_duels_won_sum / nullif(t.for_duels_won_n, 0)::double precision AS for_duels_won_pm,
  t.for_ground_duels_won_sum / nullif(t.for_ground_duels_won_n, 0)::double precision AS for_ground_duels_won_pm,
  t.for_aerials_won_sum / nullif(t.for_aerials_won_n, 0)::double precision AS for_aerials_won_pm,
  t.for_dribbles_succeeded_sum / nullif(t.for_dribbles_succeeded_n, 0)::double precision AS for_dribbles_succeeded_pm,
  t.for_fouls_sum / nullif(t.for_fouls_n, 0)::double precision AS for_fouls_pm,
  t.for_yellow_cards_sum / nullif(t.for_yellow_cards_n, 0)::double precision AS for_yellow_cards_pm,
  t.for_red_cards_sum / nullif(t.for_red_cards_n, 0)::double precision AS for_red_cards_pm,
  t.for_sprints_sum / nullif(t.for_sprints_n, 0)::double precision AS for_sprints_pm,
  t.for_xg_sum / nullif(t.for_xg_n, 0)::double precision AS for_xg_pm,
  t.for_npxg_sum / nullif(t.for_npxg_n, 0)::double precision AS for_npxg_pm,
  t.for_xgot_sum / nullif(t.for_xgot_n, 0)::double precision AS for_xgot_pm,
  t.for_xg_open_play_sum / nullif(t.for_xg_open_play_n, 0)::double precision AS for_xg_open_play_pm,
  t.for_xg_set_play_sum / nullif(t.for_xg_set_play_n, 0)::double precision AS for_xg_set_play_pm,
  t.for_possession_pct_sum / nullif(t.for_possession_pct_n, 0)::double precision AS for_possession_pct_pm,
  t.for_long_balls_pct_sum / nullif(t.for_long_balls_pct_n, 0)::double precision AS for_long_balls_pct_pm,
  t.for_crosses_pct_sum / nullif(t.for_crosses_pct_n, 0)::double precision AS for_crosses_pct_pm,
  t.for_ground_duels_pct_sum / nullif(t.for_ground_duels_pct_n, 0)::double precision AS for_ground_duels_pct_pm,
  t.for_aerials_pct_sum / nullif(t.for_aerials_pct_n, 0)::double precision AS for_aerials_pct_pm,
  t.for_dribbles_pct_sum / nullif(t.for_dribbles_pct_n, 0)::double precision AS for_dribbles_pct_pm,
  t.for_distance_m_sum / nullif(t.for_distance_m_n, 0)::double precision AS for_distance_m_pm,
  t.for_walking_m_sum / nullif(t.for_walking_m_n, 0)::double precision AS for_walking_m_pm,
  t.for_running_m_sum / nullif(t.for_running_m_n, 0)::double precision AS for_running_m_pm,
  t.for_sprinting_m_sum / nullif(t.for_sprinting_m_n, 0)::double precision AS for_sprinting_m_pm,
  t.for_accurate_passes_pct_sum / nullif(t.for_accurate_passes_pct_n, 0)::double precision AS for_accurate_passes_pct_pm,
  t.for_adv_actions_sum / nullif(t.for_adv_actions_n, 0)::double precision AS for_adv_actions_pm,
  t.for_adv_passes_sum / nullif(t.for_adv_passes_n, 0)::double precision AS for_adv_passes_pm,
  t.for_adv_progressive_passes_sum / nullif(t.for_adv_progressive_passes_n, 0)::double precision AS for_adv_progressive_passes_pm,
  t.for_adv_passes_into_box_sum / nullif(t.for_adv_passes_into_box_n, 0)::double precision AS for_adv_passes_into_box_pm,
  t.for_adv_key_passes_sum / nullif(t.for_adv_key_passes_n, 0)::double precision AS for_adv_key_passes_pm,
  t.for_adv_assists_sum / nullif(t.for_adv_assists_n, 0)::double precision AS for_adv_assists_pm,
  t.for_adv_through_balls_sum / nullif(t.for_adv_through_balls_n, 0)::double precision AS for_adv_through_balls_pm,
  t.for_adv_crosses_sum / nullif(t.for_adv_crosses_n, 0)::double precision AS for_adv_crosses_pm,
  t.for_adv_switches_sum / nullif(t.for_adv_switches_n, 0)::double precision AS for_adv_switches_pm,
  t.for_adv_carries_sum / nullif(t.for_adv_carries_n, 0)::double precision AS for_adv_carries_pm,
  t.for_adv_progressive_carries_sum / nullif(t.for_adv_progressive_carries_n, 0)::double precision AS for_adv_progressive_carries_pm,
  t.for_adv_carries_into_final_third_sum / nullif(t.for_adv_carries_into_final_third_n, 0)::double precision AS for_adv_carries_into_final_third_pm,
  t.for_adv_carries_into_box_sum / nullif(t.for_adv_carries_into_box_n, 0)::double precision AS for_adv_carries_into_box_pm,
  t.for_adv_take_ons_sum / nullif(t.for_adv_take_ons_n, 0)::double precision AS for_adv_take_ons_pm,
  t.for_adv_take_ons_won_sum / nullif(t.for_adv_take_ons_won_n, 0)::double precision AS for_adv_take_ons_won_pm,
  t.for_adv_miscontrols_sum / nullif(t.for_adv_miscontrols_n, 0)::double precision AS for_adv_miscontrols_pm,
  t.for_adv_dispossessed_sum / nullif(t.for_adv_dispossessed_n, 0)::double precision AS for_adv_dispossessed_pm,
  t.for_adv_sca_sum / nullif(t.for_adv_sca_n, 0)::double precision AS for_adv_sca_pm,
  t.for_adv_gca_sum / nullif(t.for_adv_gca_n, 0)::double precision AS for_adv_gca_pm,
  t.for_adv_second_assists_sum / nullif(t.for_adv_second_assists_n, 0)::double precision AS for_adv_second_assists_pm,
  t.for_adv_sca_pass_live_sum / nullif(t.for_adv_sca_pass_live_n, 0)::double precision AS for_adv_sca_pass_live_pm,
  t.for_adv_sca_pass_dead_sum / nullif(t.for_adv_sca_pass_dead_n, 0)::double precision AS for_adv_sca_pass_dead_pm,
  t.for_adv_sca_take_on_sum / nullif(t.for_adv_sca_take_on_n, 0)::double precision AS for_adv_sca_take_on_pm,
  t.for_adv_sca_shot_sum / nullif(t.for_adv_sca_shot_n, 0)::double precision AS for_adv_sca_shot_pm,
  t.for_adv_sca_defensive_sum / nullif(t.for_adv_sca_defensive_n, 0)::double precision AS for_adv_sca_defensive_pm,
  t.for_adv_tackles_sum / nullif(t.for_adv_tackles_n, 0)::double precision AS for_adv_tackles_pm,
  t.for_adv_interceptions_sum / nullif(t.for_adv_interceptions_n, 0)::double precision AS for_adv_interceptions_pm,
  t.for_adv_blocks_sum / nullif(t.for_adv_blocks_n, 0)::double precision AS for_adv_blocks_pm,
  t.for_adv_clearances_sum / nullif(t.for_adv_clearances_n, 0)::double precision AS for_adv_clearances_pm,
  t.for_adv_duels_won_sum / nullif(t.for_adv_duels_won_n, 0)::double precision AS for_adv_duels_won_pm,
  t.for_adv_aerials_sum / nullif(t.for_adv_aerials_n, 0)::double precision AS for_adv_aerials_pm,
  t.for_adv_aerials_won_sum / nullif(t.for_adv_aerials_won_n, 0)::double precision AS for_adv_aerials_won_pm,
  t.for_adv_sca_foul_drawn_sum / nullif(t.for_adv_sca_foul_drawn_n, 0)::double precision AS for_adv_sca_foul_drawn_pm,
  t.for_adv_opponent_passes_sum / nullif(t.for_adv_opponent_passes_n, 0)::double precision AS for_adv_opponent_passes_pm,
  t.for_adv_defensive_actions_sum / nullif(t.for_adv_defensive_actions_n, 0)::double precision AS for_adv_defensive_actions_pm,
  t.for_adv_challenges_sum / nullif(t.for_adv_challenges_n, 0)::double precision AS for_adv_challenges_pm,
  t.for_adv_high_turnovers_sum / nullif(t.for_adv_high_turnovers_n, 0)::double precision AS for_adv_high_turnovers_pm,
  t.for_adv_counterpress_regains_5s_sum / nullif(t.for_adv_counterpress_regains_5s_n, 0)::double precision AS for_adv_counterpress_regains_5s_pm,
  t.for_adv_final_third_entries_sum / nullif(t.for_adv_final_third_entries_n, 0)::double precision AS for_adv_final_third_entries_pm,
  t.for_adv_box_entries_sum / nullif(t.for_adv_box_entries_n, 0)::double precision AS for_adv_box_entries_pm,
  t.for_adv_buildup_attacks_sum / nullif(t.for_adv_buildup_attacks_n, 0)::double precision AS for_adv_buildup_attacks_pm,
  t.for_adv_direct_attacks_sum / nullif(t.for_adv_direct_attacks_n, 0)::double precision AS for_adv_direct_attacks_pm,
  t.for_adv_xt_total_sum / nullif(t.for_adv_xt_total_n, 0)::double precision AS for_adv_xt_total_pm,
  t.for_adv_vaep_total_sum / nullif(t.for_adv_vaep_total_n, 0)::double precision AS for_adv_vaep_total_pm,
  t.for_adv_vaep_offensive_sum / nullif(t.for_adv_vaep_offensive_n, 0)::double precision AS for_adv_vaep_offensive_pm,
  t.for_adv_vaep_defensive_sum / nullif(t.for_adv_vaep_defensive_n, 0)::double precision AS for_adv_vaep_defensive_pm,
  t.for_adv_pv_total_sum / nullif(t.for_adv_pv_total_n, 0)::double precision AS for_adv_pv_total_pm,
  t.for_adv_pv_offensive_sum / nullif(t.for_adv_pv_offensive_n, 0)::double precision AS for_adv_pv_offensive_pm,
  t.for_adv_pv_defensive_sum / nullif(t.for_adv_pv_defensive_n, 0)::double precision AS for_adv_pv_defensive_pm,
  t.for_adv_pass_accuracy_wsum / nullif(t.for_adv_pass_accuracy_w, 0) AS for_adv_pass_accuracy_avg,
  t.for_adv_progressive_pass_distance_sum / nullif(t.for_adv_progressive_pass_distance_n, 0)::double precision AS for_adv_progressive_pass_distance_pm,
  t.for_adv_carry_distance_sum / nullif(t.for_adv_carry_distance_n, 0)::double precision AS for_adv_carry_distance_pm,
  t.for_adv_progressive_carry_distance_sum / nullif(t.for_adv_progressive_carry_distance_n, 0)::double precision AS for_adv_progressive_carry_distance_pm,
  t.for_adv_xag_sum / nullif(t.for_adv_xag_n, 0)::double precision AS for_adv_xag_pm,
  t.for_adv_ppda_sum / nullif(t.for_adv_ppda_n, 0)::double precision AS for_adv_ppda_pm,
  t.for_adv_avg_defensive_action_x_wsum / nullif(t.for_adv_avg_defensive_action_x_w, 0) AS for_adv_avg_defensive_action_x_avg,
  t.for_adv_ball_recovery_time_sum / nullif(t.for_adv_ball_recovery_time_n, 0)::double precision AS for_adv_ball_recovery_time_pm,
  t.for_adv_possession_pct_sum / nullif(t.for_adv_possession_pct_n, 0)::double precision AS for_adv_possession_pct_pm,
  t.for_adv_field_tilt_sum / nullif(t.for_adv_field_tilt_n, 0)::double precision AS for_adv_field_tilt_pm,
  t.for_adv_avg_action_x_wsum / nullif(t.for_adv_avg_action_x_w, 0) AS for_adv_avg_action_x_avg,
  t.for_adv_passes_per_sequence_sum / nullif(t.for_adv_passes_per_sequence_n, 0)::double precision AS for_adv_passes_per_sequence_pm,
  t.for_adv_sequence_time_sum / nullif(t.for_adv_sequence_time_n, 0)::double precision AS for_adv_sequence_time_pm,
  t.for_adv_direct_speed_sum / nullif(t.for_adv_direct_speed_n, 0)::double precision AS for_adv_direct_speed_pm,
  core.pct(t.for_pass_completion_num, t.for_pass_completion_den) AS for_pass_completion_pct,
  core.pct(t.for_shot_accuracy_num, t.for_shot_accuracy_den) AS for_shot_accuracy_pct,
  t.for_ppda_num / nullif(t.for_ppda_den, 0) AS for_ppda,
  core.pct(t.for_adv_take_on_success_num, t.for_adv_take_on_success_den) AS for_adv_take_on_success_pct,
  core.pct(t.for_adv_aerial_success_num, t.for_adv_aerial_success_den) AS for_adv_aerial_success_pct,
  t.against_total_shots_sum / nullif(t.against_total_shots_n, 0)::double precision AS against_total_shots_pm,
  t.against_shots_on_target_sum / nullif(t.against_shots_on_target_n, 0)::double precision AS against_shots_on_target_pm,
  t.against_shots_off_target_sum / nullif(t.against_shots_off_target_n, 0)::double precision AS against_shots_off_target_pm,
  t.against_blocked_shots_sum / nullif(t.against_blocked_shots_n, 0)::double precision AS against_blocked_shots_pm,
  t.against_shots_woodwork_sum / nullif(t.against_shots_woodwork_n, 0)::double precision AS against_shots_woodwork_pm,
  t.against_shots_inside_box_sum / nullif(t.against_shots_inside_box_n, 0)::double precision AS against_shots_inside_box_pm,
  t.against_shots_outside_box_sum / nullif(t.against_shots_outside_box_n, 0)::double precision AS against_shots_outside_box_pm,
  t.against_big_chances_sum / nullif(t.against_big_chances_n, 0)::double precision AS against_big_chances_pm,
  t.against_big_chances_missed_sum / nullif(t.against_big_chances_missed_n, 0)::double precision AS against_big_chances_missed_pm,
  t.against_passes_sum / nullif(t.against_passes_n, 0)::double precision AS against_passes_pm,
  t.against_accurate_passes_sum / nullif(t.against_accurate_passes_n, 0)::double precision AS against_accurate_passes_pm,
  t.against_own_half_passes_sum / nullif(t.against_own_half_passes_n, 0)::double precision AS against_own_half_passes_pm,
  t.against_opposition_half_passes_sum / nullif(t.against_opposition_half_passes_n, 0)::double precision AS against_opposition_half_passes_pm,
  t.against_long_balls_accurate_sum / nullif(t.against_long_balls_accurate_n, 0)::double precision AS against_long_balls_accurate_pm,
  t.against_accurate_crosses_sum / nullif(t.against_accurate_crosses_n, 0)::double precision AS against_accurate_crosses_pm,
  t.against_touches_opp_box_sum / nullif(t.against_touches_opp_box_n, 0)::double precision AS against_touches_opp_box_pm,
  t.against_corners_sum / nullif(t.against_corners_n, 0)::double precision AS against_corners_pm,
  t.against_offsides_sum / nullif(t.against_offsides_n, 0)::double precision AS against_offsides_pm,
  t.against_throw_ins_sum / nullif(t.against_throw_ins_n, 0)::double precision AS against_throw_ins_pm,
  t.against_tackles_sum / nullif(t.against_tackles_n, 0)::double precision AS against_tackles_pm,
  t.against_interceptions_sum / nullif(t.against_interceptions_n, 0)::double precision AS against_interceptions_pm,
  t.against_clearances_sum / nullif(t.against_clearances_n, 0)::double precision AS against_clearances_pm,
  t.against_shot_blocks_sum / nullif(t.against_shot_blocks_n, 0)::double precision AS against_shot_blocks_pm,
  t.against_keeper_saves_sum / nullif(t.against_keeper_saves_n, 0)::double precision AS against_keeper_saves_pm,
  t.against_duels_won_sum / nullif(t.against_duels_won_n, 0)::double precision AS against_duels_won_pm,
  t.against_ground_duels_won_sum / nullif(t.against_ground_duels_won_n, 0)::double precision AS against_ground_duels_won_pm,
  t.against_aerials_won_sum / nullif(t.against_aerials_won_n, 0)::double precision AS against_aerials_won_pm,
  t.against_dribbles_succeeded_sum / nullif(t.against_dribbles_succeeded_n, 0)::double precision AS against_dribbles_succeeded_pm,
  t.against_fouls_sum / nullif(t.against_fouls_n, 0)::double precision AS against_fouls_pm,
  t.against_yellow_cards_sum / nullif(t.against_yellow_cards_n, 0)::double precision AS against_yellow_cards_pm,
  t.against_red_cards_sum / nullif(t.against_red_cards_n, 0)::double precision AS against_red_cards_pm,
  t.against_sprints_sum / nullif(t.against_sprints_n, 0)::double precision AS against_sprints_pm,
  t.against_xg_sum / nullif(t.against_xg_n, 0)::double precision AS against_xg_pm,
  t.against_npxg_sum / nullif(t.against_npxg_n, 0)::double precision AS against_npxg_pm,
  t.against_xgot_sum / nullif(t.against_xgot_n, 0)::double precision AS against_xgot_pm,
  t.against_xg_open_play_sum / nullif(t.against_xg_open_play_n, 0)::double precision AS against_xg_open_play_pm,
  t.against_xg_set_play_sum / nullif(t.against_xg_set_play_n, 0)::double precision AS against_xg_set_play_pm,
  t.against_possession_pct_sum / nullif(t.against_possession_pct_n, 0)::double precision AS against_possession_pct_pm,
  t.against_long_balls_pct_sum / nullif(t.against_long_balls_pct_n, 0)::double precision AS against_long_balls_pct_pm,
  t.against_crosses_pct_sum / nullif(t.against_crosses_pct_n, 0)::double precision AS against_crosses_pct_pm,
  t.against_ground_duels_pct_sum / nullif(t.against_ground_duels_pct_n, 0)::double precision AS against_ground_duels_pct_pm,
  t.against_aerials_pct_sum / nullif(t.against_aerials_pct_n, 0)::double precision AS against_aerials_pct_pm,
  t.against_dribbles_pct_sum / nullif(t.against_dribbles_pct_n, 0)::double precision AS against_dribbles_pct_pm,
  t.against_distance_m_sum / nullif(t.against_distance_m_n, 0)::double precision AS against_distance_m_pm,
  t.against_walking_m_sum / nullif(t.against_walking_m_n, 0)::double precision AS against_walking_m_pm,
  t.against_running_m_sum / nullif(t.against_running_m_n, 0)::double precision AS against_running_m_pm,
  t.against_sprinting_m_sum / nullif(t.against_sprinting_m_n, 0)::double precision AS against_sprinting_m_pm,
  t.against_accurate_passes_pct_sum / nullif(t.against_accurate_passes_pct_n, 0)::double precision AS against_accurate_passes_pct_pm,
  t.against_adv_actions_sum / nullif(t.against_adv_actions_n, 0)::double precision AS against_adv_actions_pm,
  t.against_adv_passes_sum / nullif(t.against_adv_passes_n, 0)::double precision AS against_adv_passes_pm,
  t.against_adv_progressive_passes_sum / nullif(t.against_adv_progressive_passes_n, 0)::double precision AS against_adv_progressive_passes_pm,
  t.against_adv_passes_into_box_sum / nullif(t.against_adv_passes_into_box_n, 0)::double precision AS against_adv_passes_into_box_pm,
  t.against_adv_key_passes_sum / nullif(t.against_adv_key_passes_n, 0)::double precision AS against_adv_key_passes_pm,
  t.against_adv_assists_sum / nullif(t.against_adv_assists_n, 0)::double precision AS against_adv_assists_pm,
  t.against_adv_through_balls_sum / nullif(t.against_adv_through_balls_n, 0)::double precision AS against_adv_through_balls_pm,
  t.against_adv_crosses_sum / nullif(t.against_adv_crosses_n, 0)::double precision AS against_adv_crosses_pm,
  t.against_adv_switches_sum / nullif(t.against_adv_switches_n, 0)::double precision AS against_adv_switches_pm,
  t.against_adv_carries_sum / nullif(t.against_adv_carries_n, 0)::double precision AS against_adv_carries_pm,
  t.against_adv_progressive_carries_sum / nullif(t.against_adv_progressive_carries_n, 0)::double precision AS against_adv_progressive_carries_pm,
  t.against_adv_carries_into_final_third_sum / nullif(t.against_adv_carries_into_final_third_n, 0)::double precision AS against_adv_carries_into_final_third_pm,
  t.against_adv_carries_into_box_sum / nullif(t.against_adv_carries_into_box_n, 0)::double precision AS against_adv_carries_into_box_pm,
  t.against_adv_take_ons_sum / nullif(t.against_adv_take_ons_n, 0)::double precision AS against_adv_take_ons_pm,
  t.against_adv_take_ons_won_sum / nullif(t.against_adv_take_ons_won_n, 0)::double precision AS against_adv_take_ons_won_pm,
  t.against_adv_miscontrols_sum / nullif(t.against_adv_miscontrols_n, 0)::double precision AS against_adv_miscontrols_pm,
  t.against_adv_dispossessed_sum / nullif(t.against_adv_dispossessed_n, 0)::double precision AS against_adv_dispossessed_pm,
  t.against_adv_sca_sum / nullif(t.against_adv_sca_n, 0)::double precision AS against_adv_sca_pm,
  t.against_adv_gca_sum / nullif(t.against_adv_gca_n, 0)::double precision AS against_adv_gca_pm,
  t.against_adv_second_assists_sum / nullif(t.against_adv_second_assists_n, 0)::double precision AS against_adv_second_assists_pm,
  t.against_adv_sca_pass_live_sum / nullif(t.against_adv_sca_pass_live_n, 0)::double precision AS against_adv_sca_pass_live_pm,
  t.against_adv_sca_pass_dead_sum / nullif(t.against_adv_sca_pass_dead_n, 0)::double precision AS against_adv_sca_pass_dead_pm,
  t.against_adv_sca_take_on_sum / nullif(t.against_adv_sca_take_on_n, 0)::double precision AS against_adv_sca_take_on_pm,
  t.against_adv_sca_shot_sum / nullif(t.against_adv_sca_shot_n, 0)::double precision AS against_adv_sca_shot_pm,
  t.against_adv_sca_defensive_sum / nullif(t.against_adv_sca_defensive_n, 0)::double precision AS against_adv_sca_defensive_pm,
  t.against_adv_tackles_sum / nullif(t.against_adv_tackles_n, 0)::double precision AS against_adv_tackles_pm,
  t.against_adv_interceptions_sum / nullif(t.against_adv_interceptions_n, 0)::double precision AS against_adv_interceptions_pm,
  t.against_adv_blocks_sum / nullif(t.against_adv_blocks_n, 0)::double precision AS against_adv_blocks_pm,
  t.against_adv_clearances_sum / nullif(t.against_adv_clearances_n, 0)::double precision AS against_adv_clearances_pm,
  t.against_adv_duels_won_sum / nullif(t.against_adv_duels_won_n, 0)::double precision AS against_adv_duels_won_pm,
  t.against_adv_aerials_sum / nullif(t.against_adv_aerials_n, 0)::double precision AS against_adv_aerials_pm,
  t.against_adv_aerials_won_sum / nullif(t.against_adv_aerials_won_n, 0)::double precision AS against_adv_aerials_won_pm,
  t.against_adv_sca_foul_drawn_sum / nullif(t.against_adv_sca_foul_drawn_n, 0)::double precision AS against_adv_sca_foul_drawn_pm,
  t.against_adv_opponent_passes_sum / nullif(t.against_adv_opponent_passes_n, 0)::double precision AS against_adv_opponent_passes_pm,
  t.against_adv_defensive_actions_sum / nullif(t.against_adv_defensive_actions_n, 0)::double precision AS against_adv_defensive_actions_pm,
  t.against_adv_challenges_sum / nullif(t.against_adv_challenges_n, 0)::double precision AS against_adv_challenges_pm,
  t.against_adv_high_turnovers_sum / nullif(t.against_adv_high_turnovers_n, 0)::double precision AS against_adv_high_turnovers_pm,
  t.against_adv_counterpress_regains_5s_sum / nullif(t.against_adv_counterpress_regains_5s_n, 0)::double precision AS against_adv_counterpress_regains_5s_pm,
  t.against_adv_final_third_entries_sum / nullif(t.against_adv_final_third_entries_n, 0)::double precision AS against_adv_final_third_entries_pm,
  t.against_adv_box_entries_sum / nullif(t.against_adv_box_entries_n, 0)::double precision AS against_adv_box_entries_pm,
  t.against_adv_buildup_attacks_sum / nullif(t.against_adv_buildup_attacks_n, 0)::double precision AS against_adv_buildup_attacks_pm,
  t.against_adv_direct_attacks_sum / nullif(t.against_adv_direct_attacks_n, 0)::double precision AS against_adv_direct_attacks_pm,
  t.against_adv_xt_total_sum / nullif(t.against_adv_xt_total_n, 0)::double precision AS against_adv_xt_total_pm,
  t.against_adv_vaep_total_sum / nullif(t.against_adv_vaep_total_n, 0)::double precision AS against_adv_vaep_total_pm,
  t.against_adv_vaep_offensive_sum / nullif(t.against_adv_vaep_offensive_n, 0)::double precision AS against_adv_vaep_offensive_pm,
  t.against_adv_vaep_defensive_sum / nullif(t.against_adv_vaep_defensive_n, 0)::double precision AS against_adv_vaep_defensive_pm,
  t.against_adv_pv_total_sum / nullif(t.against_adv_pv_total_n, 0)::double precision AS against_adv_pv_total_pm,
  t.against_adv_pv_offensive_sum / nullif(t.against_adv_pv_offensive_n, 0)::double precision AS against_adv_pv_offensive_pm,
  t.against_adv_pv_defensive_sum / nullif(t.against_adv_pv_defensive_n, 0)::double precision AS against_adv_pv_defensive_pm,
  t.against_adv_pass_accuracy_wsum / nullif(t.against_adv_pass_accuracy_w, 0) AS against_adv_pass_accuracy_avg,
  t.against_adv_progressive_pass_distance_sum / nullif(t.against_adv_progressive_pass_distance_n, 0)::double precision AS against_adv_progressive_pass_distance_pm,
  t.against_adv_carry_distance_sum / nullif(t.against_adv_carry_distance_n, 0)::double precision AS against_adv_carry_distance_pm,
  t.against_adv_progressive_carry_distance_sum / nullif(t.against_adv_progressive_carry_distance_n, 0)::double precision AS against_adv_progressive_carry_distance_pm,
  t.against_adv_xag_sum / nullif(t.against_adv_xag_n, 0)::double precision AS against_adv_xag_pm,
  t.against_adv_ppda_sum / nullif(t.against_adv_ppda_n, 0)::double precision AS against_adv_ppda_pm,
  t.against_adv_avg_defensive_action_x_wsum / nullif(t.against_adv_avg_defensive_action_x_w, 0) AS against_adv_avg_defensive_action_x_avg,
  t.against_adv_ball_recovery_time_sum / nullif(t.against_adv_ball_recovery_time_n, 0)::double precision AS against_adv_ball_recovery_time_pm,
  t.against_adv_possession_pct_sum / nullif(t.against_adv_possession_pct_n, 0)::double precision AS against_adv_possession_pct_pm,
  t.against_adv_field_tilt_sum / nullif(t.against_adv_field_tilt_n, 0)::double precision AS against_adv_field_tilt_pm,
  t.against_adv_avg_action_x_wsum / nullif(t.against_adv_avg_action_x_w, 0) AS against_adv_avg_action_x_avg,
  t.against_adv_passes_per_sequence_sum / nullif(t.against_adv_passes_per_sequence_n, 0)::double precision AS against_adv_passes_per_sequence_pm,
  t.against_adv_sequence_time_sum / nullif(t.against_adv_sequence_time_n, 0)::double precision AS against_adv_sequence_time_pm,
  t.against_adv_direct_speed_sum / nullif(t.against_adv_direct_speed_n, 0)::double precision AS against_adv_direct_speed_pm,
  core.pct(t.against_pass_completion_num, t.against_pass_completion_den) AS against_pass_completion_pct,
  core.pct(t.against_shot_accuracy_num, t.against_shot_accuracy_den) AS against_shot_accuracy_pct,
  t.against_ppda_num / nullif(t.against_ppda_den, 0) AS against_ppda,
  core.pct(t.against_adv_take_on_success_num, t.against_adv_take_on_success_den) AS against_adv_take_on_success_pct,
  core.pct(t.against_adv_aerial_success_num, t.against_adv_aerial_success_den) AS against_adv_aerial_success_pct,
  t.pair_field_tilt_num,
  t.pair_field_tilt_den,
  t.pair_field_tilt_n,
  t.pair_box_share_num,
  t.pair_box_share_den,
  t.pair_box_share_n,
  t.pair_duels_num,
  t.pair_duels_den,
  t.pair_duels_n,
  t.pair_aerials_num,
  t.pair_aerials_den,
  t.pair_aerials_n,
  t.pair_directness_num,
  t.pair_directness_den,
  t.pair_directness_n,
  t.pair_box_shots_num,
  t.pair_box_shots_den,
  t.pair_box_shots_n,
  t.pair_set_share_num,
  t.pair_set_share_den,
  t.pair_set_share_n,
  t.pair_ppda_num,
  t.pair_ppda_den,
  t.pair_ppda_n,
  t.pair_def_actions_sum,
  t.pair_def_actions_possession,
  t.pair_def_actions_n,
  t.pair_xg_per_shot_num,
  t.pair_xg_per_shot_den,
  t.pair_xg_per_shot_n,
  t.pair_conversion_num,
  t.pair_conversion_den,
  t.pair_conversion_n,
  t.pair_finishing_sum,
  t.pair_finishing_n,
  t.pair_keeper_sum,
  t.pair_keeper_n,
  t.for_red_cards_sum::double precision / nullif(t.for_red_cards_n, 0) AS red_pm
FROM agg.team_season_stats t
JOIN core.teams tm ON tm.id = t.team_id;
GRANT SELECT ON api.team_season TO vega_read;

-- 9. Register red_pm in agg.metric_definitions
INSERT INTO agg.metric_definitions(entity_type, key, label_fr, category, source_family, aggregation, direction, decimals, unit, formula)
VALUES ('team', 'red_pm', 'Cartons rouges / match', 'discipline', 'derived', 'recompute', -1, 2, NULL, 't.for_red_cards_sum::double precision / nullif(t.for_red_cards_n, 0)')
ON CONFLICT (entity_type, key) DO UPDATE SET
  label_fr = EXCLUDED.label_fr,
  category = EXCLUDED.category,
  direction = EXCLUDED.direction,
  decimals = EXCLUDED.decimals,
  unit = EXCLUDED.unit,
  formula = EXCLUDED.formula,
  updated_at = now();
