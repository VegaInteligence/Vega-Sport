-- Audit secondary refinements (#429 / VI-221):
-- 1. agg.player_block_cov table for correlation-aware (w^T Sigma w) match-grade parity with arrival_grades.
-- 2. api.home_importance_v2 extended competition prestige lookup for Opta/international competitions.
-- 3. api.player_zones exact 33.3/66.7 geometric pitch thirds + Opta core.match_actions fallback.
-- 4. api.player_pass_partners, api.team_pass_edges, api.player_pass_share, api.player_half_coverage
--    LATERAL Opta core.match_actions fallback (filtering finished matches only).
SET LOCAL lock_timeout = '3s';

-- 1. Per-role block covariance storage for match_contribution variance normalization parity.
CREATE TABLE IF NOT EXISTS agg.player_block_cov (
  award_season smallint NOT NULL,
  role text NOT NULL,
  block_a text NOT NULL,
  block_b text NOT NULL,
  cov real NOT NULL,
  run_id integer NOT NULL REFERENCES agg.power_runs(id) ON DELETE CASCADE,
  PRIMARY KEY (award_season, role, block_a, block_b)
);
GRANT SELECT, INSERT, DELETE ON agg.player_block_cov TO vega_calc;
GRANT SELECT ON agg.player_block_cov TO vega_read;

-- 2. api.home_importance_v2: resolve prestige from core.home_stakes first, then competition name / cup_key
--    for major Opta/international competitions (Euro, Copa America, AFCON, Libertadores, Club World Cup, etc.).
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
      WHERE ts.team_id = p.home_team_id) lh ON th.team_id IS NULL
    LEFT JOIN LATERAL (
      SELECT max(l.level)::numeric::double precision AS level FROM core.team_seasons ts
      JOIN core.competition_seasons c2 ON c2.id = ts.competition_season_id AND c2.season_id = p.season_id
      JOIN core.competitions co2 ON co2.id = c2.competition_id AND co2.kind = 'league'
      JOIN agg.league_levels l ON l.competition_id = c2.competition_id
      WHERE ts.team_id = p.away_team_id) la ON ta.team_id IS NULL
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
GRANT EXECUTE ON FUNCTION api.home_importance_v2(smallint, integer[]) TO vega_read;

-- 3. api.player_zones: exact 33.3/66.7 geometric thirds on PitchAPI 16x12 heatmaps + Opta core.match_actions fallback.
CREATE OR REPLACE FUNCTION api.player_zones(season_key smallint, player_key integer)
RETURNS TABLE(matches integer, minutes integer, actions bigint, own_third bigint, middle_third bigint, final_third bigint,
  right_side bigint, centre bigint, left_side bigint)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH maps AS MATERIALIZED (
    SELECT h.match_id, h.cells FROM core.player_heatmaps h
    JOIN core.matches m ON m.season_id = h.season_id AND m.id = h.match_id AND m.status = 'finished'
    WHERE h.season_id = season_key AND h.player_id = player_key AND h.actions > 0
      AND (SELECT sum(v) FROM unnest(h.cells) v) = h.actions
  ), pitch_agg AS (
    SELECT
      (SELECT count(*)::integer FROM maps) AS matches,
      coalesce(sum(u.v), 0)::bigint AS actions,
      round(
        coalesce(sum(u.v) FILTER (WHERE (u.i - 1) % 16 <= 4), 0)::double precision
        + coalesce(sum(u.v) FILTER (WHERE (u.i - 1) % 16 = 5), 0)::double precision / 3.0
      )::bigint AS own_third,
      round(
        coalesce(sum(u.v) FILTER (WHERE (u.i - 1) % 16 >= 11), 0)::double precision
        + coalesce(sum(u.v) FILTER (WHERE (u.i - 1) % 16 = 10), 0)::double precision / 3.0
      )::bigint AS final_third,
      coalesce(sum(u.v) FILTER (WHERE (u.i - 1) / 16 <= 3), 0)::bigint AS right_side,
      coalesce(sum(u.v) FILTER (WHERE (u.i - 1) / 16 BETWEEN 4 AND 7), 0)::bigint AS centre,
      coalesce(sum(u.v) FILTER (WHERE (u.i - 1) / 16 >= 8), 0)::bigint AS left_side
    FROM maps CROSS JOIN LATERAL unnest(maps.cells) WITH ORDINALITY u(v, i)
  ), opta_rows AS MATERIALIZED (
    SELECT a.match_id, a.x, a.y
    FROM core.match_actions a
    JOIN core.matches m ON m.season_id = a.season_id AND m.id = a.match_id AND m.status = 'finished'
    WHERE a.season_id = season_key AND a.player_id = player_key
      AND a.x IS NOT NULL AND a.y IS NOT NULL
      AND (a.type_code IS NULL OR a.type_code NOT IN (17, 43))
      AND NOT EXISTS (SELECT 1 FROM maps mp WHERE mp.match_id = a.match_id)
  ), opta_agg AS (
    SELECT
      count(DISTINCT match_id)::integer AS matches,
      count(*)::bigint AS actions,
      (count(*) FILTER (WHERE x < 100.0 / 3.0))::bigint AS own_third,
      (count(*) FILTER (WHERE x >= 100.0 / 3.0 AND x < 200.0 / 3.0))::bigint AS middle_third,
      (count(*) FILTER (WHERE x >= 200.0 / 3.0))::bigint AS final_third,
      (count(*) FILTER (WHERE y < 100.0 / 3.0))::bigint AS right_side,
      (count(*) FILTER (WHERE y >= 100.0 / 3.0 AND y < 200.0 / 3.0))::bigint AS centre,
      (count(*) FILTER (WHERE y >= 200.0 / 3.0))::bigint AS left_side
    FROM opta_rows
  ), all_matches AS (
    SELECT match_id FROM maps
    UNION
    SELECT DISTINCT match_id FROM opta_rows
  )
  SELECT
    (p.matches + o.matches)::integer,
    (SELECT coalesce(sum(s.minutes_played), 0)::integer FROM core.player_match_stats s
     WHERE s.season_id = season_key AND s.player_id = player_key AND s.match_id = ANY(ARRAY(SELECT match_id FROM all_matches))),
    (p.actions + o.actions)::bigint,
    (p.own_third + o.own_third)::bigint,
    ((p.actions - p.own_third - p.final_third) + o.middle_third)::bigint,
    (p.final_third + o.final_third)::bigint,
    (p.right_side + o.right_side)::bigint,
    (p.centre + o.centre)::bigint,
    (p.left_side + o.left_side)::bigint
  FROM pitch_agg p CROSS JOIN opta_agg o
