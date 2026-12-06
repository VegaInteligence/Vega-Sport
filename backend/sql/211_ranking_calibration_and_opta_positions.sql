-- GH #431 / VI-222: Score Vega v10.1 / Award v2.1 ranking calibration & Opta defender position repair.
--
-- 1. core.normalize_formation(raw): accepts dashed ("4-2-3-1") and compact ("4231", "343", "41212")
--    formations whose positive digits sum to 10; returns NULL for malformed strings.
-- 2. core.opta_position_id(pos, pos_side, sub_pos, formation): preserves the exact 4-argument signature
--    (no overload ambiguity), parses compact formations via core.normalize_formation() once, and
--    normalizes compound defender sides (Centre/Left, Right/Centre) before back-three branching.
-- 3. agg.level_cells_digest(): includes c.components so shot-exposure/component corrections invalidate prev_digest.
-- 4. ops.position_repair_211 (collector writes revoked) + ops.repair_opta_defender_positions(p_season_id):
--    season-prunable, audited, idempotent repair of legacy corrupted position_id=32 centre-backs:
--    - Pass A: duplicate-32/38 defensive lines where ALL defender starters carry real distinct pitch_y
--      coordinates, matching formation's defensive line count when known, and carrying Opta provenance
--      (or zero centre-backs 34/35/36). Updates core.lineup_players FIRST and audits via RETURNING.
--    - Pass B: starts from core.opta_lineup_details for Opta starter rows with NULL/(0,0) coordinates,
--      scoped strictly to defender slots (old or new BETWEEN 30 AND 39) while protecting confirmed
--      PitchAPI slots. Updates core.lineup_players FIRST and audits via RETURNING.
SET LOCAL lock_timeout = '3s';

CREATE OR REPLACE FUNCTION core.normalize_formation(raw text)
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
  WITH cleaned AS (
    SELECT btrim(coalesce(raw, '')) AS f
  ), parts AS (
    SELECT
      f,
      CASE
        WHEN f ~ '^[1-9](-[1-9]){2,4}$' THEN string_to_array(f, '-')::integer[]
        WHEN f ~ '^[1-9]{3,5}$' THEN regexp_split_to_array(f, '')::integer[]
      END AS arr
    FROM cleaned
  )
  SELECT CASE
    WHEN arr IS NOT NULL AND (SELECT sum(v) FROM unnest(arr) v) = 10
    THEN array_to_string(arr, '-')
  END
  FROM parts
$$;

