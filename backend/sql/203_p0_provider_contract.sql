-- GH #401 / VI-209: P0 provider contract (Opta / PitchAPI parity).
--
-- 1. core.opta_position_id(pos, pos_side, sub_pos, formation): pure immutable decoder matching
--    backend/vega/panna/catalog.py:opta_position_id(). Fixes the inverted defender=32 / wing back=35
--    mapping and decodes tactical side/formation slots so Opta-only lineups resolve to the exact
--    same Vega tactical slots (centre_back vs full_back, winger vs attacking_midfielder vs
--    centre_forward, wide_midfielder vs central_midfielder) as PitchAPI.
-- 2. agg.performance_values: joins agg.match_zeros identically to api.player_appearances (196),
--    eliminating false P0 percentiles on PitchAPI omitted zeros and PitchAPI/Opta histogram drift.
SET LOCAL lock_timeout = '3s';

CREATE OR REPLACE FUNCTION core.opta_position_id(
  pos text,
  pos_side text DEFAULT NULL,
  sub_pos text DEFAULT NULL,
  formation text DEFAULT NULL
) RETURNS smallint
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
  WITH parsed AS (
    SELECT
      lower(btrim(coalesce(pos, ''))) AS p,
      lower(btrim(coalesce(pos_side, ''))) AS s,
      lower(btrim(coalesce(sub_pos, ''))) AS sp,
      CASE
        WHEN coalesce(formation, '') ~ '^[0-9]+(-[0-9]+)+$'
        THEN string_to_array(btrim(formation), '-')::integer[]
      END AS lines
  ), ctx AS (
    SELECT p, s, sp,
      coalesce(lines[1] = 3, false) AS back_three,
      coalesce(
        lines[2] >= 4
        OR (array_length(lines, 1) >= 3 AND lines[2] = 1 AND lines[3] >= 4),
        false
      ) AS wide_mid,
      coalesce(lines[array_length(lines, 1)] = 2, false) AS two_front
    FROM parsed
  )
  SELECT (CASE
    WHEN p = 'substitute' THEN
      CASE sp
        WHEN 'goalkeeper' THEN 0
        WHEN 'defender' THEN 1
        WHEN 'wing back' THEN 1
        WHEN 'defensive midfielder' THEN 2
        WHEN 'midfielder' THEN 2
        WHEN 'attacking midfielder' THEN 3
        WHEN 'striker' THEN 3
        WHEN 'forward' THEN 3
      END
    WHEN p = 'goalkeeper' THEN 11
    WHEN p = 'defender' THEN
      CASE
        WHEN back_three THEN
          CASE s WHEN 'left' THEN 34 WHEN 'right' THEN 36 ELSE 35 END
        WHEN s = 'left' THEN 32
        WHEN s = 'right' THEN 38
        WHEN s = 'left/centre' THEN 34
        WHEN s = 'centre/right' THEN 36
        ELSE 35
      END
    WHEN p = 'wing back' THEN
      CASE s WHEN 'right' THEN 59 ELSE 51 END
    WHEN p = 'defensive midfielder' THEN
      CASE s WHEN 'left' THEN 64 WHEN 'right' THEN 66 ELSE 65 END
    WHEN p = 'midfielder' THEN
      CASE
        WHEN wide_mid AND s = 'left' THEN 72
        WHEN wide_mid AND s = 'right' THEN 78
        WHEN s = 'left' THEN 74
        WHEN s = 'right' THEN 76
        ELSE 75
      END
    WHEN p = 'attacking midfielder' THEN
      CASE s WHEN 'left' THEN 92 WHEN 'right' THEN 98 ELSE 85 END
    WHEN p IN ('striker', 'forward') THEN
      CASE
        WHEN NOT two_front AND s = 'left' THEN 102
        WHEN NOT two_front AND s = 'right' THEN 108
        ELSE 105
      END
  END)::smallint
  FROM ctx
$$;