$$;
GRANT EXECUTE ON FUNCTION api.player_zones(smallint, integer) TO vega_read;

-- 4a. api.player_pass_partners: PitchAPI pass_network_edges + LATERAL Opta core.match_actions fallback (finished only).
CREATE OR REPLACE VIEW api.player_pass_partners AS
WITH pitch_edges AS (
  SELECT s.season_id, s.player_id AS player_key, s.match_id,
    CASE WHEN e.from_player_id = s.player_id THEN e.to_player_id ELSE e.from_player_id END AS partner,
    CASE WHEN e.from_player_id = s.player_id THEN coalesce(e.passes, 0) ELSE 0 END AS given,
    CASE WHEN e.to_player_id = s.player_id THEN coalesce(e.passes, 0) ELSE 0 END AS received
  FROM core.player_match_stats s
  JOIN core.matches m ON m.season_id = s.season_id AND m.id = s.match_id AND m.status = 'finished'
  JOIN core.pass_network_edges e ON e.season_id = s.season_id AND e.match_id = s.match_id
    AND (e.from_player_id = s.player_id OR e.to_player_id = s.player_id)
  WHERE e.from_player_id <> e.to_player_id
), opta_edges AS (
  SELECT s.season_id, s.player_id AS player_key, s.match_id,
    CASE WHEN o.from_player_id = s.player_id THEN o.to_player_id ELSE o.from_player_id END AS partner,
    CASE WHEN o.from_player_id = s.player_id THEN o.passes ELSE 0 END AS given,
    CASE WHEN o.to_player_id = s.player_id THEN o.passes ELSE 0 END AS received
  FROM core.player_match_stats s
  JOIN core.matches m ON m.season_id = s.season_id AND m.id = s.match_id AND m.status = 'finished'
  CROSS JOIN LATERAL (
    SELECT seq.from_player_id, seq.to_player_id, count(*)::integer AS passes
    FROM (
      SELECT a.player_id AS from_player_id, a.team_id, a.type_code, a.outcome_code,
        lead(a.player_id) OVER (PARTITION BY a.period_code ORDER BY a.ordinal) AS to_player_id,
        lead(a.team_id) OVER (PARTITION BY a.period_code ORDER BY a.ordinal) AS next_team_id
      FROM core.match_actions a
      WHERE a.season_id = s.season_id AND a.match_id = s.match_id
        AND a.team_id IS NOT NULL AND a.player_id IS NOT NULL
        AND (a.type_code IS NULL OR a.type_code NOT IN (17, 43))
    ) seq
    WHERE seq.type_code = 1 AND seq.outcome_code = 1
      AND seq.next_team_id = seq.team_id
      AND seq.to_player_id IS NOT NULL AND seq.from_player_id <> seq.to_player_id
      AND (seq.from_player_id = s.player_id OR seq.to_player_id = s.player_id)
    GROUP BY seq.from_player_id, seq.to_player_id
  ) o
  WHERE NOT EXISTS (
    SELECT 1 FROM core.pass_network_edges e WHERE e.season_id = s.season_id AND e.match_id = s.match_id
  )
), combined AS (
  SELECT * FROM pitch_edges
  UNION ALL
  SELECT * FROM opta_edges
)
SELECT c.season_id, c.player_key, c.partner AS partner_key, api.public_id('player', c.partner) AS partner_id,
  p.name AS partner_name, ph.source_url AS partner_image_url,
  sum(c.given)::integer AS given, sum(c.received)::integer AS received, count(DISTINCT c.match_id)::integer AS matches
