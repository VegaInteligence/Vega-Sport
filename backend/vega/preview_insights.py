"""Pre-game tactical insights aggregators (migration 221).

Computes and persists two edition-scoped aggregate tables read by api.match_preview_bundle:
- agg.team_attacking_zones: final-third channel share (left / centre / right) per club,
  preferring PitchAPI 16x12 team heatmaps and falling back to Opta core.match_actions on
  matches without a team heatmap. Orientation matches api.player_zones (210): y=0 is right,
  y=max is left.
- agg.team_conceded_by_position: opposing player production conceded per 9 tactical slots
  (LW, CF, RW, CAM, CDM, CM, LB, CB, RB) for GI, xG+xA, and PitchAPI xT (strictly kept NULL
  when uncollected; never mixed with Opta chain_xg).
"""

SLOTS = ("LW", "CF", "RW", "CAM", "CDM", "CM", "LB", "CB", "RB")


def slot_of_position(pos, formation=None, top_pos=None):
    """Map an Opta/PitchAPI position_id into one of the 9 tactical slots, or None.

    Mirrors core.tactical_slot(smallint, text, smallint) in 221_match_preview_insights.sql
    and aligns with vega.power.role_of().
    """
    if pos is None or pos <= 3 or pos == 11:
        return None
    row = pos // 10
    place = pos % 10
    digits = "".join(ch for ch in (formation or "") if ch.isdigit())
    back_three = len(digits) >= 3 and digits[0] == "3"
    front_four = len(digits) >= 3 and digits[-1] == "4"

    if row == 3:
        if place in (1, 2):
            return "LB"
        if place in (8, 9):
            return "RB"
        return "CB"
    if row == 4:
        if place <= 4:
            return "LB"
        if place >= 6:
            return "RB"
        return "CB"
    if row == 5:
        if place in (1, 2):
            return "LB"
        if place in (8, 9):
            return "RB"
        return "CDM"
    if row == 6:
        if place in (1, 2):
            return "LB" if back_three else "LW"
        if place in (8, 9):
            return "RB" if back_three else "RW"
        if place in (3, 7):
            return "CM"
        return "CDM"
    if row == 7:
        if place in (1, 2):
            return "LB" if back_three else "LW"
        if place in (8, 9):
            return "RB" if back_three else "RW"
        return "CM"
    if row == 8:
        if place in (1, 2):
            return "LB" if back_three else "LW"
        if place in (8, 9):
            return "RB" if back_three else "RW"
        return "CAM"
    if row == 9:
        if place in (1, 2, 3):
            return "LW"
        if place in (7, 8, 9):
            return "RW"
        return "CF" if ((top_pos if top_pos is not None else 100) // 10) <= 9 else "CAM"
    if row in (10, 11):
        if place in (1, 2):
            return "LW"
        if place in (8, 9):
            return "RW"
        if place == 3:
            return "CF" if front_four else "LW"
        if place == 7:
            return "CF" if front_four else "RW"
        return "CF"
    return None


def channel_of_y(y, max_y=100.0):
    """Classify pitch y into 'right', 'centre', or 'left' (Vega orientation: y=0 right, y=max left)."""
    if y is None or max_y is None or max_y <= 0:
        return None
    ratio = float(y) / float(max_y)
    if ratio < (1.0 / 3.0):
        return "right"
    if ratio < (2.0 / 3.0):
        return "centre"
    return "left"


def final_third_channels_from_heatmap(cells):
    """Compute final-third (left, centre, right) action totals from a 16x12 PitchAPI cell array."""
    if not cells or len(cells) != 192:
        return (0.0, 0.0, 0.0)
    left = centre = right = 0.0
    for idx, val in enumerate(cells):
        if not val:
            continue
        col = idx % 16
        if col < 10:
            continue
        weight = val / 3.0 if col == 10 else float(val)
        row = idx // 16
        if row <= 3:
            right += weight
        elif row <= 7:
            centre += weight
        else:
            left += weight
    return (left, centre, right)


ATTACKING_ZONES_SQL = """
WITH picked_matches AS MATERIALIZED (
  SELECT m.id AS match_id, m.home_team_id, m.away_team_id
  FROM core.matches m
  WHERE m.season_id = %(sid)s
    AND m.competition_season_id = %(cs)s
    AND m.status = 'finished'
    AND (
      %(all)s
      OR (m.home_team_id IS NOT NULL AND m.home_team_id = ANY(%(teams)s::integer[]))
      OR (m.away_team_id IS NOT NULL AND m.away_team_id = ANY(%(teams)s::integer[]))
    )
),
team_matches AS MATERIALIZED (
  SELECT side.team_id, m.match_id
  FROM picked_matches m
  CROSS JOIN LATERAL (
    VALUES (m.home_team_id, true),
           (m.away_team_id, false)
  ) AS side(team_id, is_home)
  WHERE side.team_id IS NOT NULL
    AND (side.is_home OR m.home_team_id IS DISTINCT FROM m.away_team_id)
    AND (%(all)s OR side.team_id = ANY(%(teams)s::integer[]))
),
hm AS MATERIALIZED (
  SELECT
    tm.team_id, tm.match_id,
    coalesce(sum(CASE WHEN (u.i - 1) / 16 >= 8 AND (u.i - 1) %% 16 >= 11 THEN greatest(u.v::double precision, 0)
                      WHEN (u.i - 1) / 16 >= 8 AND (u.i - 1) %% 16 = 10 THEN greatest(u.v::double precision, 0) / 3.0 ELSE 0 END), 0) AS left_a,
    coalesce(sum(CASE WHEN (u.i - 1) / 16 BETWEEN 4 AND 7 AND (u.i - 1) %% 16 >= 11 THEN greatest(u.v::double precision, 0)
                      WHEN (u.i - 1) / 16 BETWEEN 4 AND 7 AND (u.i - 1) %% 16 = 10 THEN greatest(u.v::double precision, 0) / 3.0 ELSE 0 END), 0) AS centre_a,
    coalesce(sum(CASE WHEN (u.i - 1) / 16 <= 3 AND (u.i - 1) %% 16 >= 11 THEN greatest(u.v::double precision, 0)
                      WHEN (u.i - 1) / 16 <= 3 AND (u.i - 1) %% 16 = 10 THEN greatest(u.v::double precision, 0) / 3.0 ELSE 0 END), 0) AS right_a,
    'heatmaps'::text AS src
  FROM team_matches tm
  JOIN core.team_heatmaps h
    ON h.season_id = %(sid)s AND h.match_id = tm.match_id AND h.team_id = tm.team_id AND h.actions > 0 AND h.cells IS NOT NULL
  CROSS JOIN LATERAL unnest(h.cells) WITH ORDINALITY u(v, i)
  WHERE h.match_id = ANY(ARRAY(SELECT match_id FROM picked_matches))
  GROUP BY tm.team_id, tm.match_id
),
need_action_teams AS MATERIALIZED (
  SELECT tm.team_id, tm.match_id
  FROM team_matches tm
  WHERE NOT EXISTS (SELECT 1 FROM hm WHERE hm.match_id = tm.match_id AND hm.team_id = tm.team_id)
),
act_raw AS MATERIALIZED (
  SELECT
    a.match_id, a.team_id,
    count(*) FILTER (WHERE a.y >= 200.0 / 3.0)::double precision AS left_a,
    count(*) FILTER (WHERE a.y >= 100.0 / 3.0 AND a.y < 200.0 / 3.0)::double precision AS centre_a,
    count(*) FILTER (WHERE a.y < 100.0 / 3.0)::double precision AS right_a
  FROM core.match_actions a
  WHERE a.season_id = %(sid)s
    AND a.match_id = ANY(ARRAY(SELECT DISTINCT match_id FROM need_action_teams))
    AND a.x >= 200.0 / 3.0 AND a.y IS NOT NULL
    AND (a.type_code IS NULL OR a.type_code NOT IN (17, 43))
  GROUP BY a.match_id, a.team_id
),
act AS (
  SELECT nat.team_id, nat.match_id, ar.left_a, ar.centre_a, ar.right_a, 'actions'::text AS src
  FROM need_action_teams nat
  JOIN act_raw ar ON ar.match_id = nat.match_id AND ar.team_id = nat.team_id
),
combined AS (
  SELECT * FROM hm
  UNION ALL
  SELECT * FROM act
),
agg_rows AS MATERIALIZED (
  SELECT
    %(cs)s::integer AS competition_season_id,
    %(sid)s::smallint AS season_id,
    team_id,
    count(DISTINCT match_id)::integer AS matches,
    sum(left_a ORDER BY match_id, src) AS left_actions,
    sum(centre_a ORDER BY match_id, src) AS centre_actions,
    sum(right_a ORDER BY match_id, src) AS right_actions,
    sum(left_a + centre_a + right_a ORDER BY match_id, src) AS total_actions,
    CASE WHEN count(DISTINCT src) > 1 THEN 'mixed' ELSE min(src) END AS source
  FROM combined
  GROUP BY team_id
  HAVING sum(left_a + centre_a + right_a) > 0
),
upserted AS (
  INSERT INTO agg.team_attacking_zones (
    competition_season_id, season_id, team_id, matches,
    left_actions, centre_actions, right_actions, total_actions, source, updated_at
  )
  SELECT
    competition_season_id, season_id, team_id, matches,
    left_actions, centre_actions, right_actions, total_actions, source, now()
  FROM agg_rows
  ON CONFLICT (competition_season_id, team_id) DO UPDATE SET
    season_id = EXCLUDED.season_id,
    matches = EXCLUDED.matches,
    left_actions = EXCLUDED.left_actions,
    centre_actions = EXCLUDED.centre_actions,
    right_actions = EXCLUDED.right_actions,
    total_actions = EXCLUDED.total_actions,
    source = EXCLUDED.source,
    updated_at = now()
  WHERE (
    agg.team_attacking_zones.season_id,
    agg.team_attacking_zones.matches,
    agg.team_attacking_zones.left_actions,
    agg.team_attacking_zones.centre_actions,
    agg.team_attacking_zones.right_actions,
    agg.team_attacking_zones.total_actions,
    agg.team_attacking_zones.source
  ) IS DISTINCT FROM (
    EXCLUDED.season_id,
    EXCLUDED.matches,
    EXCLUDED.left_actions,
    EXCLUDED.centre_actions,
    EXCLUDED.right_actions,
    EXCLUDED.total_actions,
    EXCLUDED.source
  )
)
DELETE FROM agg.team_attacking_zones z
WHERE z.competition_season_id = %(cs)s
  AND (%(all)s OR z.team_id = ANY(%(teams)s::integer[]))
  AND NOT EXISTS (SELECT 1 FROM agg_rows a WHERE a.team_id = z.team_id)
"""


CONCEDED_BY_POSITION_SQL = """
WITH picked_matches AS MATERIALIZED (
  SELECT m.id AS match_id, m.source::text AS match_source, m.home_team_id, m.away_team_id
  FROM core.matches m
  WHERE m.season_id = %(sid)s
    AND m.competition_season_id = %(cs)s
    AND m.status = 'finished'
    AND (
      %(all)s
      OR (m.home_team_id IS NOT NULL AND m.home_team_id = ANY(%(teams)s::integer[]))
      OR (m.away_team_id IS NOT NULL AND m.away_team_id = ANY(%(teams)s::integer[]))
    )
),
team_matches AS MATERIALIZED (
  SELECT side.team_id, m.match_id, m.match_source, side.opp_team_id
  FROM picked_matches m
  CROSS JOIN LATERAL (
    VALUES (m.home_team_id, m.away_team_id, true),
           (m.away_team_id, m.home_team_id, false)
  ) AS side(team_id, opp_team_id, is_home)
  WHERE side.team_id IS NOT NULL
    AND (side.is_home OR m.home_team_id IS DISTINCT FROM m.away_team_id)
    AND (%(all)s OR side.team_id = ANY(%(teams)s::integer[]))
),
needed_opp_matches AS MATERIALIZED (
  SELECT DISTINCT match_id, match_source
  FROM team_matches
  WHERE opp_team_id IS NOT NULL
),
picked_pms AS MATERIALIZED (
  SELECT ps.match_id, ps.team_id, ps.player_id, ps.position_id, ps.goals, ps.assists, ps.xg, ps.xa
  FROM core.player_match_stats ps
  WHERE ps.season_id = %(sid)s
    AND ps.match_id = ANY(ARRAY(SELECT match_id FROM needed_opp_matches))
    AND ps.minutes_played > 0
),
picked_lineups AS MATERIALIZED (
  SELECT l.match_id, l.team_id, l.formation
  FROM core.lineups l
  WHERE l.season_id = %(sid)s
    AND l.match_id = ANY(ARRAY(SELECT match_id FROM needed_opp_matches))
),
picked_lp AS MATERIALIZED (
  SELECT lp.match_id, lp.team_id, lp.player_id, lp.position_id
  FROM core.lineup_players lp
  WHERE lp.season_id = %(sid)s
    AND lp.match_id = ANY(ARRAY(SELECT match_id FROM needed_opp_matches))
),
opp_top AS MATERIALIZED (
  SELECT lp.match_id, lp.team_id AS opp_team_id, max(lp.position_id)::smallint AS top_pos
  FROM picked_lp lp
  WHERE lp.position_id > 11
  GROUP BY lp.match_id, lp.team_id
),
picked_opta AS MATERIALIZED (
  SELECT od.match_id, od.player_id, od.position, od.position_side, od.sub_position
  FROM core.opta_lineup_details od
  WHERE od.season_id = %(sid)s
    AND od.match_id = ANY(ARRAY(SELECT match_id FROM needed_opp_matches WHERE match_source = 'opta'))
),
picked_adv AS MATERIALIZED (
  SELECT pa.match_id, pa.player_id, pa.xt_total
  FROM core.player_match_advanced pa
  WHERE pa.season_id = %(sid)s
    AND pa.match_id = ANY(ARRAY(SELECT match_id FROM needed_opp_matches))
),
opp_raw AS MATERIALIZED (
  SELECT
    tm.team_id,
    tm.match_id,
    ps.player_id,
    tm.match_source,
    od.position AS od_position,
    od.position_side AS od_side,
    od.sub_position AS od_sub,
    lp.position_id AS lp_pos,
    ps.position_id AS ps_pos,
    l.formation,
    ot.top_pos,
    greatest(coalesce(ps.goals, 0), 0)::integer AS goals,
    greatest(coalesce(ps.assists, 0), 0)::integer AS assists,
    (ps.xg IS NOT NULL) AS has_xg,
    greatest(coalesce(ps.xg, 0), 0)::double precision AS xg,
    greatest(coalesce(ps.xa, 0), 0)::double precision AS xa,
    (pa.xt_total IS NOT NULL) AS has_xt,
    pa.xt_total::double precision AS xt_total
  FROM team_matches tm
  JOIN picked_pms ps
    ON ps.match_id = tm.match_id AND ps.team_id = tm.opp_team_id
  LEFT JOIN picked_lineups l
    ON l.match_id = tm.match_id AND l.team_id = tm.opp_team_id
  LEFT JOIN picked_lp lp
    ON lp.match_id = tm.match_id AND lp.player_id = ps.player_id
  LEFT JOIN picked_opta od
    ON tm.match_source = 'opta' AND od.match_id = tm.match_id AND od.player_id = ps.player_id
  LEFT JOIN opp_top ot
    ON ot.match_id = tm.match_id AND ot.opp_team_id = tm.opp_team_id
  LEFT JOIN picked_adv pa
    ON pa.match_id = tm.match_id AND pa.player_id = ps.player_id
),
slot_map AS MATERIALIZED (
  SELECT
    d.match_source,
    d.od_pos_null, d.od_pos_k,
    d.od_side_null, d.od_side_k,
    d.od_sub_null, d.od_sub_k,
    d.lp_pos_k,
    d.ps_pos_k,
    d.form_null, d.form_k,
    d.top_pos_k,
    core.tactical_slot(
      coalesce(
        CASE WHEN d.match_source = 'opta' THEN core.opta_position_id(
          CASE WHEN NOT d.od_pos_null THEN d.od_pos_k END,
          CASE WHEN NOT d.od_side_null THEN d.od_side_k END,
          CASE WHEN NOT d.od_sub_null THEN d.od_sub_k END,
          CASE WHEN NOT d.form_null THEN d.form_k END
        ) END,
        nullif(d.lp_pos_k, 0::smallint),
        nullif(d.ps_pos_k, 0::smallint)
      ),
      CASE WHEN NOT d.form_null THEN d.form_k END,
      nullif(d.top_pos_k, -1::smallint)
    ) AS slot
  FROM (
    SELECT DISTINCT
      match_source,
      (od_position IS NULL) AS od_pos_null, coalesce(od_position, '') AS od_pos_k,
      (od_side IS NULL) AS od_side_null, coalesce(od_side, '') AS od_side_k,
      (od_sub IS NULL) AS od_sub_null, coalesce(od_sub, '') AS od_sub_k,
      coalesce(lp_pos, 0::smallint) AS lp_pos_k,
      coalesce(ps_pos, 0::smallint) AS ps_pos_k,
      (formation IS NULL) AS form_null, coalesce(formation, '') AS form_k,
      coalesce(top_pos, -1::smallint) AS top_pos_k
    FROM opp_raw
  ) d
),
opp_players AS MATERIALIZED (
  SELECT
    r.team_id,
    r.match_id,
    r.player_id,
    sm.slot,
    r.goals,
    r.assists,
    r.has_xg,
    r.xg,
    r.xa,
    r.has_xt,
    r.xt_total
  FROM opp_raw r
  JOIN slot_map sm
    ON sm.match_source = r.match_source
   AND sm.od_pos_null = (r.od_position IS NULL) AND sm.od_pos_k = coalesce(r.od_position, '')
   AND sm.od_side_null = (r.od_side IS NULL) AND sm.od_side_k = coalesce(r.od_side, '')
   AND sm.od_sub_null = (r.od_sub IS NULL) AND sm.od_sub_k = coalesce(r.od_sub, '')
   AND sm.lp_pos_k = coalesce(r.lp_pos, 0::smallint)
   AND sm.ps_pos_k = coalesce(r.ps_pos, 0::smallint)
   AND sm.form_null = (r.formation IS NULL) AND sm.form_k = coalesce(r.formation, '')
   AND sm.top_pos_k = coalesce(r.top_pos, -1::smallint)
),
team_counts AS MATERIALIZED (
  SELECT
    p.team_id,
    count(DISTINCT p.match_id)::integer AS matches,
    count(DISTINCT p.match_id) FILTER (WHERE p.has_xg)::integer AS xg_matches,
    count(DISTINCT p.match_id) FILTER (WHERE p.has_xt)::integer AS xt_matches
  FROM opp_players p
  WHERE p.slot IS NOT NULL
  GROUP BY p.team_id
),
agg_rows AS MATERIALIZED (
  SELECT
    %(cs)s::integer AS competition_season_id,
    %(sid)s::smallint AS season_id,
    tc.team_id,
    s.slot,
    tc.matches,
    coalesce(sum(p.goals), 0)::integer AS goals,
    coalesce(sum(p.assists), 0)::integer AS assists,
    coalesce(sum(p.goals + p.assists), 0)::integer AS gi,
    coalesce(sum(p.xg ORDER BY p.match_id, p.player_id) FILTER (WHERE p.has_xg), 0)::double precision AS xg,
    coalesce(sum(p.xa ORDER BY p.match_id, p.player_id) FILTER (WHERE p.has_xg), 0)::double precision AS xa,
    tc.xg_matches,
    CASE WHEN tc.xt_matches > 0 THEN coalesce(sum(p.xt_total ORDER BY p.match_id, p.player_id) FILTER (WHERE p.has_xt), 0)::double precision END AS xt,
    tc.xt_matches
  FROM team_counts tc
  CROSS JOIN (VALUES ('LW'), ('CF'), ('RW'), ('CAM'), ('CDM'), ('CM'), ('LB'), ('CB'), ('RB')) AS s(slot)
  LEFT JOIN opp_players p ON p.team_id = tc.team_id AND p.slot = s.slot
  WHERE tc.matches > 0
  GROUP BY tc.team_id, s.slot, tc.matches, tc.xg_matches, tc.xt_matches
),
upserted AS (
  INSERT INTO agg.team_conceded_by_position (
    competition_season_id, season_id, team_id, slot,
    matches, goals, assists, gi, xg, xa, xg_matches, xt, xt_matches, updated_at
  )
  SELECT
    competition_season_id, season_id, team_id, slot,
    matches, goals, assists, gi, xg, xa, xg_matches, xt, xt_matches, now()
  FROM agg_rows
  ON CONFLICT (competition_season_id, team_id, slot) DO UPDATE SET
    season_id = EXCLUDED.season_id,
    matches = EXCLUDED.matches,
    goals = EXCLUDED.goals,
    assists = EXCLUDED.assists,
    gi = EXCLUDED.gi,
    xg = EXCLUDED.xg,
    xa = EXCLUDED.xa,
    xg_matches = EXCLUDED.xg_matches,
    xt = EXCLUDED.xt,
    xt_matches = EXCLUDED.xt_matches,
    updated_at = now()
  WHERE (
    agg.team_conceded_by_position.season_id,
    agg.team_conceded_by_position.matches,
    agg.team_conceded_by_position.goals,
    agg.team_conceded_by_position.assists,
    agg.team_conceded_by_position.gi,
    agg.team_conceded_by_position.xg,
    agg.team_conceded_by_position.xa,
    agg.team_conceded_by_position.xg_matches,
    agg.team_conceded_by_position.xt,
    agg.team_conceded_by_position.xt_matches
  ) IS DISTINCT FROM (
    EXCLUDED.season_id,
    EXCLUDED.matches,
    EXCLUDED.goals,
    EXCLUDED.assists,
    EXCLUDED.gi,
    EXCLUDED.xg,
    EXCLUDED.xa,
    EXCLUDED.xg_matches,
    EXCLUDED.xt,
    EXCLUDED.xt_matches
  )
)
DELETE FROM agg.team_conceded_by_position d
WHERE d.competition_season_id = %(cs)s
  AND (%(all)s OR d.team_id = ANY(%(teams)s::integer[]))
  AND NOT EXISTS (SELECT 1 FROM agg_rows a WHERE a.team_id = d.team_id AND a.slot = d.slot)
"""


def _tables_ready(conn):
    row = conn.execute(
        "SELECT to_regclass('agg.team_attacking_zones') IS NOT NULL "
        "AND to_regclass('agg.team_conceded_by_position') IS NOT NULL"
    ).fetchone()
    return bool(row and row[0])


def refresh_competition_season(conn, cs, sid, teams=None):
    """Refresh pre-game tactical zone & conceded-by-position aggregates for one edition.

    Safe to call on schemas prior to migration 221 (no-ops when tables do not exist yet).
    Each statement atomically upserts changed rows (IS DISTINCT FROM) and prunes stale rows
    for both full and incremental team refreshes.
    """
    if not _tables_ready(conn):
        return
    args = {"cs": cs, "sid": sid, "all": teams is None, "teams": sorted(teams or [])}
    conn.execute(ATTACKING_ZONES_SQL, args)
    conn.execute(CONCEDED_BY_POSITION_SQL, args)