REVOKE ALL ON FUNCTION core.normalize_formation(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.normalize_formation(text) TO vega_calc, vega_read, vega_collect;

CREATE OR REPLACE FUNCTION core.opta_position_id(
  pos text,
  pos_side text DEFAULT NULL,
  sub_pos text DEFAULT NULL,
  formation text DEFAULT NULL
) RETURNS smallint
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
  WITH norm AS (
    SELECT
      lower(btrim(coalesce(pos, ''))) AS p,
      lower(btrim(coalesce(pos_side, ''))) AS s,
      lower(btrim(coalesce(sub_pos, ''))) AS sp,
      core.normalize_formation(formation) AS nf
  ), parsed AS (
    SELECT
      p, s, sp,
      CASE WHEN nf IS NOT NULL THEN string_to_array(nf, '-')::integer[] END AS lines
    FROM norm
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
        WHEN s IN ('left/centre', 'centre/left') THEN 34
        WHEN s IN ('centre/right', 'right/centre') THEN 36
        WHEN back_three THEN
          CASE s
            WHEN 'left' THEN 34
            WHEN 'right' THEN 36
            ELSE 35
          END
        WHEN s = 'left' THEN 32
        WHEN s = 'right' THEN 38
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
GRANT EXECUTE ON FUNCTION core.opta_position_id(text, text, text, text) TO vega_calc, vega_read, vega_collect;

CREATE OR REPLACE FUNCTION agg.level_cells_digest(
  p_season_id smallint,
  p_version text DEFAULT 'score-vega-v10.1'
)
RETURNS text
LANGUAGE sql
STABLE
AS $$
  SELECT COALESCE(
    md5(
      string_agg(
        concat_ws(
          '|',
          c.player_id,
          c.position,
          c.team_id,
          c.minutes,
          c.finishing_minutes,
          c.creation_minutes,
          c.progression_minutes,
          c.defence_minutes,
          c.retention_minutes,
          round(c.finishing_sum::numeric, 6),
          round(c.creation_sum::numeric, 6),
          round(c.progression_sum::numeric, 6),
          round(c.defence_sum::numeric, 6),
          round(c.retention_sum::numeric, 6),
          c.keeper_minutes,
          round(c.goals_prevented::numeric, 6),
          coalesce(c.components::text, '')
        ),
        E'\n' ORDER BY c.player_id, c.position, c.team_id
      )
    ),
    ''
  )
  FROM agg.player_level_cells c
  JOIN agg.level_runs r
    ON r.id = c.run_id AND r.status = 'published' AND r.version = p_version
  WHERE c.season_id = p_season_id;
$$;

CREATE TABLE IF NOT EXISTS ops.position_repair_211 (
  season_id smallint NOT NULL,
  match_id integer NOT NULL,
  team_id integer NOT NULL,
  player_id integer NOT NULL,
  old_position_id smallint NOT NULL,
  new_position_id smallint NOT NULL,
  method text NOT NULL,
  repaired_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (season_id, match_id, player_id),
  FOREIGN KEY (season_id, match_id) REFERENCES core.matches(season_id, id) ON DELETE CASCADE
);

-- Keep audit writes owner-controlled so collector cannot alter retry/audit state.
REVOKE INSERT, UPDATE, DELETE ON ops.position_repair_211 FROM vega_collect;

CREATE OR REPLACE FUNCTION ops.repair_opta_defender_positions(
  p_season_id smallint DEFAULT NULL
)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog AS $$
DECLARE
  repaired_a integer := 0;
  repaired_b integer := 0;
BEGIN
  -- Pass A: Repair corrupted defensive lines with duplicate position_id = 32 (or 38) among
  -- starters where ALL defender starters (30..39) carry real distinct (pitch_x, pitch_y)
  -- coordinates, matching the normalized formation's defensive line count when known, and
  -- carrying Opta provenance (or zero centre-backs 34/35/36).
  -- Clean PitchAPI back-4s and PitchAPI lines with valid CBs are never touched.
  WITH def_lines AS (
    SELECT lp.season_id, lp.match_id, lp.team_id,
      count(*)::integer AS cnt,
      split_part(core.normalize_formation(l.formation), '-', 1) AS fmt_def_txt
    FROM core.lineup_players lp
    JOIN core.matches m
      ON m.season_id = lp.season_id AND m.id = lp.match_id
    LEFT JOIN core.lineups l
      ON l.season_id = lp.season_id AND l.match_id = lp.match_id AND l.team_id = lp.team_id
    WHERE (p_season_id IS NULL OR lp.season_id = p_season_id)
      AND lp.is_starter IS TRUE
      AND lp.position_id BETWEEN 30 AND 39
    GROUP BY lp.season_id, lp.match_id, lp.team_id, m.source, l.formation
    HAVING count(*) IN (3, 4, 5)
      AND count(*) FILTER (
        WHERE lp.pitch_x IS NOT NULL AND lp.pitch_y IS NOT NULL
          AND NOT (lp.pitch_x = 0 AND lp.pitch_y = 0)
      ) = count(*)
      AND count(DISTINCT lp.pitch_y) FILTER (
        WHERE lp.pitch_x IS NOT NULL AND lp.pitch_y IS NOT NULL
          AND NOT (lp.pitch_x = 0 AND lp.pitch_y = 0)
      ) = count(*)
      AND (
        nullif(split_part(core.normalize_formation(l.formation), '-', 1), '') IS NULL
        OR split_part(core.normalize_formation(l.formation), '-', 1)::integer = count(*)
      )
      AND (
        count(*) FILTER (WHERE lp.position_id = 32) >= 2
        OR count(*) FILTER (WHERE lp.position_id = 38) >= 2
      )
      AND (
        m.source = 'opta'
        OR count(*) FILTER (WHERE lp.position_id IN (34, 35, 36)) = 0
        OR EXISTS (
          SELECT 1 FROM core.opta_lineup_details od
          WHERE od.season_id = lp.season_id AND od.match_id = lp.match_id AND od.team_id = lp.team_id
        )
      )
  ), ranked AS (
    SELECT lp.season_id, lp.match_id, lp.team_id, lp.player_id,
      lp.position_id AS old_position_id,
      dl.cnt,
      row_number() OVER (PARTITION BY lp.season_id, lp.match_id, lp.team_id ORDER BY lp.pitch_y ASC, lp.player_id ASC) AS rn
    FROM core.lineup_players lp
    JOIN def_lines dl ON dl.season_id = lp.season_id AND dl.match_id = lp.match_id AND dl.team_id = lp.team_id
    WHERE lp.is_starter IS TRUE
      AND lp.position_id BETWEEN 30 AND 39
  ), proposed_a AS (
    SELECT r.season_id, r.match_id, r.team_id, r.player_id, r.old_position_id,
      (CASE r.cnt
        WHEN 3 THEN (ARRAY[34, 35, 36])[r.rn]
        WHEN 4 THEN (ARRAY[32, 34, 36, 38])[r.rn]
        WHEN 5 THEN (ARRAY[32, 34, 35, 36, 38])[r.rn]
      END)::smallint AS new_position_id
    FROM ranked r
    WHERE NOT EXISTS (
      SELECT 1 FROM ops.position_repair_211 pr
      WHERE pr.season_id = r.season_id AND pr.match_id = r.match_id AND pr.player_id = r.player_id
    )
  ), upd_lp_a AS (
    UPDATE core.lineup_players lp
    SET position_id = pa.new_position_id
    FROM proposed_a pa
    WHERE lp.season_id = pa.season_id AND lp.match_id = pa.match_id
      AND lp.team_id = pa.team_id AND lp.player_id = pa.player_id
      AND lp.position_id = pa.old_position_id
      AND pa.new_position_id IS NOT NULL
      AND pa.new_position_id <> pa.old_position_id
    RETURNING lp.season_id, lp.match_id, lp.team_id, lp.player_id, pa.old_position_id, pa.new_position_id
  ), logged_a AS (
    INSERT INTO ops.position_repair_211(season_id, match_id, team_id, player_id, old_position_id, new_position_id, method)
    SELECT season_id, match_id, team_id, player_id, old_position_id, new_position_id, 'y_rank_line'
    FROM upd_lp_a
    ON CONFLICT (season_id, match_id, player_id) DO NOTHING
    RETURNING player_id
  ), upd_pms_a AS (
    UPDATE core.player_match_stats pms
    SET position_id = u.new_position_id
    FROM upd_lp_a u
    WHERE pms.season_id = u.season_id AND pms.match_id = u.match_id
      AND pms.team_id = u.team_id AND pms.player_id = u.player_id
      AND (pms.position_id = u.old_position_id OR pms.position_id IS NULL)
    RETURNING pms.player_id
  )
  SELECT count(*)::integer INTO repaired_a FROM upd_lp_a;

  -- Pass B: Start from core.opta_lineup_details (small Opta-only table) and repair starter
  -- defender slots with NULL or sentinel (0, 0) coordinates using core.opta_position_id().
  -- Scoped strictly to defender slots (old or new in 30..39) while protecting confirmed PitchAPI slots.
  WITH decoded_b AS (
    SELECT lp.season_id, lp.match_id, lp.team_id, lp.player_id,
      lp.position_id AS old_position_id,
      core.opta_position_id(od.position, od.position_side, od.sub_position, l.formation) AS new_position_id
    FROM core.opta_lineup_details od
    JOIN core.lineup_players lp
      ON lp.season_id = od.season_id AND lp.match_id = od.match_id
     AND lp.team_id = od.team_id AND lp.player_id = od.player_id
    JOIN core.matches m
      ON m.season_id = lp.season_id AND m.id = lp.match_id
    LEFT JOIN core.lineups l
      ON l.season_id = lp.season_id AND l.match_id = lp.match_id AND l.team_id = lp.team_id
    WHERE (p_season_id IS NULL OR od.season_id = p_season_id)
      AND lp.is_starter IS TRUE
      AND od.position IS NOT NULL
      AND (lp.pitch_x IS NULL OR lp.pitch_y IS NULL OR (lp.pitch_x = 0 AND lp.pitch_y = 0))
      AND (m.source = 'opta' OR lp.position_id IS NULL OR (lp.pitch_x = 0 AND lp.pitch_y = 0) OR lp.position_id IN (32, 38))
      AND NOT EXISTS (
        SELECT 1 FROM ops.position_repair_211 pr
        WHERE pr.season_id = lp.season_id AND pr.match_id = lp.match_id AND pr.player_id = lp.player_id
      )
  ), proposed_b AS (
    SELECT *
    FROM decoded_b
    WHERE new_position_id IS NOT NULL
      AND old_position_id IS NOT NULL
      AND new_position_id <> old_position_id
      AND (old_position_id BETWEEN 30 AND 39 OR new_position_id BETWEEN 30 AND 39)
  ), upd_lp_b AS (
    UPDATE core.lineup_players lp
    SET position_id = pb.new_position_id
    FROM proposed_b pb
    WHERE lp.season_id = pb.season_id AND lp.match_id = pb.match_id
      AND lp.team_id = pb.team_id AND lp.player_id = pb.player_id
      AND lp.position_id = pb.old_position_id
    RETURNING lp.season_id, lp.match_id, lp.team_id, lp.player_id, pb.old_position_id, pb.new_position_id
  ), logged_b AS (
    INSERT INTO ops.position_repair_211(season_id, match_id, team_id, player_id, old_position_id, new_position_id, method)
    SELECT season_id, match_id, team_id, player_id, old_position_id, new_position_id, 'opta_decode'
    FROM upd_lp_b
    ON CONFLICT (season_id, match_id, player_id) DO NOTHING
    RETURNING player_id
  ), upd_pms_b AS (
    UPDATE core.player_match_stats pms
    SET position_id = u.new_position_id
    FROM upd_lp_b u
    WHERE pms.season_id = u.season_id AND pms.match_id = u.match_id
      AND pms.team_id = u.team_id AND pms.player_id = u.player_id
      AND (pms.position_id = u.old_position_id OR pms.position_id IS NULL)
    RETURNING pms.player_id
  )
  SELECT count(*)::integer INTO repaired_b FROM upd_lp_b;

  RETURN repaired_a + repaired_b;
END;
$$;

REVOKE ALL ON FUNCTION ops.repair_opta_defender_positions(smallint) FROM PUBLIC;

-- Execute season-by-season for partition pruning during migration.
DO $$
DECLARE
  s smallint;
BEGIN
  FOR s IN SELECT DISTINCT season_id FROM core.lineup_players ORDER BY season_id LOOP
    PERFORM ops.repair_opta_defender_positions(s);
  END LOOP;
END $$;