FROM combined c
JOIN core.players p ON p.id = c.partner
LEFT JOIN core.assets ph ON ph.id = p.photo_asset_id
GROUP BY c.season_id, c.player_key, c.partner, p.name, ph.source_url;
GRANT SELECT ON api.player_pass_partners TO vega_read;

-- 4b. api.team_pass_edges: PitchAPI pass_network_edges + pushdown-safe Opta core.match_actions fallback (finished only).
-- Four flat UNION ALL branches (no multi-referenced CTE) so WHERE season_id = $1 AND team_key = $2 pushes
-- directly into core.matches(season_id, home_team_id) / (season_id, away_team_id) index scans.
CREATE OR REPLACE VIEW api.team_pass_edges AS
SELECT m.season_id, m.home_team_id AS team_key, e.match_id, e.from_player_id, e.to_player_id, coalesce(e.passes, 0)::integer AS passes
FROM core.matches m
JOIN core.pass_network_edges e ON e.season_id = m.season_id AND e.match_id = m.id AND e.team_id = m.home_team_id
WHERE m.status = 'finished' AND e.from_player_id <> e.to_player_id
UNION ALL
SELECT m.season_id, m.away_team_id AS team_key, e.match_id, e.from_player_id, e.to_player_id, coalesce(e.passes, 0)::integer AS passes
FROM core.matches m
JOIN core.pass_network_edges e ON e.season_id = m.season_id AND e.match_id = m.id AND e.team_id = m.away_team_id
WHERE m.status = 'finished' AND e.from_player_id <> e.to_player_id
UNION ALL
SELECT m.season_id, m.home_team_id AS team_key, m.id AS match_id, o.from_player_id, o.to_player_id, o.passes
FROM core.matches m
CROSS JOIN LATERAL (
  SELECT seq.from_player_id, seq.to_player_id, count(*)::integer AS passes
  FROM (
    SELECT a.player_id AS from_player_id, a.team_id, a.type_code, a.outcome_code,
      lead(a.player_id) OVER (PARTITION BY a.period_code ORDER BY a.ordinal) AS to_player_id,
      lead(a.team_id) OVER (PARTITION BY a.period_code ORDER BY a.ordinal) AS next_team_id
    FROM core.match_actions a
    WHERE a.season_id = m.season_id AND a.match_id = m.id
      AND a.team_id IS NOT NULL AND a.player_id IS NOT NULL
      AND (a.type_code IS NULL OR a.type_code NOT IN (17, 43))
  ) seq
  WHERE seq.team_id = m.home_team_id AND seq.type_code = 1 AND seq.outcome_code = 1
    AND seq.next_team_id = seq.team_id
    AND seq.to_player_id IS NOT NULL AND seq.from_player_id <> seq.to_player_id
  GROUP BY seq.from_player_id, seq.to_player_id
) o
WHERE m.status = 'finished' AND m.home_team_id IS NOT NULL
  AND NOT EXISTS (
    SELECT 1 FROM core.pass_network_edges e WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.team_id = m.home_team_id
  )
