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
WITH scoped_teams AS MATERIALIZED (
  SELECT DISTINCT team_id FROM (
    SELECT m.home_team_id AS team_id FROM core.matches m
    WHERE m.season_id = %(sid)s AND m.competition_season_id = %(cs)s AND m.status = 'finished' AND m.home_team_id IS NOT NULL
    UNION
    SELECT m.away_team_id AS team_id FROM core.matches m
    WHERE m.season_id = %(sid)s AND m.competition_season_id = %(cs)s AND m.status = 'finished' AND m.away_team_id IS NOT NULL
  ) t
  WHERE %(all)s OR t.team_id = ANY(%(teams)s)
),
team_matches AS MATERIALIZED (
  SELECT st.team_id, m.id AS match_id
  FROM scoped_teams st
  JOIN core.matches m
    ON m.season_id = %(sid)s
   AND m.competition_season_id = %(cs)s
   AND m.status = 'finished'
   AND (m.home_team_id = st.team_id OR m.away_team_id = st.team_id)
),
hm AS MATERIALIZED (
  SELECT
    tm.team_id, tm.match_id,
    coalesce(sum(CASE WHEN (u.i - 1) / 16 >= 8 AND (u.i - 1) %% 16 >= 11 THEN u.v::double precision
                      WHEN (u.i - 1) / 16 >= 8 AND (u.i - 1) %% 16 = 10 THEN u.v::double precision / 3.0 ELSE 0 END), 0) AS left_a,
    coalesce(sum(CASE WHEN (u.i - 1) / 16 BETWEEN 4 AND 7 AND (u.i - 1) %% 16 >= 11 THEN u.v::double precision
                      WHEN (u.i - 1) / 16 BETWEEN 4 AND 7 AND (u.i - 1) %% 16 = 10 THEN u.v::double precision / 3.0 ELSE 0 END), 0) AS centre_a,
    coalesce(sum(CASE WHEN (u.i - 1) / 16 <= 3 AND (u.i - 1) %% 16 >= 11 THEN u.v::double precision
                      WHEN (u.i - 1) / 16 <= 3 AND (u.i - 1) %% 16 = 10 THEN u.v::double precision / 3.0 ELSE 0 END), 0) AS right_a,
    'heatmaps'::text AS src
  FROM team_matches tm
  JOIN core.team_heatmaps h
    ON h.season_id = %(sid)s AND h.match_id = tm.match_id AND h.team_id = tm.team_id AND h.actions > 0 AND h.cells IS NOT NULL
  CROSS JOIN LATERAL unnest(h.cells) WITH ORDINALITY u(v, i)
  GROUP BY tm.team_id, tm.match_id
),
act AS (
  SELECT
    tm.team_id, tm.match_id,
    count(*) FILTER (WHERE a.y >= 200.0 / 3.0)::double precision AS left_a,
    count(*) FILTER (WHERE a.y >= 100.0 / 3.0 AND a.y < 200.0 / 3.0)::double precision AS centre_a,
    count(*) FILTER (WHERE a.y < 100.0 / 3.0)::double precision AS right_a,
    'actions'::text AS src
  FROM team_matches tm
  JOIN core.match_actions a
    ON a.season_id = %(sid)s AND a.match_id = tm.match_id AND a.team_id = tm.team_id
   AND a.x >= 200.0 / 3.0 AND a.y IS NOT NULL
   AND (a.type_code IS NULL OR a.type_code NOT IN (17, 43))
  WHERE NOT EXISTS (SELECT 1 FROM hm WHERE hm.match_id = tm.match_id AND hm.team_id = tm.team_id)
  GROUP BY tm.team_id, tm.match_id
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
    sum(left_a) AS left_actions,
    sum(centre_a) AS centre_actions,
    sum(right_a) AS right_actions,
    sum(left_a + centre_a + right_a) AS total_actions,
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
WITH scoped_teams AS MATERIALIZED (
  SELECT DISTINCT team_id FROM (
    SELECT m.home_team_id AS team_id FROM core.matches m
    WHERE m.season_id = %(sid)s AND m.competition_season_id = %(cs)s AND m.status = 'finished' AND m.home_team_id IS NOT NULL
    UNION
    SELECT m.away_team_id AS team_id FROM core.matches m
    WHERE m.season_id = %(sid)s AND m.competition_season_id = %(cs)s AND m.status = 'finished' AND m.away_team_id IS NOT NULL
  ) t
  WHERE %(all)s OR t.team_id = ANY(%(teams)s)
),
team_matches AS MATERIALIZED (
  SELECT
    st.team_id, m.id AS match_id, m.source::text AS match_source,
    CASE WHEN m.home_team_id = st.team_id THEN m.away_team_id ELSE m.home_team_id END AS opp_team_id
  FROM scoped_teams st
  JOIN core.matches m
    ON m.season_id = %(sid)s
   AND m.competition_season_id = %(cs)s
   AND m.status = 'finished'
   AND (m.home_team_id = st.team_id OR m.away_team_id = st.team_id)
),
opp_top AS MATERIALIZED (
  SELECT tm.match_id, tm.opp_team_id, max(lp.position_id)::smallint AS top_pos
  FROM team_matches tm
  JOIN core.lineup_players lp
    ON lp.season_id = %(sid)s AND lp.match_id = tm.match_id AND lp.team_id = tm.opp_team_id AND lp.position_id > 11
  GROUP BY tm.match_id, tm.opp_team_id
),
opp_players AS MATERIALIZED (
  SELECT
    tm.team_id,
    tm.match_id,
    core.tactical_slot(
      coalesce(
        CASE WHEN tm.match_source = 'opta' THEN core.opta_position_id(od.position, od.position_side, od.sub_position, l.formation) END,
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
  FROM team_matches tm
  JOIN core.player_match_stats ps
    ON ps.season_id = %(sid)s AND ps.match_id = tm.match_id AND ps.team_id = tm.opp_team_id AND ps.minutes_played > 0
  LEFT JOIN core.lineups l
    ON l.season_id = %(sid)s AND l.match_id = tm.match_id AND l.team_id = tm.opp_team_id
  LEFT JOIN core.lineup_players lp
    ON lp.season_id = %(sid)s AND lp.match_id = tm.match_id AND lp.player_id = ps.player_id
  LEFT JOIN core.opta_lineup_details od
    ON od.season_id = %(sid)s AND od.match_id = tm.match_id AND od.player_id = ps.player_id
  LEFT JOIN opp_top ot
    ON ot.match_id = tm.match_id AND ot.opp_team_id = tm.opp_team_id
  LEFT JOIN core.player_match_advanced pa
    ON pa.season_id = %(sid)s AND pa.match_id = tm.match_id AND pa.player_id = ps.player_id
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
    coalesce(sum(p.xg) FILTER (WHERE p.has_xg), 0)::double precision AS xg,
    coalesce(sum(p.xa) FILTER (WHERE p.has_xg), 0)::double precision AS xa,
    tc.xg_matches,
    CASE WHEN tc.xt_matches > 0 THEN coalesce(sum(p.xt_total) FILTER (WHERE p.has_xt), 0)::double precision END AS xt,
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