REVOKE ALL ON FUNCTION core.opta_position_id(text, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.opta_position_id(text, text, text, text) TO vega_calc, vega_read;

-- PC-4: Restore match_zeros inside agg.performance_values identically to api.player_appearances (196).
CREATE OR REPLACE VIEW agg.performance_values AS
SELECT s.season_id, s.match_id, s.player_id, m.competition_season_id,
  coalesce(core.position_group(coalesce(s.position_id, lp.position_id)::integer),
           CASE WHEN s.saves > 0 THEN 'G' ELSE 'F' END) AS profile_group,
  s.minutes_played AS minutes, v.metric, v.value
FROM core.player_match_stats s
JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id
LEFT JOIN core.lineup_players lp ON lp.season_id = s.season_id AND lp.match_id = s.match_id AND lp.player_id = s.player_id
LEFT JOIN agg.match_zeros z ON z.season_id = s.season_id AND z.match_id = s.match_id
CROSS JOIN LATERAL (SELECT
  nullif(nullif(nullif(s.xg::numeric::float8, 'NaN'), 'Infinity'), '-Infinity') AS xg_raw,
  nullif(nullif(nullif(s.goals_prevented::numeric::float8, 'NaN'), 'Infinity'), '-Infinity') AS gp_raw,
  (s.touches IS NOT NULL) AS measured) f
CROSS JOIN LATERAL (SELECT
  coalesce(f.xg_raw, CASE WHEN s.total_shots = 0 OR (f.measured AND z.xg AND coalesce(s.total_shots, 0) = 0) THEN 0::float8 END) AS xg,
  coalesce(s.total_shots::float8, CASE WHEN f.measured AND z.total_shots THEN 0::float8 END) AS total_shots,
  coalesce(s.shots_on_target::float8, CASE WHEN s.total_shots = 0 OR (f.measured AND z.shots_on_target) THEN 0::float8 END) AS shots_on_target,
  coalesce(s.touches_opp_box::float8, CASE WHEN f.measured AND z.touches_opp_box THEN 0::float8 END) AS touches_opp_box,
  coalesce(s.chances_created::float8, CASE WHEN f.measured AND z.chances_created THEN 0::float8 END) AS chances_created,
  coalesce(s.dribbles_succeeded::float8, CASE WHEN f.measured AND z.dribbles_succeeded THEN 0::float8 END) AS dribbles_succeeded,
  coalesce(s.passes_into_final_third::float8, CASE WHEN f.measured AND z.passes_into_final_third THEN 0::float8 END) AS passes_into_final_third,
  coalesce(s.shot_blocks::float8, CASE WHEN f.measured AND z.shot_blocks THEN 0::float8 END) AS shot_blocks,
  coalesce(s.duels_won::float8, CASE WHEN f.measured AND z.duels_won THEN 0::float8 END) AS duels_won,
  coalesce(s.duels_lost::float8, CASE WHEN f.measured AND z.duels_lost THEN 0::float8 END) AS duels_lost,
  coalesce(f.gp_raw, CASE WHEN f.measured AND lp.position_id = 11 AND coalesce(s.saves, 0) = 0 AND coalesce(s.goals_conceded, 0) = 0 AND z.goals_prevented THEN 0::float8 END) AS goals_prevented) r
CROSS JOIN LATERAL (VALUES
  ('appearances', 1::float8),
  ('xg', r.xg),
  ('shots', r.total_shots),
  ('shots_on_target', r.shots_on_target),
  ('touches_box', r.touches_opp_box),
  ('chances_created', r.chances_created),
  ('dribbles', r.dribbles_succeeded),
  ('touches', s.touches::float8),
  ('passes_accurate', s.accurate_passes::float8),
  ('pass_accuracy', CASE WHEN s.accurate_passes_total >= 10 THEN s.accurate_passes::float8 / s.accurate_passes_total::float8 * 100 END),
  ('passes_final_third', r.passes_into_final_third),
  ('tackles', s.tackles::float8),
  ('interceptions', s.interceptions::float8),
  ('recoveries', s.recoveries::float8),
  ('clearances', s.clearances::float8),
  ('blocks', r.shot_blocks),
  ('duels_won', r.duels_won),
  ('duel_rate', CASE WHEN r.duels_won + r.duels_lost >= 4 THEN r.duels_won / (r.duels_won + r.duels_lost) * 100 END),
  ('saves', s.saves::float8),
  ('goals_prevented', r.goals_prevented)
) v(metric, value)
WHERE v.value IS NOT NULL;