UNION ALL
SELECT m.season_id, m.away_team_id AS team_key, m.id AS match_id, o.from_player_id, o.to_player_id, o.passes
FROM core.matches m
CROSS JOIN LATERAL (
  SELECT seq.from_player_id, seq.to_player_id, count(*)::integer AS passes
  FROM (
    SELECT a.player_id AS from_player_id, a.team_id, a.type_code, a.outcome_code,
      lead(a.player_id) OVER (PARTITION BY a.period_code ORDER BY a.ordinal) AS to_player_id,
      lead(a.team_id) OVER (PARTITION BY a.period_code ORDER BY a.ordinal) AS next_team_id
    FROM core.match_actions a
    WHERE a.season_id = m.season_id AND a.match_id = m.id
      AND a.team_id IS NOT NULL AND a.player_id IS NOT NULL
      AND (a.type_code IS NULL OR a.type_code NOT IN (17, 43))
  ) seq
  WHERE seq.team_id = m.away_team_id AND seq.type_code = 1 AND seq.outcome_code = 1
    AND seq.next_team_id = seq.team_id
    AND seq.to_player_id IS NOT NULL AND seq.from_player_id <> seq.to_player_id
  GROUP BY seq.from_player_id, seq.to_player_id
) o
WHERE m.status = 'finished' AND m.away_team_id IS NOT NULL
  AND NOT EXISTS (
    SELECT 1 FROM core.pass_network_edges e WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.team_id = m.away_team_id
  );
GRANT SELECT ON api.team_pass_edges TO vega_read;

-- 4c. api.player_pass_share: PitchAPI pass_network_edges + LATERAL Opta core.match_actions fallback (finished only).
CREATE OR REPLACE FUNCTION api.player_pass_share(season_key smallint, player_key integer)
RETURNS TABLE(competition_name text, player_id integer, role text, networks integer, received integer, total integer)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH league AS MATERIALIZED (
    SELECT cs.id, cs.competition_id
    FROM core.player_match_stats s
    JOIN core.matches m ON m.season_id = s.season_id AND m.id = s.match_id AND m.status = 'finished'
    JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
    JOIN agg.league_levels l ON l.competition_id = cs.competition_id
    WHERE s.season_id = season_key AND s.player_id = player_key AND s.minutes_played > 0
    GROUP BY 1, 2 ORDER BY sum(s.minutes_played) DESC, 1 LIMIT 1
  ), matches AS MATERIALIZED (
    SELECT m.id FROM core.matches m
    WHERE m.season_id = season_key AND m.competition_season_id = (SELECT id FROM league) AND m.status = 'finished'
  ), pitch_edges AS (
    SELECT e.match_id, e.team_id, e.from_player_id, e.to_player_id, coalesce(e.passes, 0)::integer AS passes
    FROM core.pass_network_edges e
    WHERE e.season_id = season_key AND e.match_id = ANY(ARRAY(SELECT id FROM matches))
      AND e.team_id IS NOT NULL AND e.from_player_id <> e.to_player_id
  ), opta_edges AS (
    SELECT mt.id AS match_id, o.team_id, o.from_player_id, o.to_player_id, o.passes
    FROM matches mt
    CROSS JOIN LATERAL (
      SELECT seq.team_id, seq.from_player_id, seq.to_player_id, count(*)::integer AS passes
      FROM (
        SELECT a.team_id, a.player_id AS from_player_id, a.type_code, a.outcome_code,
          lead(a.player_id) OVER (PARTITION BY a.period_code ORDER BY a.ordinal) AS to_player_id,
          lead(a.team_id) OVER (PARTITION BY a.period_code ORDER BY a.ordinal) AS next_team_id
        FROM core.match_actions a
        WHERE a.season_id = season_key AND a.match_id = mt.id
          AND a.team_id IS NOT NULL AND a.player_id IS NOT NULL
          AND (a.type_code IS NULL OR a.type_code NOT IN (17, 43))
      ) seq
      WHERE seq.type_code = 1 AND seq.outcome_code = 1
        AND seq.next_team_id = seq.team_id
        AND seq.to_player_id IS NOT NULL AND seq.from_player_id <> seq.to_player_id
      GROUP BY seq.team_id, seq.from_player_id, seq.to_player_id
    ) o
    WHERE NOT EXISTS (
      SELECT 1 FROM core.pass_network_edges e WHERE e.season_id = season_key AND e.match_id = mt.id
    )
  ), edges AS MATERIALIZED (
    SELECT * FROM pitch_edges
    UNION ALL
    SELECT * FROM opta_edges
  ), networks AS (
    SELECT e.match_id, e.team_id, sum(e.passes) AS total FROM edges e GROUP BY 1, 2
  ), members AS (
    SELECT e.match_id, e.team_id, e.from_player_id AS player_id FROM edges e
    UNION SELECT e.match_id, e.team_id, e.to_player_id FROM edges e
  ), received AS (
    SELECT e.match_id, e.team_id, e.to_player_id AS player_id, sum(e.passes) AS received FROM edges e GROUP BY 1, 2, 3
  )
  SELECT (SELECT co.name FROM league l JOIN core.competitions co ON co.id = l.competition_id), b.player_id,
    coalesce(lv.position, pp.role), count(*)::integer,
    coalesce(sum(r.received), 0)::integer, sum(n.total)::integer
  FROM members b
  JOIN networks n ON n.match_id = b.match_id AND n.team_id = b.team_id AND n.total > 0
  LEFT JOIN received r ON r.match_id = b.match_id AND r.team_id = b.team_id AND r.player_id = b.player_id
  LEFT JOIN agg.player_level lv ON lv.season_id = season_key AND lv.player_id = b.player_id
  LEFT JOIN agg.player_power pp ON pp.season_id = season_key AND pp.player_id = b.player_id
  GROUP BY b.player_id, coalesce(lv.position, pp.role)
