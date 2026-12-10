-- vega:online
-- Fix league detection in api.match_preview_bundle(integer) when core.competitions.kind IS NULL
-- (all 145 production competitions currently have kind IS NULL; league vs cup/grouped editions
-- are distinguished via competition_seasons.cup_key and ungrouped agg.standings / standings_official).
-- Unlocks xpos (Table vs xPos) and edition_matches (vs Similar Sides) on all production leagues
-- while keeping domestic knockout cups and grouped tournaments excluded.
SET LOCAL lock_timeout = '3s';

CREATE OR REPLACE FUNCTION api.match_preview_bundle(p_match_key integer)
RETURNS jsonb
LANGUAGE plpgsql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  v_match_public_id text;
  v_season_id smallint;
  v_cs_id integer;
  v_home_id integer;
  v_away_id integer;
  v_home_public_id text;
  v_away_public_id text;
  v_home_name text;
  v_away_name text;
  v_home_is_nat boolean;
  v_away_is_nat boolean;
  v_kickoff timestamptz;
  v_ref_date date;
  v_status text;
  v_revision integer;
  v_comp_kind text;
  v_comp_name text;
  v_cup_key text;
  v_is_flat_table boolean := false;
  v_is_edition_league boolean := false;
  v_vs_seasons smallint[];

  v_forecast jsonb;
  v_xpos jsonb;
  v_congestion jsonb;
  v_att_zones jsonb;
  v_def_spots jsonb;
  v_style_pct jsonb;
  v_style_adv jsonb;
  v_edition_matches jsonb;
  v_players jsonb;

  v_att_count integer := 0;
  v_def_count integer := 0;
  v_tmp jsonb;