$$;
GRANT EXECUTE ON FUNCTION api.player_pass_share(smallint, integer) TO vega_read;

-- 4d. api.player_half_coverage: PitchAPI player_match_half_stats + LATERAL Opta core.match_actions fallback (finished only).
CREATE OR REPLACE VIEW api.player_half_coverage AS
WITH pitch_h AS (
  SELECT h.season_id, h.player_id, h.period::text AS period, h.minutes_played, h.goals, h.total_shots,
    CASE WHEN h.xg IS NULL THEN CASE WHEN h.total_shots = 0 THEN 0::numeric END
         WHEN h.xg NOT IN ('NaN', 'Infinity', '-Infinity') THEN core.real_decimal(h.xg) END AS xg,
    h.accurate_passes, h.touches, h.duels_won, h.recoveries, h.touches_opp_box, h.dribbles_succeeded, h.tackles
  FROM core.player_match_half_stats h
  JOIN core.matches m ON m.id = h.match_id AND m.season_id = h.season_id AND m.status = 'finished'
  WHERE h.minutes_played > 0
), opta_h AS (
  SELECT s.season_id, s.player_id, oa.period,
    greatest(1, least(45,
      CASE
        WHEN oa.period_count = 1 THEN least(45, s.minutes_played)
        WHEN oa.period = 'first_half' THEN least(45, s.minutes_played)
        ELSE greatest(1, s.minutes_played - 45)
      END
    ))::integer AS minutes_played,
    oa.goals, oa.total_shots,
    coalesce(os.xg, CASE WHEN oa.total_shots = 0 THEN 0::numeric END) AS xg,
    oa.accurate_passes, oa.touches, oa.duels_won, oa.recoveries, oa.touches_opp_box, oa.dribbles_succeeded, oa.tackles
  FROM core.player_match_stats s
  JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id AND m.status = 'finished'
  CROSS JOIN LATERAL (
    SELECT CASE a.period_code WHEN 1 THEN 'first_half' WHEN 2 THEN 'second_half' END AS period,
      (count(*) OVER ())::integer AS period_count,
      (count(*) FILTER (WHERE a.type_code = 16))::integer AS goals,
      (count(*) FILTER (WHERE a.type_code IN (13, 14, 15, 16)))::integer AS total_shots,
      (count(*) FILTER (WHERE a.type_code = 1 AND a.outcome_code = 1))::integer AS accurate_passes,
      count(*)::integer AS touches,
      NULL::integer AS duels_won,
      (count(*) FILTER (WHERE a.type_code = 49))::integer AS recoveries,
      (count(*) FILTER (WHERE a.x >= 83.0 AND a.y BETWEEN 21.1 AND 78.9))::integer AS touches_opp_box,
      (count(*) FILTER (WHERE a.type_code = 3 AND a.outcome_code = 1))::integer AS dribbles_succeeded,
      (count(*) FILTER (WHERE a.type_code = 7))::integer AS tackles
    FROM core.match_actions a
    WHERE a.season_id = s.season_id AND a.match_id = s.match_id AND a.player_id = s.player_id
      AND a.period_code IN (1, 2)
      AND (a.type_code IS NULL OR a.type_code NOT IN (17, 43))
    GROUP BY a.period_code
  ) oa
  LEFT JOIN LATERAL (
    SELECT sum(core.real_decimal(sh.xg)) AS xg
    FROM core.shots sh
    WHERE sh.season_id = s.season_id AND sh.match_id = s.match_id AND sh.player_id = s.player_id
      AND sh.period::text = oa.period AND sh.xg IS NOT NULL AND sh.xg NOT IN ('NaN', 'Infinity', '-Infinity')
  ) os ON true
  WHERE s.minutes_played > 0
    AND NOT EXISTS (
      SELECT 1 FROM core.player_match_half_stats h
      WHERE h.season_id = s.season_id AND h.match_id = s.match_id AND h.player_id = s.player_id
    )
), h AS (
  SELECT * FROM pitch_h
  UNION ALL
  SELECT * FROM opta_h
), c AS (
  SELECT h.*,
    (h.touches IS NOT NULL AND h.goals IS NOT NULL AND h.total_shots IS NOT NULL AND h.xg IS NOT NULL
     AND h.accurate_passes IS NOT NULL AND h.duels_won IS NOT NULL AND h.recoveries IS NOT NULL
     AND h.touches_opp_box IS NOT NULL AND h.dribbles_succeeded IS NOT NULL AND h.tackles IS NOT NULL) AS complete
  FROM h
)
SELECT c.season_id, c.player_id AS player_key, c.period,
  count(*)::integer AS matches,
  sum(c.minutes_played)::integer AS minutes,
  (count(*) FILTER (WHERE NOT c.complete))::integer AS excluded_matches,
  coalesce(sum(c.minutes_played) FILTER (WHERE NOT c.complete), 0)::integer AS excluded_minutes,
  sum(c.goals)::integer AS goals_sum, count(c.goals)::integer AS goals_count,
  coalesce(sum(c.minutes_played) FILTER (WHERE c.goals IS NOT NULL), 0)::integer AS goals_minutes,
  sum(c.total_shots)::integer AS shots_sum, count(c.total_shots)::integer AS shots_count,
  coalesce(sum(c.minutes_played) FILTER (WHERE c.total_shots IS NOT NULL), 0)::integer AS shots_minutes,
  sum(c.xg) AS xg_sum, count(c.xg)::integer AS xg_count,
  coalesce(sum(c.minutes_played) FILTER (WHERE c.xg IS NOT NULL), 0)::integer AS xg_minutes,
  sum(c.touches_opp_box)::integer AS touches_box_sum, count(c.touches_opp_box)::integer AS touches_box_count,
  coalesce(sum(c.minutes_played) FILTER (WHERE c.touches_opp_box IS NOT NULL), 0)::integer AS touches_box_minutes,
  sum(c.dribbles_succeeded)::integer AS dribbles_sum, count(c.dribbles_succeeded)::integer AS dribbles_count,
  coalesce(sum(c.minutes_played) FILTER (WHERE c.dribbles_succeeded IS NOT NULL), 0)::integer AS dribbles_minutes,
  sum(c.accurate_passes)::integer AS passes_sum, count(c.accurate_passes)::integer AS passes_count,
  coalesce(sum(c.minutes_played) FILTER (WHERE c.accurate_passes IS NOT NULL), 0)::integer AS passes_minutes,
  sum(c.touches)::integer AS touches_sum, count(c.touches)::integer AS touches_count,
  coalesce(sum(c.minutes_played) FILTER (WHERE c.touches IS NOT NULL), 0)::integer AS touches_minutes,
  sum(c.duels_won)::integer AS duels_won_sum, count(c.duels_won)::integer AS duels_won_count,
  coalesce(sum(c.minutes_played) FILTER (WHERE c.duels_won IS NOT NULL), 0)::integer AS duels_won_minutes,
  sum(c.tackles)::integer AS tackles_sum, count(c.tackles)::integer AS tackles_count,
  coalesce(sum(c.minutes_played) FILTER (WHERE c.tackles IS NOT NULL), 0)::integer AS tackles_minutes,
  sum(c.recoveries)::integer AS recoveries_sum, count(c.recoveries)::integer AS recoveries_count,
  coalesce(sum(c.minutes_played) FILTER (WHERE c.recoveries IS NOT NULL), 0)::integer AS recoveries_minutes
FROM c
GROUP BY c.season_id, c.player_id, c.period;
GRANT SELECT ON api.player_half_coverage TO vega_read;

-- Refresh data-version dependency closure & triggers so core.match_actions writes invalidate style/partners/passing/halves ETags.
SELECT ops.track_data_changes();