BEGIN
  -- 1. Single PK lookup on core.matches
  SELECT
    api.public_id('match', m.id),
    m.season_id,
    m.competition_season_id,
    m.home_team_id,
    m.away_team_id,
    api.public_id('team', m.home_team_id),
    api.public_id('team', m.away_team_id),
    h.name,
    a.name,
    coalesce(h.is_national, false),
    coalesce(a.is_national, false),
    coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC'),
    coalesce(m.match_date, (m.kickoff_at AT TIME ZONE 'UTC')::date),
    m.status::text,
    m.revision,
    co.kind::text,
    co.name,
    cs.cup_key
  INTO
    v_match_public_id, v_season_id, v_cs_id, v_home_id, v_away_id,
    v_home_public_id, v_away_public_id, v_home_name, v_away_name,
    v_home_is_nat, v_away_is_nat, v_kickoff, v_ref_date,
    v_status, v_revision, v_comp_kind, v_comp_name, v_cup_key
  FROM core.matches m
  JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
  JOIN core.competitions co ON co.id = cs.competition_id
  JOIN core.teams h ON h.id = m.home_team_id
  JOIN core.teams a ON a.id = m.away_team_id
  WHERE m.id = p_match_key;

  IF NOT FOUND THEN
    RETURN NULL;
  END IF;

  -- In production core.competitions.kind is NULL on all native competitions; detect league editions
  -- via cup_key IS NULL + standings structure (preserving explicit kind='league' for test fixtures).
  v_is_edition_league := (
    v_cup_key IS NULL
    AND (
      v_comp_kind = 'league'
      OR (
        v_comp_kind IS NULL
        AND NOT (v_home_is_nat AND v_away_is_nat)
        AND EXISTS (
          SELECT 1 FROM agg.standings s
          WHERE s.competition_season_id = v_cs_id
        )
      )
    )
  );
  v_is_flat_table := (
    v_is_edition_league
    AND (
      v_comp_kind = 'league'
      OR (
        EXISTS (
          SELECT 1 FROM agg.standings s
          WHERE s.competition_season_id = v_cs_id
            AND s.group_name IS NULL
            AND (s.stage IS NULL OR s.stage = 'regular')
        )
        AND NOT EXISTS (
          SELECT 1 FROM agg.standings s
          WHERE s.competition_season_id = v_cs_id
            AND s.group_name IS NOT NULL
        )
        AND NOT EXISTS (
          SELECT 1 FROM core.standings_official o
          WHERE o.competition_season_id = v_cs_id
            AND o.source = 'sportscore'
            AND (
              ((o.stage IS NULL OR o.stage = 'regular') AND o.group_name IS NOT NULL)
              OR o.stage IN ('playoffs', 'apertura', 'clausura')
            )
        )
      )
    )
  );

  v_vs_seasons := ARRAY[
    v_season_id,
    (v_season_id - 1)::smallint,
    (v_season_id - 2)::smallint,
    (v_season_id - 3)::smallint,
    (v_season_id - 4)::smallint
  ];

  -- 2. Forecast (PK lookups on single season partition)
  SELECT jsonb_build_object(
    'home_goals', coalesce(lf.home_goals, mf.home_goals)::double precision,
    'away_goals', coalesce(lf.away_goals, mf.away_goals)::double precision,
    'home_win', coalesce(lf.home_win, mf.home_win)::double precision,
    'draw', coalesce(lf.draw, mf.draw)::double precision,
    'away_win', coalesce(lf.away_win, mf.away_win)::double precision,
    'source', CASE WHEN lf.match_id IS NOT NULL THEN 'lineup' WHEN mf.match_id IS NOT NULL THEN 'base' END
  )
  INTO v_forecast
  FROM (SELECT 1) AS _
  LEFT JOIN agg.match_lineup_forecasts lf ON lf.match_id = p_match_key AND lf.season_id = v_season_id
  LEFT JOIN agg.match_forecasts mf ON mf.match_id = p_match_key AND mf.season_id = v_season_id
  WHERE lf.match_id IS NOT NULL OR mf.match_id IS NOT NULL;

  -- 3. League table vs xPos (flat ungrouped league editions with >= 4 teams having xPts >= 3 matches)
  IF v_is_flat_table THEN
    WITH league_xpts AS (
      SELECT
        ts.team_id,
        ts.points,
        ts.goals_for,
        ts.goals_against,
        ts.xpts::double precision AS xpts,
        ts.xpts_matches,
        coalesce(ts.has_xg_for, 0)::double precision - coalesce(ts.has_xg_against, 0)::double precision AS xgd,
        st.position AS official_pos
      FROM agg.team_season_stats ts
      LEFT JOIN LATERAL (
        SELECT s.position
        FROM agg.standings s
        WHERE s.competition_season_id = v_cs_id
          AND s.team_id = ts.team_id
          AND s.group_name IS NULL
          AND (s.stage IS NULL OR s.stage = 'regular')
        ORDER BY (s.stage IS NULL) DESC, s.id ASC
        LIMIT 1
      ) st ON true
      WHERE ts.competition_season_id = v_cs_id AND ts.season_id = v_season_id
    ),
    league_ranked AS (
      SELECT
        lx.team_id,
        count(*) OVER ()::integer AS league_size,
        count(*) FILTER (WHERE lx.xpts IS NOT NULL AND lx.xpts_matches >= 3) OVER ()::integer AS xpts_teams,
        coalesce(
          lx.official_pos::integer,
          row_number() OVER (
            ORDER BY lx.points DESC, (lx.goals_for - lx.goals_against) DESC, lx.goals_for DESC, lx.team_id
          )::integer
        ) AS table_pos,
        CASE WHEN lx.xpts IS NOT NULL AND lx.xpts_matches >= 3 THEN
          row_number() OVER (
            ORDER BY (lx.xpts IS NULL OR lx.xpts_matches < 3), lx.xpts DESC NULLS LAST, lx.xgd DESC NULLS LAST, lx.team_id
          )::integer
        END AS xpos,
        lx.xpts,
        lx.xpts_matches
      FROM league_xpts lx
    ),
    xpos_rows AS (
      SELECT
        CASE WHEN lr.team_id = v_home_id THEN 'home' WHEN lr.team_id = v_away_id THEN 'away' END AS side,
        api.public_id('team', lr.team_id) AS team_id,
        lr.table_pos, lr.xpos, lr.xpts, lr.xpts_matches, lr.league_size
      FROM league_ranked lr
      WHERE lr.xpts_teams >= 4 AND lr.xpos IS NOT NULL
    )
    SELECT jsonb_build_object(
      'sides', coalesce((
        SELECT jsonb_object_agg(x.side, jsonb_build_object(
          'table_pos', x.table_pos, 'xpos', x.xpos, 'xpts', x.xpts,
          'xpts_matches', x.xpts_matches, 'league_size', x.league_size
        ))
        FROM xpos_rows x WHERE x.side IS NOT NULL
      ), '{}'::jsonb),
      'by_team', coalesce((
        SELECT jsonb_object_agg(x.team_id, x.xpos) FROM xpos_rows x
      ), '{}'::jsonb)
    )
    INTO v_xpos;
  ELSE
    v_xpos := jsonb_build_object('sides', '{}'::jsonb, 'by_team', '{}'::jsonb);
  END IF;

  -- 4. Multi-competition schedule congestion (+/- 10 days via UNION ALL on home/away season indexes)
  IF v_kickoff IS NOT NULL AND v_ref_date IS NOT NULL THEN
    WITH side_teams(side, team_id) AS (
      VALUES ('home'::text, v_home_id), ('away'::text, v_away_id)
    ),
    nearby AS MATERIALIZED (
      SELECT
        st.side, st.team_id, m2.id, m2.status, m2.competition_season_id,
        m2.home_team_id, m2.away_team_id,
        coalesce(m2.kickoff_at, (m2.match_date + time '12:00') AT TIME ZONE 'UTC') AS ko
      FROM side_teams st
      JOIN core.matches m2
        ON m2.home_team_id = st.team_id
       AND m2.season_id = ANY(ARRAY[(v_season_id - 1)::smallint, v_season_id, (v_season_id + 1)::smallint])
       AND m2.id <> p_match_key
       AND (
         m2.match_date BETWEEN (v_ref_date - 11) AND (v_ref_date + 11)
         OR (m2.match_date IS NULL AND m2.kickoff_at BETWEEN v_kickoff - interval '11 days' AND v_kickoff + interval '11 days')
       )
      UNION ALL
      SELECT
        st.side, st.team_id, m2.id, m2.status, m2.competition_season_id,
        m2.home_team_id, m2.away_team_id,
        coalesce(m2.kickoff_at, (m2.match_date + time '12:00') AT TIME ZONE 'UTC') AS ko
      FROM side_teams st
      JOIN core.matches m2
        ON m2.away_team_id = st.team_id
       AND m2.season_id = ANY(ARRAY[(v_season_id - 1)::smallint, v_season_id, (v_season_id + 1)::smallint])
       AND m2.id <> p_match_key
       AND (
         m2.match_date BETWEEN (v_ref_date - 11) AND (v_ref_date + 11)
         OR (m2.match_date IS NULL AND m2.kickoff_at BETWEEN v_kickoff - interval '11 days' AND v_kickoff + interval '11 days')
       )
    ),
    cong_before AS (
      SELECT DISTINCT ON (n.side)
        n.side, 'before'::text AS relation,
        round(extract(epoch FROM (v_kickoff - n.ko)) / 86400.0)::integer AS days_offset,
        co.name AS competition_name,
        opp.name AS opponent_name,
        CASE WHEN n.home_team_id = n.team_id THEN 'home' ELSE 'away' END AS venue,
        n.ko AS kickoff_at
      FROM nearby n
      JOIN core.competition_seasons cs ON cs.id = n.competition_season_id
      JOIN core.competitions co ON co.id = cs.competition_id
      JOIN core.teams opp ON opp.id = CASE WHEN n.home_team_id = n.team_id THEN n.away_team_id ELSE n.home_team_id END
      WHERE n.status = 'finished'
        AND n.ko < v_kickoff
        AND n.ko >= v_kickoff - interval '10 days'
      ORDER BY n.side, n.ko DESC
    ),
    cong_after AS (
      SELECT DISTINCT ON (n.side)
        n.side, 'after'::text AS relation,
        round(extract(epoch FROM (n.ko - v_kickoff)) / 86400.0)::integer AS days_offset,
        co.name AS competition_name,
        opp.name AS opponent_name,
        CASE WHEN n.home_team_id = n.team_id THEN 'home' ELSE 'away' END AS venue,
        n.ko AS kickoff_at
      FROM nearby n
      JOIN core.competition_seasons cs ON cs.id = n.competition_season_id
      JOIN core.competitions co ON co.id = cs.competition_id
      JOIN core.teams opp ON opp.id = CASE WHEN n.home_team_id = n.team_id THEN n.away_team_id ELSE n.home_team_id END
      WHERE n.status IN ('not_started', 'in_play')
        AND n.ko > v_kickoff
        AND n.ko <= v_kickoff + interval '10 days'
      ORDER BY n.side, n.ko ASC
    )
    SELECT coalesce(jsonb_agg(jsonb_build_object(
      'side', c.side,
      'relation', c.relation,
      'days_offset', c.days_offset,
      'competition_name', c.competition_name,
      'opponent_name', c.opponent_name,
      'venue', c.venue,
      'kickoff_at', c.kickoff_at
    ) ORDER BY c.side, c.relation, c.days_offset), '[]'::jsonb)
    INTO v_congestion
    FROM (SELECT * FROM cong_before UNION ALL SELECT * FROM cong_after) c;
  ELSE
    v_congestion := '[]'::jsonb;
  END IF;

  -- 5. Attacking zones: pre-aggregated agg.team_attacking_zones, with single-partition heatmap-only fallback
  SELECT
    count(*)::integer,
    coalesce(jsonb_object_agg(
      CASE WHEN z.team_id = v_home_id THEN 'home' ELSE 'away' END,
      jsonb_build_object(
        'matches', z.matches,
        'left', z.left_actions,
        'centre', z.centre_actions,
        'right', z.right_actions,
        'total', z.total_actions,
        'source', z.source
      )
    ), '{}'::jsonb)
  INTO v_att_count, v_att_zones
  FROM agg.team_attacking_zones z
  WHERE z.competition_season_id = v_cs_id
    AND z.team_id IN (v_home_id, v_away_id);

  IF v_att_count < 2 THEN
    WITH missing_sides AS (
      SELECT s.side, s.team_id
      FROM (VALUES ('home'::text, v_home_id), ('away'::text, v_away_id)) s(side, team_id)
      WHERE NOT (v_att_zones ? s.side)
    ),
    fb_matches AS MATERIALIZED (
      SELECT ms.side, ms.team_id, m.id AS match_id
      FROM missing_sides ms
      JOIN core.matches m
        ON m.home_team_id = ms.team_id AND m.season_id = v_season_id
       AND m.competition_season_id = v_cs_id AND m.status = 'finished'
      UNION ALL
      SELECT ms.side, ms.team_id, m.id AS match_id
      FROM missing_sides ms
      JOIN core.matches m
        ON m.away_team_id = ms.team_id AND m.season_id = v_season_id
       AND m.competition_season_id = v_cs_id AND m.status = 'finished'
    ),
    fb_hm AS (
      SELECT
        fm.side, fm.match_id,
        coalesce(sum(CASE WHEN (u.i - 1) / 16 >= 8 AND (u.i - 1) % 16 >= 11 THEN u.v::double precision
                          WHEN (u.i - 1) / 16 >= 8 AND (u.i - 1) % 16 = 10 THEN u.v::double precision / 3.0 ELSE 0 END), 0) AS left_a,
        coalesce(sum(CASE WHEN (u.i - 1) / 16 BETWEEN 4 AND 7 AND (u.i - 1) % 16 >= 11 THEN u.v::double precision
                          WHEN (u.i - 1) / 16 BETWEEN 4 AND 7 AND (u.i - 1) % 16 = 10 THEN u.v::double precision / 3.0 ELSE 0 END), 0) AS centre_a,
        coalesce(sum(CASE WHEN (u.i - 1) / 16 <= 3 AND (u.i - 1) % 16 >= 11 THEN u.v::double precision
                          WHEN (u.i - 1) / 16 <= 3 AND (u.i - 1) % 16 = 10 THEN u.v::double precision / 3.0 ELSE 0 END), 0) AS right_a
      FROM fb_matches fm
      JOIN core.team_heatmaps h
        ON h.season_id = v_season_id AND h.match_id = fm.match_id AND h.team_id = fm.team_id
       AND h.actions > 0 AND h.cells IS NOT NULL
      CROSS JOIN LATERAL unnest(h.cells) WITH ORDINALITY u(v, i)
      GROUP BY fm.side, fm.match_id
    ),
    fb_agg AS (
      SELECT
        side,
        count(*)::integer AS matches,
        sum(left_a) AS left_actions,
        sum(centre_a) AS centre_actions,
        sum(right_a) AS right_actions,
        sum(left_a + centre_a + right_a) AS total_actions
      FROM fb_hm
      GROUP BY side
      HAVING sum(left_a + centre_a + right_a) > 0
    )
    SELECT jsonb_object_agg(
      side,
      jsonb_build_object(
        'matches', matches,
        'left', left_actions,
        'centre', centre_actions,
        'right', right_actions,
        'total', total_actions,
        'source', 'heatmaps'
      )
    )
    INTO v_tmp
    FROM fb_agg;

    IF v_tmp IS NOT NULL THEN
      v_att_zones := v_att_zones || v_tmp;
    END IF;
  END IF;

  -- 6. Defensive concessions by opposing tactical slot (9 slots): pre-aggregated fast path + single-partition fallback
  SELECT
    count(DISTINCT d.team_id)::integer,
    coalesce(jsonb_agg(jsonb_build_object(
      'side', CASE WHEN d.team_id = v_home_id THEN 'home' ELSE 'away' END,
      'slot', d.slot,
      'matches', d.matches,
      'goals', d.goals,
      'assists', d.assists,
      'gi', d.gi,
      'xg', d.xg,
      'xa', d.xa,
      'xg_matches', d.xg_matches,
      'xt', d.xt,
      'xt_matches', d.xt_matches
    ) ORDER BY CASE WHEN d.team_id = v_home_id THEN 'home' ELSE 'away' END, d.slot), '[]'::jsonb)
  INTO v_def_count, v_def_spots
  FROM agg.team_conceded_by_position d
  WHERE d.competition_season_id = v_cs_id
    AND d.team_id IN (v_home_id, v_away_id);

  IF v_def_count < 2 THEN
    WITH pre_teams AS (
      SELECT DISTINCT d.team_id
      FROM agg.team_conceded_by_position d
      WHERE d.competition_season_id = v_cs_id AND d.team_id IN (v_home_id, v_away_id)
    ),
    missing_sides AS (
      SELECT s.side, s.team_id
      FROM (VALUES ('home'::text, v_home_id), ('away'::text, v_away_id)) s(side, team_id)
      WHERE NOT EXISTS (SELECT 1 FROM pre_teams pt WHERE pt.team_id = s.team_id)
    ),
    fb_matches AS MATERIALIZED (
      SELECT ms.side, ms.team_id, m.id AS match_id, m.source::text AS match_source, m.away_team_id AS opp_team_id
      FROM missing_sides ms
      JOIN core.matches m
        ON m.home_team_id = ms.team_id AND m.season_id = v_season_id
       AND m.competition_season_id = v_cs_id AND m.status = 'finished'
      UNION ALL
      SELECT ms.side, ms.team_id, m.id AS match_id, m.source::text AS match_source, m.home_team_id AS opp_team_id
      FROM missing_sides ms
      JOIN core.matches m
        ON m.away_team_id = ms.team_id AND m.season_id = v_season_id
       AND m.competition_season_id = v_cs_id AND m.status = 'finished'
    ),
    opp_top AS MATERIALIZED (
      SELECT fm.match_id, fm.opp_team_id, max(lp.position_id)::smallint AS top_pos
      FROM fb_matches fm
      JOIN core.lineup_players lp
        ON lp.season_id = v_season_id AND lp.match_id = fm.match_id
       AND lp.team_id = fm.opp_team_id AND lp.position_id > 11
      GROUP BY fm.match_id, fm.opp_team_id
    ),
    fb_players AS MATERIALIZED (
      SELECT
        fm.side, fm.team_id, fm.match_id,
        core.tactical_slot(
          coalesce(
            CASE WHEN fm.match_source = 'opta' THEN core.opta_position_id(od.position, od.position_side, od.sub_position, l.formation) END,
            nullif(lp.position_id, 0::smallint),
            nullif(ps.position_id, 0::smallint)
          ),
          l.formation,
          ot.top_pos
        ) AS slot,
        coalesce(ps.goals, 0)::integer AS goals,
        coalesce(ps.assists, 0)::integer AS assists,
        (ps.xg IS NOT NULL) AS has_xg,
        coalesce(ps.xg, 0)::double precision AS xg,
        coalesce(ps.xa, 0)::double precision AS xa,
        (pa.xt_total IS NOT NULL) AS has_xt,
        pa.xt_total::double precision AS xt_total
      FROM fb_matches fm
      JOIN core.player_match_stats ps
        ON ps.season_id = v_season_id AND ps.match_id = fm.match_id
       AND ps.team_id = fm.opp_team_id AND ps.minutes_played > 0
      LEFT JOIN core.lineups l
        ON l.season_id = v_season_id AND l.match_id = fm.match_id AND l.team_id = fm.opp_team_id
      LEFT JOIN core.lineup_players lp
        ON lp.season_id = v_season_id AND lp.match_id = fm.match_id AND lp.player_id = ps.player_id
      LEFT JOIN core.opta_lineup_details od
        ON od.season_id = v_season_id AND od.match_id = fm.match_id AND od.player_id = ps.player_id
      LEFT JOIN opp_top ot
        ON ot.match_id = fm.match_id AND ot.opp_team_id = fm.opp_team_id
      LEFT JOIN core.player_match_advanced pa
        ON pa.season_id = v_season_id AND pa.match_id = fm.match_id AND pa.player_id = ps.player_id
    ),
    -- Count ONLY matches where opposing players decoded to usable tactical slots (never fabricate 0.00 locks)
    fb_counts AS MATERIALIZED (
      SELECT
        p.side, p.team_id,
        count(DISTINCT p.match_id)::integer AS matches,
        count(DISTINCT p.match_id) FILTER (WHERE p.has_xg)::integer AS xg_matches,
        count(DISTINCT p.match_id) FILTER (WHERE p.has_xt)::integer AS xt_matches
      FROM fb_players p
      WHERE p.slot IS NOT NULL
      GROUP BY p.side, p.team_id
    ),
    fb_rows AS (
      SELECT
        tc.side, s.slot, tc.matches,
        coalesce(sum(p.goals), 0)::integer AS goals,
        coalesce(sum(p.assists), 0)::integer AS assists,
        coalesce(sum(p.goals + p.assists), 0)::integer AS gi,
        coalesce(sum(p.xg) FILTER (WHERE p.has_xg), 0)::double precision AS xg,
        coalesce(sum(p.xa) FILTER (WHERE p.has_xg), 0)::double precision AS xa,
        tc.xg_matches,
        CASE WHEN tc.xt_matches > 0 THEN coalesce(sum(p.xt_total) FILTER (WHERE p.has_xt), 0)::double precision END AS xt,
        tc.xt_matches
      FROM fb_counts tc
      CROSS JOIN (VALUES ('LW'), ('CF'), ('RW'), ('CAM'), ('CDM'), ('CM'), ('LB'), ('CB'), ('RB')) AS s(slot)
      LEFT JOIN fb_players p ON p.team_id = tc.team_id AND p.slot = s.slot
      WHERE tc.matches > 0
      GROUP BY tc.side, tc.team_id, s.slot, tc.matches, tc.xg_matches, tc.xt_matches
    )
    SELECT jsonb_agg(jsonb_build_object(
      'side', r.side, 'slot', r.slot, 'matches', r.matches,
      'goals', r.goals, 'assists', r.assists, 'gi', r.gi,
      'xg', r.xg, 'xa', r.xa, 'xg_matches', r.xg_matches,
      'xt', r.xt, 'xt_matches', r.xt_matches
    ) ORDER BY r.side, r.slot)
    INTO v_tmp
    FROM fb_rows r;

    IF v_tmp IS NOT NULL THEN
      v_def_spots := v_def_spots || v_tmp;
    END IF;
  END IF;

  -- 7. Style percentiles & advanced team season averages for the edition
  SELECT coalesce(jsonb_agg(jsonb_build_object(
    'team_key', tp.team_id,
    'metric_key', tp.metric_key,
    'value', tp.value::double precision,
    'percentile', tp.percentile::integer,
    'covered_matches', tp.covered_matches::integer
  ) ORDER BY tp.team_id, tp.metric_key), '[]'::jsonb)
  INTO v_style_pct
  FROM agg.cohorts c
  JOIN agg.team_percentiles tp ON tp.cohort_id = c.id
  WHERE c.key = 'team:' || v_season_id::text || ':cs:' || v_cs_id::text
    AND tp.metric_key IN (
      'ppda_approx', 'duels_pct', 'aerials_pct', 'field_tilt_pct', 'pass_accuracy_pct',
      'possession_pct', 'directness_pct', 'crosses_pm', 'def_actions_adj', 'fouls_pm',
      'yellow_pm', 'xg_per_shot', 'box_shots_pct', 'set_share_pct', 'xg_pm', 'xga_pm'
    );

  SELECT coalesce(jsonb_agg(to_jsonb(sa) ORDER BY sa.team_id), '[]'::jsonb)
  INTO v_style_adv
  FROM (
    SELECT
      ts.team_id,
      ts.matches,
      CASE WHEN ts.for_adv_counterpress_regains_5s_n > 0 THEN ts.for_adv_counterpress_regains_5s_sum::double precision / ts.for_adv_counterpress_regains_5s_n END AS counterpress_5s,
      ts.for_adv_counterpress_regains_5s_n AS counterpress_n,
      CASE WHEN ts.for_adv_avg_defensive_action_x_w > 0 THEN ts.for_adv_avg_defensive_action_x_wsum::double precision / ts.for_adv_avg_defensive_action_x_w END AS def_line_x,
      ts.for_adv_avg_defensive_action_x_n AS def_line_n,
      CASE WHEN ts.for_adv_passes_per_sequence_n > 0 THEN ts.for_adv_passes_per_sequence_sum::double precision / ts.for_adv_passes_per_sequence_n END AS passes_per_seq,
      ts.for_adv_passes_per_sequence_n AS passes_per_seq_n,
      CASE WHEN ts.for_adv_direct_speed_n > 0 THEN ts.for_adv_direct_speed_sum::double precision / ts.for_adv_direct_speed_n END AS direct_speed,
      ts.for_adv_direct_speed_n AS direct_speed_n,
      CASE WHEN ts.for_adv_ppda_n > 0 THEN ts.for_adv_ppda_sum::double precision / ts.for_adv_ppda_n END AS adv_ppda,
      ts.for_adv_ppda_n AS adv_ppda_n
    FROM agg.team_season_stats ts
    WHERE ts.competition_season_id = v_cs_id AND ts.season_id = v_season_id
  ) sa;

  -- 8. Edition finished matches (league editions only, single-partition team_match_stats PK lookups)
  IF v_is_edition_league THEN
    SELECT coalesce(jsonb_agg(to_jsonb(em)), '[]'::jsonb)
    INTO v_edition_matches
    FROM (
      SELECT
        m.home_team_id,
        m.away_team_id,
        m.home_score,
        m.away_score,
        m.home_score_ht,
        m.away_score_ht,
        sh.xg::double precision AS home_xg,
        sa.xg::double precision AS away_xg
      FROM core.matches m
      LEFT JOIN core.team_match_stats sh
        ON sh.season_id = v_season_id AND sh.match_id = m.id AND sh.team_id = m.home_team_id AND sh.period = 'all'
      LEFT JOIN core.team_match_stats sa
        ON sa.season_id = v_season_id AND sa.match_id = m.id AND sa.team_id = m.away_team_id AND sa.period = 'all'
      WHERE m.season_id = v_season_id
        AND m.competition_season_id = v_cs_id
        AND m.status = 'finished'
        AND m.home_score IS NOT NULL
        AND m.away_score IS NOT NULL
      ORDER BY m.id
    ) em;
  ELSE
    v_edition_matches := '[]'::jsonb;
  END IF;

  -- 9. Key-player insights: probable shares, recent 5-match starts, set-based club departure,
  --    and flipped-join historical performance vs opposing club (5-season partition pruning).
  WITH side_teams(side, team_id, is_nat) AS (
    VALUES ('home'::text, v_home_id, v_home_is_nat), ('away'::text, v_away_id, v_away_is_nat)
  ),
  probable_rows AS (
    SELECT
      p.team_id,
      p.player_id,
      p.role,
      p.share::double precision AS share,
      CASE WHEN p.replaces_player_id IS NOT NULL THEN api.public_id('player', p.replaces_player_id) END AS replaces_id
    FROM agg.match_probable_lineup_players p
    WHERE p.match_id = p_match_key
  ),
  team_season_finished AS (
    SELECT
      st.team_id, m.id AS match_id,
      coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') AS ko
    FROM side_teams st
    JOIN core.matches m
      ON m.home_team_id = st.team_id AND m.season_id = v_season_id AND m.status = 'finished'
    WHERE v_kickoff IS NULL OR coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') < v_kickoff
    UNION ALL
    SELECT
      st.team_id, m.id AS match_id,
      coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') AS ko
    FROM side_teams st
    JOIN core.matches m
      ON m.away_team_id = st.team_id AND m.season_id = v_season_id AND m.status = 'finished'
    WHERE v_kickoff IS NULL OR coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') < v_kickoff
  ),
  recent_team_matches AS MATERIALIZED (
    SELECT team_id, match_id
    FROM (
      SELECT
        team_id, match_id,
        row_number() OVER (PARTITION BY team_id ORDER BY ko DESC, match_id DESC) AS rn
      FROM team_season_finished
    ) ranked
    WHERE rn <= 5
  ),
  recent_counts AS (
    SELECT team_id, count(*)::integer AS recent_matches
    FROM recent_team_matches
    GROUP BY team_id
  ),
  recent_starts AS (
    SELECT
      rm.team_id,
      lp.player_id,
      count(*) FILTER (WHERE lp.is_starter IS TRUE)::integer AS recent_starts
    FROM recent_team_matches rm
    JOIN core.lineup_players lp
      ON lp.season_id = v_season_id AND lp.match_id = rm.match_id AND lp.team_id = rm.team_id
    GROUP BY rm.team_id, lp.player_id
  ),
  squad_candidates AS MATERIALIZED (
    SELECT
      pss.player_id,
      pss.team_id,
      CASE WHEN pss.team_id = v_home_id THEN 'home' ELSE 'away' END AS side,
      pss.appearances,
      pss.starts,
      pss.minutes,
      pss.goals_sum,
      pss.assists_sum,
      pss.xg_sum::double precision AS xg_sum,
      pss.xg_min,
      pss.xa_sum::double precision AS xa_sum,
      pss.xa_min
    FROM agg.player_season_stats pss
    WHERE pss.competition_season_id = v_cs_id
      AND pss.season_id = v_season_id
      AND pss.team_id IN (v_home_id, v_away_id)
      AND pss.minutes > 0
  ),
  squad_team_matches AS (
    SELECT ts.team_id, ts.matches AS team_matches
    FROM agg.team_season_stats ts
    WHERE ts.competition_season_id = v_cs_id
      AND ts.season_id = v_season_id
      AND ts.team_id IN (v_home_id, v_away_id)
  ),
  -- Non-national club candidates only (international fixtures never flag club players as departed)
  club_candidates AS MATERIALIZED (
    SELECT sc.player_id, sc.team_id
    FROM squad_candidates sc
    WHERE (sc.side = 'home' AND NOT v_home_is_nat)
       OR (sc.side = 'away' AND NOT v_away_is_nat)
  ),
  club_cand_ids AS MATERIALIZED (
    SELECT DISTINCT player_id FROM club_candidates
  ),
  -- Single set-based scan on active season partition of core.lineup_players (replaces ~120 correlated subqueries)
  club_lineups AS MATERIALIZED (
    SELECT
      lp.player_id,
      lp.team_id,
      t.is_national,
      m.match_date,
      coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') AS ko,
      m.id AS match_id
    FROM club_cand_ids ci
    JOIN core.lineup_players lp
      ON lp.season_id = v_season_id AND lp.player_id = ci.player_id
    JOIN core.matches m
      ON m.id = lp.match_id AND m.season_id = v_season_id
    JOIN core.teams t ON t.id = lp.team_id
    WHERE v_kickoff IS NULL
       OR coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') < v_kickoff
  ),
  latest_non_nat_club AS (
    SELECT DISTINCT ON (player_id)
      player_id,
      team_id AS latest_club_id
    FROM club_lineups
    WHERE is_national IS NOT TRUE
    ORDER BY player_id, ko DESC, match_id DESC
  ),
  last_team_day AS (
    SELECT player_id, team_id, max(match_date) AS last_club_day
    FROM club_lineups
    GROUP BY player_id, team_id
  ),
  tm_club_squads AS MATERIALIZED (
    SELECT i.entity_id AS team_id, q.player_key, q.read_on
    FROM side_teams st
    JOIN core.provider_ids i
      ON i.entity_type = 'team' AND i.provider = 'transfermarkt' AND i.is_current AND i.entity_id = st.team_id
    JOIN LATERAL (
      SELECT max(s.season_year) AS year
      FROM core.provider_squads s
      WHERE s.provider = 'transfermarkt' AND s.club_key = i.provider_key AND s.absent_since IS NULL
    ) last_yr ON last_yr.year IS NOT NULL
    JOIN core.provider_squads q
      ON q.provider = 'transfermarkt' AND q.club_key = i.provider_key
     AND q.season_year = last_yr.year AND q.absent_since IS NULL
    WHERE NOT st.is_nat
      AND NOT EXISTS (
        SELECT 1 FROM ops.provider_links k
        WHERE k.entity_type = 'team' AND k.provider = 'transfermarkt'
          AND k.provider_key = i.provider_key AND k.quarantined_at IS NOT NULL
      )
  ),
  tm_club_read AS (
    SELECT team_id, max(read_on) AS read_on
    FROM tm_club_squads
    GROUP BY team_id
  ),
  tm_cand_ids AS MATERIALIZED (
    SELECT pi.entity_id AS player_id, pi.provider_key
    FROM club_cand_ids ci
    JOIN core.provider_ids pi
      ON pi.entity_type = 'player' AND pi.provider = 'transfermarkt'
     AND pi.is_current AND pi.entity_id = ci.player_id
    WHERE NOT EXISTS (
      SELECT 1 FROM ops.provider_links k
      WHERE k.entity_type = 'player' AND k.provider = 'transfermarkt'
        AND k.provider_key = pi.provider_key AND k.quarantined_at IS NOT NULL
    )
  ),
  player_departed AS (
    SELECT
      cc.player_id,
      cc.team_id,
      (
        (lnc.latest_club_id IS NOT NULL AND lnc.latest_club_id <> cc.team_id)
        OR (
          tcr.read_on IS NOT NULL
          AND (ltd.last_club_day IS NULL OR tcr.read_on >= ltd.last_club_day)
          AND EXISTS (SELECT 1 FROM tm_cand_ids tci WHERE tci.player_id = cc.player_id)
          AND NOT EXISTS (
            SELECT 1
            FROM tm_cand_ids tci
            JOIN tm_club_squads tcs ON tcs.team_id = cc.team_id AND tcs.player_key = tci.provider_key
            WHERE tci.player_id = cc.player_id
          )
        )
      ) AS departed
    FROM club_candidates cc
    LEFT JOIN latest_non_nat_club lnc ON lnc.player_id = cc.player_id
    LEFT JOIN last_team_day ltd ON ltd.player_id = cc.player_id AND ltd.team_id = cc.team_id
    LEFT JOIN tm_club_read tcr ON tcr.team_id = cc.team_id
  ),
  -- Flipped-join historical vs opponent: gather opponent matches over 5 seasons first (~300 rows),
  -- then probe core.player_match_stats with explicit season_id = ANY(v_vs_seasons) partition pruning.
  opp_targets(side, opp_team_id) AS (
    VALUES ('home'::text, v_away_id), ('away'::text, v_home_id)
  ),
  opp_matches AS MATERIALIZED (
    SELECT DISTINCT side, opp_team_id, season_id, match_id
    FROM (
      SELECT ot.side, ot.opp_team_id, m.season_id, m.id AS match_id
      FROM opp_targets ot
      JOIN core.matches m
        ON m.home_team_id = ot.opp_team_id
       AND m.season_id = ANY(v_vs_seasons)
       AND m.status = 'finished'
       AND m.id <> p_match_key
      WHERE v_kickoff IS NULL OR coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') < v_kickoff
      UNION ALL
      SELECT ot.side, ot.opp_team_id, m.season_id, m.id AS match_id
      FROM opp_targets ot
      JOIN core.matches m
        ON m.away_team_id = ot.opp_team_id
       AND m.season_id = ANY(v_vs_seasons)
       AND m.status = 'finished'
       AND m.id <> p_match_key
      WHERE v_kickoff IS NULL OR coalesce(m.kickoff_at, (m.match_date + time '12:00') AT TIME ZONE 'UTC') < v_kickoff
    ) u
  ),
  vs_opp AS (
    SELECT
      sc.player_id,
      sc.side,
      count(DISTINCT s.match_id)::integer AS matches,
      sum(s.minutes_played)::integer AS minutes,
      coalesce(sum(s.goals), 0)::integer AS goals,
      coalesce(sum(s.assists), 0)::integer AS assists,
      sum(s.xg) FILTER (WHERE s.xg IS NOT NULL AND s.xa IS NOT NULL)::double precision AS xg,
      sum(s.xa) FILTER (WHERE s.xg IS NOT NULL AND s.xa IS NOT NULL)::double precision AS xa,
      sum(s.minutes_played) FILTER (WHERE s.xg IS NOT NULL AND s.xa IS NOT NULL)::integer AS xgi_minutes
    FROM squad_candidates sc
    JOIN opp_matches om ON om.side = sc.side
    JOIN core.player_match_stats s
      ON s.season_id = ANY(v_vs_seasons)
     AND s.season_id = om.season_id
     AND s.match_id = om.match_id
     AND s.player_id = sc.player_id
     AND s.team_id <> om.opp_team_id
     AND s.minutes_played > 0
    GROUP BY sc.player_id, sc.side
  ),
  player_bundle AS (
    SELECT
      api.public_id('player', sc.player_id) AS player_id,
      sc.side,
      sc.appearances,
      sc.starts,
      sc.minutes,
      coalesce(stm.team_matches, 0) AS team_matches,
      sc.goals_sum AS goals,
      sc.assists_sum AS assists,
      sc.xg_sum AS xg,
      sc.xg_min,
      sc.xa_sum AS xa,
      sc.xa_min,
      pr.role AS probable_role,
      pr.share AS probable_share,
      pr.replaces_id,
      coalesce(pd.departed, false) AS departed,
      coalesce(rs.recent_starts, 0) AS recent_starts,
      coalesce(rc.recent_matches, 0) AS recent_matches,
      vo.matches AS vs_matches,
      vo.minutes AS vs_minutes,
      vo.goals AS vs_goals,
      vo.assists AS vs_assists,
      vo.xg AS vs_xg,
      vo.xa AS vs_xa,
      vo.xgi_minutes AS vs_xgi_minutes
    FROM squad_candidates sc
    LEFT JOIN squad_team_matches stm ON stm.team_id = sc.team_id
    LEFT JOIN probable_rows pr ON pr.team_id = sc.team_id AND pr.player_id = sc.player_id
    LEFT JOIN player_departed pd ON pd.team_id = sc.team_id AND pd.player_id = sc.player_id
    LEFT JOIN recent_starts rs ON rs.team_id = sc.team_id AND rs.player_id = sc.player_id
    LEFT JOIN recent_counts rc ON rc.team_id = sc.team_id
    LEFT JOIN vs_opp vo ON vo.player_id = sc.player_id AND vo.side = sc.side
  )
  SELECT coalesce(jsonb_agg(to_jsonb(pb) ORDER BY pb.side, pb.player_id), '[]'::jsonb)
  INTO v_players
  FROM player_bundle pb;

  RETURN jsonb_build_object(
    'match', jsonb_build_object(
      'match_id', v_match_public_id,
      'match_key', p_match_key,
      'season_id', v_season_id,
      'competition_season_id', v_cs_id,
      'comp_kind', coalesce(v_comp_kind, CASE WHEN v_is_flat_table THEN 'league' END),
      'comp_name', v_comp_name,
      'home_team_id', v_home_public_id,
      'away_team_id', v_away_public_id,
      'home_team_key', v_home_id,
      'away_team_key', v_away_id,
      'home_name', v_home_name,
      'away_name', v_away_name,
      'kickoff_at', v_kickoff,
      'status', v_status,
      'revision', v_revision
    ),
    'forecast', v_forecast,
    'xpos', v_xpos,
    'congestion', v_congestion,
    'attacking_zones', v_att_zones,
    'defensive_weak_spots', v_def_spots,
    'style_percentiles', v_style_pct,
    'style_advanced', v_style_adv,
    'edition_matches', v_edition_matches,
    'players', v_players
  );
END;
$$;

REVOKE ALL ON FUNCTION api.match_preview_bundle(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.match_preview_bundle(integer) TO vega_read;
