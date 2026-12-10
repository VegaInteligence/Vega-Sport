"""Calculator: rebuilds agg season tables for the scopes marked in ops.dirty_scopes.

Every statement recomputes a scope from core, so a correction or a removed match is
reflected exactly. A dirty row is cleared only if its revision did not move while the
scope was being computed; a newer correction therefore always triggers another pass.
"""

import re
import time

from psycopg import pq, sql

from .club_indicators import PAIRED, paired_columns
from . import preview_insights
from .schema_contract import PLAYER_STATS_COLUMNS
from .store import dirty_scope_order
from .metric_catalog import (
    PLAYER_ADVANCED,
    PLAYER_BASE,
    PLAYER_METRICS,
    PLAYER_RATIOS,
    TEAM_ADVANCED,
    TEAM_BASE,
    TEAM_METRICS,
    TEAM_RATIOS,
    KEEPER_ZERO_STATS,
    NO_SHOT_FACED,
    ZERO_STATS,
    metric_columns,
    ratio_columns,
)

POINTS = {"win": 3, "draw": 1, "loss": 0}


def _cast(kind):
    return "::real" if kind == "real" else "::integer"


def _distinct_guard(alias, cols, chunk=40):
    """Chunked IS DISTINCT FROM guard so no-op recalculations skip row updates (#176)."""
    parts = []
    for i in range(0, len(cols), chunk):
        group = cols[i : i + chunk]
        if len(group) == 1:
            parts.append(f"{alias}.{group[0]} IS DISTINCT FROM EXCLUDED.{group[0]}")
        else:
            left = ", ".join(f"{alias}.{c}" for c in group)
            right = ", ".join(f"EXCLUDED.{c}" for c in group)
            parts.append(f"({left}) IS DISTINCT FROM ({right})")
    return " OR ".join(parts)


def _finite_real(expr):
    return f"({expr} IS NOT NULL AND {expr} <> 'NaN'::real AND {expr} <> 'Infinity'::real AND {expr} <> '-Infinity'::real)"


def _metric_aggregates(metric, alias, minutes, *, prefix=""):
    """SELECT items aggregating one metric over rows of `alias`."""
    col = f"{alias}.{metric.column}"
    filled = _finite_real(col) if metric.real else f"{col} IS NOT NULL"
    names = [name for name, _ in metric_columns(metric, prefix=prefix, minutes=minutes is not None)]
    kinds = dict(metric_columns(metric, prefix=prefix, minutes=minutes is not None))
    items = []
    if metric.rule == "rating":
        rated = f"{filled} AND {minutes} > 0"
        items += [
            f"sum({col}*{minutes}) FILTER (WHERE {rated})",
            f"sum({minutes}) FILTER (WHERE {rated})",
            f"count(*) FILTER (WHERE {rated})",
        ]
        if minutes is not None:
            items.append(f"sum({minutes}) FILTER (WHERE {rated})")
    else:
        if metric.rule == "weighted_mean":
            weight = f"{alias}.{metric.weight}"
            both = f"{filled} AND {weight} IS NOT NULL"
            items += [
                f"sum({col}*{weight}) FILTER (WHERE {both})",
                f"sum({weight}) FILTER (WHERE {both})",
            ]
        elif metric.rule == "max":
            items.append(f"max({col}) FILTER (WHERE {filled})" if metric.real else f"max({col})")
        else:  # sum and match_mean keep the plain sum; a mean divides it by _n.
            items.append(f"sum({col}) FILTER (WHERE {filled})" if metric.real else f"sum({col})")
        items.append(f"count(*) FILTER (WHERE {filled})" if metric.real else f"count({col})")
        if minutes is not None:
            items.append(f"sum({minutes}) FILTER (WHERE {filled})")
    return [f"({expr}){_cast(kinds[name])} AS {name}" for expr, name in zip(items, names)]


def _ratio_aggregates(ratio, alias, *, prefix=""):
    present = " AND ".join(f"{alias}.{c} IS NOT NULL" for c in ratio.columns)
    num = " ".join(f"{alias}.{t}" if t.isidentifier() else t for t in _tokens(ratio.numerator))
    den = " ".join(f"{alias}.{t}" if t.isidentifier() else t for t in _tokens(ratio.denominator))
    names = [name for name, _ in ratio_columns(ratio, prefix=prefix)]
    return [
        f"(sum({num}) FILTER (WHERE {present}))::real AS {names[0]}",
        f"(sum({den}) FILTER (WHERE {present}))::real AS {names[1]}",
        f"(count(*) FILTER (WHERE {present}))::integer AS {names[2]}",
    ]


def _tokens(expression):
    out, word = [], ""
    for ch in expression:
        if ch.isalnum() or ch == "_":
            word += ch
        else:
            if word:
                out.append(word)
                word = ""
            out.append(ch)
    if word:
        out.append(word)
    return out


def _player_sql():
    base = [m for m in PLAYER_METRICS if m.table == PLAYER_BASE]
    adv = [m for m in PLAYER_METRICS if m.table == PLAYER_ADVANCED]
    b_items, a_items = [], []
    for m in base:
        b_items += _metric_aggregates(m, "s", "s.minutes_played")
    for r in PLAYER_RATIOS:
        (b_items if r.table == PLAYER_BASE else a_items).extend(_ratio_aggregates(r, "s" if r.table == PLAYER_BASE else "a"))
    for m in adv:
        a_items += _metric_aggregates(m, "a", "a.minutes_played")
    b_cols = [i.rsplit(" AS ", 1)[1] for i in b_items]
    a_cols = [i.rsplit(" AS ", 1)[1] for i in a_items]
    columns = ["appearances", "starts", "minutes", *b_cols, *a_cols]
    scope = "AND (%(all)s OR ({x}.player_id, {x}.team_id) IN (SELECT player_id, team_id FROM scope))"
    # A season is its finished matches, as on the team side (VI-23 B1): a canceled, postponed,
    # suspended, live, awarded or future match, its statistics or its line-up, is not one of them.
    finished = "AND m.status = 'finished'"
    # The statistics rows, a blank given its zero where the match says so (068); for the
    # starting goalkeeper's own statistics, in his rows alone (070).
    nothing_faced = " AND coalesce(r.saves, 0) = 0 AND coalesce(r.goals_conceded, 0) = 0"

    # Starting goalkeeper (position_id = 11) OR substitute goalkeeper (not starter, identified
    # via stats position_id = 11 or presence of a goalkeeper-only stat, never catching bench outfielders).
    is_keeper = (
        "(lp.position_id = 11 OR (lp.is_starter IS NOT TRUE AND ("
        "r.position_id = 11 OR r.saves IS NOT NULL OR r.goals_conceded IS NOT NULL "
        "OR r.punches IS NOT NULL OR r.high_claims IS NOT NULL)))"
    )

    def given(c):
        if c in ZERO_STATS:
            return f"coalesce(r.{c}, CASE WHEN r.touches IS NOT NULL AND z.{c} THEN 0 END) AS {c}"
        if c in KEEPER_ZERO_STATS:
            faced = nothing_faced if c in NO_SHOT_FACED else ""
            return f"coalesce(r.{c}, CASE WHEN r.touches IS NOT NULL AND {is_keeper}{faced} AND z.{c} THEN 0 END) AS {c}"
        return f"r.{c}"

    read = ", ".join(given(c) for c in PLAYER_STATS_COLUMNS)
    statement = f"""
WITH scope AS (
  SELECT unnest(%(players)s::integer[]) AS player_id, unnest(%(teams)s::integer[]) AS team_id
), b AS (
  SELECT s.player_id, s.team_id,
    count(*) FILTER (WHERE s.minutes_played > 0)::integer AS appearances,
    coalesce(sum(s.minutes_played), 0)::integer AS minutes,
    {", ".join(b_items)}
  FROM (SELECT r.season_id, r.match_id, r.player_id, r.team_id, {read}
        FROM core.player_match_stats r
        LEFT JOIN agg.match_zeros z ON z.season_id = r.season_id AND z.match_id = r.match_id
        LEFT JOIN core.lineup_players lp ON lp.season_id = r.season_id AND lp.match_id = r.match_id AND lp.player_id = r.player_id) s
  JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id
  WHERE m.competition_season_id = %(cs)s AND s.season_id = %(sid)s {finished} {scope.format(x="s")}
  GROUP BY s.player_id, s.team_id
), a AS (
  SELECT a.player_id, a.team_id,
    count(*) FILTER (WHERE a.minutes_played > 0)::integer AS appearances,
    coalesce(sum(a.minutes_played), 0)::integer AS minutes,
    {", ".join(a_items)}
  FROM core.player_match_advanced a
  JOIN core.matches m ON m.id = a.match_id AND m.season_id = a.season_id
  WHERE m.competition_season_id = %(cs)s AND a.season_id = %(sid)s {finished} {scope.format(x="a")}
  GROUP BY a.player_id, a.team_id
), st AS (
  SELECT lp.player_id, lp.team_id, count(*) FILTER (WHERE lp.is_starter)::integer AS starts
  FROM core.lineup_players lp
  JOIN core.matches m ON m.id = lp.match_id AND m.season_id = lp.season_id
  WHERE m.competition_season_id = %(cs)s AND lp.season_id = %(sid)s {finished} {scope.format(x="lp")}
  GROUP BY lp.player_id, lp.team_id
), k AS (
  SELECT player_id, team_id FROM b UNION SELECT player_id, team_id FROM a
)
INSERT INTO agg.player_season_stats AS target (player_id, team_id, competition_season_id, season_id, {", ".join(columns)})
SELECT k.player_id, k.team_id, %(cs)s, %(sid)s,
  coalesce(b.appearances, a.appearances, 0), coalesce(st.starts, 0), coalesce(b.minutes, a.minutes, 0),
  {", ".join(f"b.{c}" for c in b_cols)}, {", ".join(f"a.{c}" for c in a_cols)}
FROM k LEFT JOIN b USING (player_id, team_id) LEFT JOIN a USING (player_id, team_id)
LEFT JOIN st USING (player_id, team_id)
ORDER BY k.player_id, k.team_id
ON CONFLICT (player_id, team_id, competition_season_id) DO UPDATE SET
  {", ".join(f"{c} = EXCLUDED.{c}" for c in columns)}, updated_at = now()
WHERE {_distinct_guard("target", columns)}
"""
    # A row stays while one finished match of the edition still holds its statistics.
    # Lock doomed rows in ascending PK order (player_id, team_id, competition_season_id) before DELETE (PN-71).
    stale = """
WITH doomed AS (
  SELECT p.player_id, p.team_id, p.competition_season_id
  FROM agg.player_season_stats p
  WHERE p.competition_season_id = %(cs)s
    AND (%(all)s OR (p.player_id, p.team_id) IN (SELECT unnest(%(players)s::integer[]), unnest(%(teams)s::integer[])))
    AND NOT EXISTS (SELECT 1 FROM core.player_match_stats s JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id
                    WHERE m.competition_season_id = p.competition_season_id AND s.season_id = p.season_id AND m.status = 'finished'
                      AND s.player_id = p.player_id AND s.team_id = p.team_id)
    AND NOT EXISTS (SELECT 1 FROM core.player_match_advanced a JOIN core.matches m ON m.id = a.match_id AND m.season_id = a.season_id
                    WHERE m.competition_season_id = p.competition_season_id AND a.season_id = p.season_id AND m.status = 'finished'
                      AND a.player_id = p.player_id AND a.team_id = p.team_id)
  ORDER BY p.player_id, p.team_id, p.competition_season_id
  FOR UPDATE
)
DELETE FROM agg.player_season_stats p
USING doomed d
WHERE p.player_id = d.player_id AND p.team_id = d.team_id AND p.competition_season_id = d.competition_season_id
"""
    return statement, stale


_ENRICHED_COLS = frozenset({"possession_pct", "big_chances", "xg_open_play", "xg_set_play"})


def _paired_aggregates():
    """The club indicators' paired supports (club_indicators.PAIRED, VI-23 B10): each part summed
    over the matches that know every input of the indicator, and the count of those matches.
    Uses agg.team_match_stats_enriched for enriched Opta columns and prefers agg.match_zonal_ppda
    for PPDA when Opta action coverage exists."""
    def _remap(expr):
        out = expr
        for col in _ENRICHED_COLS:
            out = re.sub(rf"\bo\.{col}\b", f"oe.{col}", out)
            out = re.sub(rf"\bp\.{col}\b", f"pe.{col}", out)
        return out

    items = []
    for name, (parts, inputs) in PAIRED.items():
        if name == "ppda":
            known = (
                "((zp.def_actions_att60 > 0 AND zp.opp_passes_def60 IS NOT NULL) "
                "OR (p.own_half_passes IS NOT NULL AND o.tackles IS NOT NULL AND o.interceptions IS NOT NULL AND o.fouls IS NOT NULL))"
            )
            num_expr = "CASE WHEN zp.def_actions_att60 > 0 AND zp.opp_passes_def60 IS NOT NULL THEN zp.opp_passes_def60 ELSE p.own_half_passes END"
            den_expr = "CASE WHEN zp.def_actions_att60 > 0 AND zp.opp_passes_def60 IS NOT NULL THEN zp.def_actions_att60 ELSE o.tackles + o.interceptions + o.fouls END"
            items.append(f"(sum(({num_expr})::double precision) FILTER (WHERE {known})) AS pair_ppda_num")
            items.append(f"(sum(({den_expr})::double precision) FILTER (WHERE {known})) AS pair_ppda_den")
            items.append(f"(count(*) FILTER (WHERE {known}))::integer AS pair_ppda_n")
            continue
        remapped_inputs = [_remap(c) for c in inputs]
        known = " AND ".join(f"{c} IS NOT NULL" for c in remapped_inputs)
        for part, expr in parts:
            items.append(f"(sum(({_remap(expr)})::double precision) FILTER (WHERE {known})) AS pair_{name}_{part}")
        items.append(f"(count(*) FILTER (WHERE {known}))::integer AS pair_{name}_n")
    return items


def _team_sql():
    items = []
    for side, alias, enriched_alias, adv_alias in (("for_", "o", "oe", "oa"), ("against_", "p", "pe", "pa")):
        for m in TEAM_METRICS:
            src_alias = (enriched_alias if m.column in _ENRICHED_COLS else alias) if m.table == TEAM_BASE else adv_alias
            items += _metric_aggregates(m, src_alias, None, prefix=side)
        for r in TEAM_RATIOS:
            items += _ratio_aggregates(r, alias if r.table == TEAM_BASE else adv_alias, prefix=side)
    paired = _paired_aggregates()
    items += paired
    assert [i.rsplit(" AS ", 1)[1] for i in paired] == [c for c, _ in paired_columns()]
    cols = [i.rsplit(" AS ", 1)[1] for i in items]
    fixed = ["matches", "won", "drawn", "lost", "goals_for", "goals_against", "points", "clean_sheets", "xpts", "xpts_matches",
             "xw_total", "xd_total", "xl_total",
             "has_goals_for", "has_goals_against", "has_xg_for", "has_xg_against",
             "keeper_xgot_against", "keeper_goals_against", "keeper_matches", "placement_sum", "placement_matches"]
    statement = f"""
WITH picked_matches AS MATERIALIZED (
  SELECT m.id AS match_id, m.season_id, m.home_team_id, m.away_team_id, m.home_score, m.away_score
  FROM core.matches m
  WHERE m.competition_season_id = %(cs)s AND m.season_id = %(sid)s AND m.status = 'finished'
    AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
    AND (
      %(all)s
      OR (m.home_team_id IS NOT NULL AND m.home_team_id = ANY(%(teams)s::integer[]))
      OR (m.away_team_id IS NOT NULL AND m.away_team_id = ANY(%(teams)s::integer[]))
    )
),
side AS MATERIALIZED (
  SELECT m.match_id, m.season_id, x.team_id, x.opp_id, x.gf, x.ga, x.home
  FROM picked_matches m
  CROSS JOIN LATERAL (VALUES (m.home_team_id, m.away_team_id, m.home_score, m.away_score, true),
                             (m.away_team_id, m.home_team_id, m.away_score, m.home_score, false)) AS x(team_id, opp_id, gf, ga, home)
  WHERE x.team_id IS NOT NULL
    AND (%(all)s OR x.team_id = ANY(%(teams)s::integer[]))
),
-- Single-pass action & shot summaries strictly scoped to picked_matches (replaces unpushed
-- full-season scans of the 209 enrichment/zonal-PPDA views while preserving exact 209 parity).
picked_action_teams AS MATERIALIZED (
  SELECT a.match_id, a.team_id,
    count(*) AS actions_n,
    count(*) FILTER (WHERE a.type_code = 1 AND a.outcome_code = 1)::double precision AS passes_ok,
    count(*) FILTER (WHERE a.type_code = 1 AND a.outcome_code = 1 AND a.x <= 60)::double precision AS passes_def60,
    count(*) FILTER (WHERE a.type_code IN (4, 7, 8, 45) AND a.x >= 40)::double precision AS def_att60
  FROM core.match_actions a
  WHERE a.season_id = %(sid)s
    AND a.match_id = ANY(ARRAY(SELECT match_id FROM picked_matches))
    AND a.team_id IS NOT NULL
  GROUP BY a.match_id, a.team_id
),
picked_action_match_passes AS MATERIALIZED (
  SELECT match_id, sum(passes_ok) AS total_passes
  FROM picked_action_teams
  GROUP BY match_id
),
picked_shots_agg AS MATERIALIZED (
  SELECT sh.match_id, sh.team_id,
    sum(sh.xg) FILTER (WHERE coalesce(sh.situation::text, 'regular_play') IN ('regular_play', 'fast_break', 'individual_play')) AS shot_xg_open,
    sum(sh.xg) FILTER (WHERE sh.situation::text IN ('from_corner', 'set_piece', 'free_kick', 'throw_in_set_piece')) AS shot_xg_set,
    count(*) FILTER (WHERE sh.xg >= 0.30 AND sh.is_own_goal IS NOT TRUE)::smallint AS shot_big_chances
  FROM core.shots sh
  WHERE sh.season_id = %(sid)s
    AND sh.match_id = ANY(ARRAY(SELECT match_id FROM picked_matches))
    AND sh.xg IS NOT NULL AND sh.period IS DISTINCT FROM 'penalties'
  GROUP BY sh.match_id, sh.team_id
),
team_match_stats_enriched AS MATERIALIZED (
  SELECT s.season_id, s.match_id, s.team_id, s.period,
    coalesce(s.possession_pct, CASE WHEN coalesce(pmp.total_passes, 0) > 0 THEN 100.0 * coalesce(pa.passes_ok, 0) / pmp.total_passes END)::real AS possession_pct,
    coalesce(s.big_chances, coalesce(ss.shot_big_chances, 0::smallint)) AS big_chances,
    coalesce(s.xg_open_play, ss.shot_xg_open)::real AS xg_open_play,
    coalesce(s.xg_set_play, ss.shot_xg_set)::real AS xg_set_play
  FROM core.team_match_stats s
  LEFT JOIN picked_action_match_passes pmp ON pmp.match_id = s.match_id
  LEFT JOIN picked_action_teams pa ON pa.match_id = s.match_id AND pa.team_id = s.team_id
  LEFT JOIN picked_shots_agg ss ON ss.match_id = s.match_id AND ss.team_id = s.team_id
  WHERE s.season_id = %(sid)s
    AND s.match_id = ANY(ARRAY(SELECT match_id FROM picked_matches))
    AND s.period = 'all'
),
match_zonal_ppda AS MATERIALIZED (
  SELECT zs.season_id, zs.match_id, zs.team_id,
    coalesce(po.passes_def60, 0)::double precision AS opp_passes_def60,
    coalesce(pt.def_att60, 0)::double precision AS def_actions_att60,
    coalesce(po.passes_def60, 0)::double precision / nullif(coalesce(pt.def_att60, 0)::double precision, 0) AS zonal_ppda
  FROM (
    SELECT season_id, match_id, home_team_id AS team_id, away_team_id AS opp_id
    FROM picked_matches WHERE home_team_id IS NOT NULL AND away_team_id IS NOT NULL
    UNION ALL
    SELECT season_id, match_id, away_team_id AS team_id, home_team_id AS opp_id
    FROM picked_matches WHERE home_team_id IS NOT NULL AND away_team_id IS NOT NULL
  ) zs
  LEFT JOIN picked_action_teams pt ON pt.match_id = zs.match_id AND pt.team_id = zs.team_id
  LEFT JOIN picked_action_teams po ON po.match_id = zs.match_id AND po.team_id = zs.opp_id
  WHERE CASE WHEN zs.team_id = zs.opp_id THEN coalesce(pt.actions_n, 0)
             ELSE coalesce(pt.actions_n, 0) + coalesce(po.actions_n, 0) END > 0
),
match_scoring_scoped AS MATERIALIZED (
  SELECT ms.season_id, ms.match_id, ms.own_goals_for_home, ms.own_goals_for_away, ms.penalties_home, ms.penalties_away
  FROM agg.match_scoring ms
  WHERE ms.season_id = %(sid)s
    AND ms.match_id = ANY(ARRAY(SELECT match_id FROM picked_matches))
)
INSERT INTO agg.team_season_stats AS target (team_id, competition_season_id, season_id, {", ".join(fixed)}, {", ".join(cols)})
SELECT side.team_id, %(cs)s, %(sid)s,
  count(*)::integer,
  count(*) FILTER (WHERE side.gf > side.ga)::integer,
  count(*) FILTER (WHERE side.gf = side.ga)::integer,
  count(*) FILTER (WHERE side.gf < side.ga)::integer,
  sum(side.gf)::integer, sum(side.ga)::integer,
  (3 * count(*) FILTER (WHERE side.gf > side.ga) + count(*) FILTER (WHERE side.gf = side.ga))::integer,
  count(*) FILTER (WHERE side.ga = 0)::integer,
  -- Expected points & xW/xD/xL (209, agg.match_xpts_v3: shot-by-shot Poisson-Binomial with rebound collapse + agg.xpts_v3 fallback).
  (sum(xl.xpts))::real,
  count(xl.xpts)::integer,
  (sum(xl.p_win))::real,
  (sum(xl.p_draw))::real,
  (sum(xl.p_loss))::real,
  (sum(side.gf) FILTER (WHERE o.xg IS NOT NULL AND p.xg IS NOT NULL))::integer, (sum(side.ga) FILTER (WHERE o.xg IS NOT NULL AND p.xg IS NOT NULL))::integer,
  (sum(o.xg) FILTER (WHERE o.xg IS NOT NULL AND p.xg IS NOT NULL))::real, (sum(p.xg) FILTER (WHERE o.xg IS NOT NULL AND p.xg IS NOT NULL))::real,
  (sum(p.xgot) FILTER (WHERE o.xg IS NOT NULL AND p.xg IS NOT NULL AND p.xgot IS NOT NULL))::real,
  (sum(side.ga) FILTER (WHERE o.xg IS NOT NULL AND p.xg IS NOT NULL AND p.xgot IS NOT NULL))::integer,
  count(*) FILTER (WHERE o.xg IS NOT NULL AND p.xg IS NOT NULL AND p.xgot IS NOT NULL)::integer,
  -- Placement (own xGOT − own xG) on the matches that know its two own inputs: the opponent's xG
  -- is no input of it (VI-23 stage 5, FAILURE_MODES §14.3).
  (sum(o.xgot - o.xg) FILTER (WHERE o.xg IS NOT NULL AND o.xgot IS NOT NULL))::real,
  count(*) FILTER (WHERE o.xg IS NOT NULL AND o.xgot IS NOT NULL)::integer,
  {", ".join(items)}
FROM side
LEFT JOIN core.team_match_stats o ON o.season_id = %(sid)s AND o.match_id = side.match_id AND o.team_id = side.team_id AND o.period = 'all'
LEFT JOIN core.team_match_stats p ON p.season_id = %(sid)s AND p.match_id = side.match_id AND p.team_id = side.opp_id AND p.period = 'all'
LEFT JOIN team_match_stats_enriched oe ON oe.season_id = side.season_id AND oe.match_id = side.match_id AND oe.team_id = side.team_id
LEFT JOIN team_match_stats_enriched pe ON pe.season_id = side.season_id AND pe.match_id = side.match_id AND pe.team_id = side.opp_id
LEFT JOIN match_zonal_ppda zp ON zp.season_id = side.season_id AND zp.match_id = side.match_id AND zp.team_id = side.team_id
LEFT JOIN core.team_match_advanced oa ON oa.season_id = %(sid)s AND oa.match_id = side.match_id AND oa.team_id = side.team_id
LEFT JOIN core.team_match_advanced pa ON pa.season_id = %(sid)s AND pa.match_id = side.match_id AND pa.team_id = side.opp_id
CROSS JOIN LATERAL agg.match_xpts_v3(side.season_id, side.match_id, side.team_id, side.opp_id, o.xg, p.xg) xl
-- The match's scoring, one definition with the read API (132, agg.match_scoring: VI-23 stage 8,
-- FAILURE_MODES §17): own goals from the goal events, penalty attempts from the reconciled shot set.
LEFT JOIN match_scoring_scoped sc ON sc.season_id = side.season_id AND sc.match_id = side.match_id
CROSS JOIN LATERAL (SELECT CASE WHEN side.home THEN sc.own_goals_for_home ELSE sc.own_goals_for_away END AS own_goals_for,
                           CASE WHEN side.home THEN sc.own_goals_for_away ELSE sc.own_goals_for_home END AS own_goals_against,
                           CASE WHEN side.home THEN sc.penalties_home ELSE sc.penalties_away END AS penalties) q
GROUP BY side.team_id
ORDER BY side.team_id
ON CONFLICT (team_id, competition_season_id) DO UPDATE SET
  {", ".join(f"{c} = EXCLUDED.{c}" for c in [*fixed, *cols])}, updated_at = now()
WHERE {_distinct_guard("target", [*fixed, *cols])}
"""
    stale = """
DELETE FROM agg.team_season_stats t
WHERE t.competition_season_id = %(cs)s AND (%(all)s OR t.team_id = ANY(%(teams)s::integer[]))
  AND NOT EXISTS (SELECT 1 FROM core.matches m WHERE m.competition_season_id = t.competition_season_id
                  AND m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
                  AND t.team_id IN (m.home_team_id, m.away_team_id))
"""
    return statement, stale


PLAYER_SQL, PLAYER_STALE_SQL = _player_sql()
TEAM_SQL, TEAM_STALE_SQL = _team_sql()

STANDINGS_SQL = """
WITH played AS (
  SELECT CASE WHEN r.stage = 'group' THEN 'group' END AS stage, m.group_name, x.team_id, x.gf, x.ga
  FROM core.matches m
  LEFT JOIN core.rounds r ON r.id = m.round_id
  CROSS JOIN LATERAL (VALUES (m.home_team_id, m.home_score, m.away_score),
                             (m.away_team_id, m.away_score, m.home_score)) AS x(team_id, gf, ga)
  WHERE m.competition_season_id = %(cs)s AND m.status IN ('finished', 'awarded')
    AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL AND x.team_id IS NOT NULL
    AND coalesce(r.stage, 'regular') IN ('regular', 'group')
), totals AS (
  SELECT stage, group_name, team_id, count(*) AS played,
    count(*) FILTER (WHERE gf > ga) AS won, count(*) FILTER (WHERE gf = ga) AS drawn,
    count(*) FILTER (WHERE gf < ga) AS lost, sum(gf) AS goals_for, sum(ga) AS goals_against,
    3 * count(*) FILTER (WHERE gf > ga) + count(*) FILTER (WHERE gf = ga) AS points
  FROM played GROUP BY stage, group_name, team_id
)
INSERT INTO agg.standings AS target (competition_season_id, stage, group_name, team_id, position, played, won, drawn, lost, goals_for, goals_against, points)
SELECT %(cs)s, t.stage, t.group_name, t.team_id,
  row_number() OVER (PARTITION BY t.stage, t.group_name
                     ORDER BY t.points DESC, t.goals_for - t.goals_against DESC, t.goals_for DESC, tm.name, t.team_id),
  t.played, t.won, t.drawn, t.lost, t.goals_for, t.goals_against, t.points
FROM totals t JOIN core.teams tm ON tm.id = t.team_id
ON CONFLICT (competition_season_id, stage, group_name, team_id) DO UPDATE SET
  position = EXCLUDED.position, played = EXCLUDED.played, won = EXCLUDED.won, drawn = EXCLUDED.drawn,
  lost = EXCLUDED.lost, goals_for = EXCLUDED.goals_for, goals_against = EXCLUDED.goals_against,
  points = EXCLUDED.points, updated_at = now()
WHERE (target.position, target.played, target.won, target.drawn, target.lost, target.goals_for, target.goals_against, target.points)
  IS DISTINCT FROM
      (EXCLUDED.position, EXCLUDED.played, EXCLUDED.won, EXCLUDED.drawn, EXCLUDED.lost, EXCLUDED.goals_for, EXCLUDED.goals_against, EXCLUDED.points)
"""

STANDINGS_STALE_SQL = """
DELETE FROM agg.standings s
WHERE s.competition_season_id = %(cs)s
  AND NOT EXISTS (
    SELECT 1
    FROM core.matches m
    LEFT JOIN core.rounds r ON r.id = m.round_id
    WHERE m.competition_season_id = %(cs)s AND m.status IN ('finished', 'awarded')
      AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
      AND coalesce(r.stage, 'regular') IN ('regular', 'group')
      AND (CASE WHEN r.stage = 'group' THEN 'group' END) IS NOT DISTINCT FROM s.stage
      AND m.group_name IS NOT DISTINCT FROM s.group_name
      AND s.team_id IN (m.home_team_id, m.away_team_id)
  )
"""

GAME_STATE_GOALS_SQL = """
SELECT m.id, m.home_team_id, m.away_team_id, m.home_score, m.away_score,
  (m.home_score_et IS NOT NULL OR m.away_score_et IS NOT NULL) AS has_et,
  e.minute, e.minute_added, e.team_id, e.period::text
FROM core.matches m
JOIN core.match_coverage c ON c.season_id = m.season_id AND c.match_id = m.id AND c.events = 'ok'
LEFT JOIN core.match_events e ON e.season_id = m.season_id AND e.match_id = m.id AND e.event_type = 'goal'
  AND e.period IS DISTINCT FROM 'penalties'  -- shoot-out kicks are not goals
WHERE m.competition_season_id = %(cs)s AND m.season_id = %(sid)s AND m.status = 'finished'
  AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
  AND (%(all)s OR m.home_team_id = ANY(%(teams)s::integer[]) OR m.away_team_id = ANY(%(teams)s::integer[]))
ORDER BY m.id,
  CASE e.period::text WHEN 'first_half' THEN 1 WHEN 'second_half' THEN 2 WHEN 'extra_time' THEN 3 ELSE 4 END,
  e.minute, e.minute_added NULLS FIRST, e.seq
"""

STATE_COLUMNS = (
    "matches", "scored_first", "scored_first_won", "scored_first_drawn", "scored_first_lost",
    "scored_first_points", "conceded_first", "conceded_first_won", "conceded_first_drawn",
    "conceded_first_lost", "conceded_first_points", "goalless", "points_from_behind",
    "points_dropped_from_lead", "minutes_leading", "minutes_level", "minutes_trailing",
)


def _goal_clock(minute, added, period, extra_time):
    """Map a goal's (minute, added, period) to a monotonic match timeline minute.
    First-half stoppage is clamped to 45.0 so second-half starts cleanly at 45.0;
    second-half stoppage uses real added minutes (90 + added) unless extra time followed."""
    m = float(minute)
    a = float(added or 0)
    if period == "first_half":
        return min(45.0, m)
    if period == "second_half":
        if extra_time:
            return min(90.0, m)
        return 90.0 + a + max(0.0, m - 90.0) if m >= 90.0 else m
    if period == "extra_time":
        return m + a
    # Legacy rows without period: clamp 45+x at 45, treat 90+x as real added minutes.
    if m == 45.0 and a > 0:
        return 45.0
    return m + a


def _match_states(home, away, final, goals, *, extra_time=False):
    """Per-team game states of one match, or None when the goal events do not reach `final`.
    `goals`: [(minute, added, team_id, period)] reconstructed cumulatively from team_id so both
    Opta (NULL score_home/score_away) and PitchAPI matches are handled identically."""
    if not goals and final != (0, 0):
        return None
    if len(goals) != final[0] + final[1]:
        return None
    went_et = bool(extra_time) or any(
        period == "extra_time" or (period is None and minute > 90)
        for minute, _, _, period in goals
    )
    timeline = []
    sh = sa = 0
    for minute, added, team_id, period in goals:
        if team_id == home:
            sh += 1
        elif team_id == away:
            sa += 1
        else:
            return None
        timeline.append((_goal_clock(minute, added, period, went_et), sh, sa))
    if (sh, sa) != final:
        return None
    base_end = 120.0 if went_et else 93.0
    end = max([base_end] + [t + 1.0 for t, _, _ in timeline if t >= base_end] + ([timeline[-1][0]] if timeline else []))
    out = {}
    for team, sign in ((home, 1), (away, -1)):
        diff, last, led, trailed = 0, 0.0, False, False
        spans = {"lead": 0.0, "level": 0.0, "behind": 0.0}
        for clock, score_home, score_away in timeline:
            step = max(0.0, clock - last)
            spans["lead" if diff > 0 else "behind" if diff < 0 else "level"] += step
            last = max(last, clock)
            diff = sign * (score_home - score_away)
            led |= diff > 0
            trailed |= diff < 0
        spans["lead" if diff > 0 else "behind" if diff < 0 else "level"] += max(0.0, end - last)
        gf, ga = (final[0], final[1]) if sign == 1 else (final[1], final[0])
        outcome = "win" if gf > ga else "draw" if gf == ga else "loss"
        first = None
        if timeline:
            first = "for" if sign * (timeline[0][1] - timeline[0][2]) > 0 else "against"
        out[team] = dict(outcome=outcome, first=first, led=led, trailed=trailed, spans=spans)
    return out


def refresh_game_states(conn, cs, sid, teams=None):
    rows = conn.execute(
        GAME_STATE_GOALS_SQL, {"cs": cs, "sid": sid, "all": teams is None, "teams": list(teams or [])}
    ).fetchall()
    matches = {}
    for mid, home, away, hs, as_, has_et, minute, added, team_id, period in rows:
        entry = matches.setdefault(mid, {"home": home, "away": away, "final": (hs, as_), "has_et": bool(has_et), "goals": []})
        if minute is not None:
            entry["goals"].append((minute, added or 0, team_id, period))
    totals = {}
    for entry in matches.values():
        states = _match_states(entry["home"], entry["away"], entry["final"], entry["goals"], extra_time=entry["has_et"])
        if states is None:
            continue
        for team, s in states.items():
            if teams is not None and team not in teams:
                continue
            t = totals.setdefault(team, dict.fromkeys(STATE_COLUMNS, 0))
            points = POINTS[s["outcome"]]
            t["matches"] += 1
            if s["first"] is None:
                t["goalless"] += 1
            else:
                bucket = "scored_first" if s["first"] == "for" else "conceded_first"
                t[bucket] += 1
                t[bucket + "_points"] += points
                t[bucket + {"win": "_won", "draw": "_drawn", "loss": "_lost"}[s["outcome"]]] += 1
            if s["trailed"] and points:
                t["points_from_behind"] += points
            if s["led"] and points < 3:
                t["points_dropped_from_lead"] += 3 - points
            t["minutes_leading"] += round(s["spans"]["lead"])
            t["minutes_level"] += round(s["spans"]["level"])
            t["minutes_trailing"] += round(s["spans"]["behind"])
    scope_teams = list(teams) if teams is not None else None
    conn.execute(
        "DELETE FROM agg.team_game_states WHERE competition_season_id=%s AND (%s OR team_id = ANY(%s::integer[]))",
        (cs, scope_teams is None, scope_teams or []),
    )
    for team, t in sorted(totals.items()):
        conn.execute(
            sql.SQL("INSERT INTO agg.team_game_states(team_id,competition_season_id,season_id,{}) VALUES (%s,%s,%s,{})").format(
                sql.SQL(",").join(map(sql.Identifier, STATE_COLUMNS)),
                sql.SQL(",").join(sql.Placeholder() for _ in STATE_COLUMNS),
            ),
            [team, cs, sid, *[t[c] for c in STATE_COLUMNS]],
        )


# Whole-edition rollups (performance_distribution, player_list) are debounced during rapid
# incremental match updates (PERF-WRK-4): flush once an edition has been quiet for
# ROLLUP_QUIET_SECONDS or has waited ROLLUP_MAX_AGE_SECONDS since its first dirty pass.
ROLLUP_QUIET_SECONDS = 30.0
ROLLUP_MAX_AGE_SECONDS = 120.0


def _refresh_competition_season_locked(conn, cs, sid, *, players=None, teams=None, defer_rollups=False):
    # Guard against runaway full-table regressions saturating RDS I/O for 10+ minutes.
    if getattr(getattr(conn, "info", None), "transaction_status", None) == pq.TransactionStatus.INTRANS:
        conn.execute("SET LOCAL statement_timeout = '120s'")
    full = players is None and teams is None
    pairs = sorted(players or [])
    player_args = {
        "cs": cs, "sid": sid, "all": players is None,
        "players": [p for p, _ in pairs], "teams": [t for _, t in pairs],
    }
    team_args = {"cs": cs, "sid": sid, "all": teams is None, "teams": sorted(teams or [])}
    if full or pairs:
        # The blanks that are zeros (068): the edition's matches first, the sums read them.
        # In incremental mode, if edition-wide metric support flipped and mutated any previously
        # existing match_zeros row, expand PLAYER_SQL to all players in the edition (while still
        # skipping STANDINGS_SQL).
        prev_zeros = (
            conn.execute(
                "SELECT match_id, md5(z::text) FROM agg.match_zeros z WHERE z.competition_season_id = %s AND z.season_id = %s",
                (cs, sid),
            ).fetchall()
            if (not full and pairs)
            else None
        )
        zeros_changed = conn.execute("SELECT agg.refresh_match_zeros(%s)", (cs,)).fetchone()[0]
        if prev_zeros and zeros_changed:
            after_zeros = dict(
                conn.execute(
                    "SELECT match_id, md5(z::text) FROM agg.match_zeros z WHERE z.competition_season_id = %s AND z.season_id = %s",
                    (cs, sid),
                ).fetchall()
            )
            if any(after_zeros.get(mid) != h for mid, h in prev_zeros):
                player_args["all"] = True
        conn.execute(PLAYER_SQL, player_args)
        conn.execute(PLAYER_STALE_SQL, player_args)
    if full or teams:
        conn.execute(TEAM_SQL, team_args)
        conn.execute(TEAM_STALE_SQL, team_args)
    if full:
        conn.execute(STANDINGS_SQL, {"cs": cs})
        conn.execute(STANDINGS_STALE_SQL, {"cs": cs})
    if full or teams:
        refresh_game_states(conn, cs, sid, None if teams is None else set(teams))
        preview_insights.refresh_competition_season(conn, cs, sid, teams=None if teams is None else set(teams))
    if (full or pairs) and not defer_rollups:
        # The peers of a performance (055): the edition's histogram follows its statistics.
        conn.execute("SELECT agg.refresh_performance_distribution(%s)", (cs,))
        # The player list (060): the edition's rows per player follow its appearances.
        conn.execute("SELECT agg.refresh_player_list(%s)", (cs,))


def refresh_competition_season(conn, cs, *, players=None, teams=None, _locked=False, defer_rollups=False):
    """Recompute one competition-season; players/teams None means every one of them."""
    sid = conn.execute(
        "SELECT season_id FROM core.competition_seasons WHERE id=%s", (cs,)
    ).fetchone()[0]
    if _locked:
        _refresh_competition_season_locked(conn, cs, sid, players=players, teams=teams, defer_rollups=defer_rollups)
        return
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(92002, %s)", (cs,))
        _refresh_competition_season_locked(conn, cs, sid, players=players, teams=teams, defer_rollups=defer_rollups)


def flush_deferred_rollups(
    conn,
    deferred_rollups=None,
    *,
    now=None,
    force=False,
    quiet_seconds=ROLLUP_QUIET_SECONDS,
    max_age_seconds=ROLLUP_MAX_AGE_SECONDS,
):
    """Flush debounced whole-edition rollups once quiet or max-age windows elapse (or force=True).

    Reads both the process-local tracker and the durable ops.deferred_edition_rollups table so
    pending rollups survive OOM/SIGKILL restarts, and advances ops.resource_versions for each
    flushed competition_season atomically so conditional profile reads never serve stale 304s.
    """
    ts = time.monotonic() if now is None else now
    due = set()
    if deferred_rollups:
        for cs, stamp in deferred_rollups.items():
            first_seen, last_seen = stamp if isinstance(stamp, tuple) else (stamp, stamp)
            if force or (ts - last_seen) >= quiet_seconds or (ts - first_seen) >= max_age_seconds:
                due.add(cs)
    if conn.execute("SELECT to_regclass('ops.deferred_edition_rollups')").fetchone()[0]:
        for (cs,) in conn.execute(
            """SELECT competition_season_id FROM ops.deferred_edition_rollups
               WHERE %s
                  OR last_queued_at <= now() - make_interval(secs => %s)
                  OR first_queued_at <= now() - make_interval(secs => %s)
               ORDER BY competition_season_id""",
            (bool(force), float(quiet_seconds), float(max_age_seconds)),
        ).fetchall():
            due.add(cs)
    if not due:
        return 0
    flushed = 0
    for cs in sorted(due):
        with conn.transaction():
            if force:
                conn.execute("SELECT pg_advisory_xact_lock(92002, %s)", (cs,))
            elif not conn.execute("SELECT pg_try_advisory_xact_lock(92002, %s)", (cs,)).fetchone()[0]:
                continue
            conn.execute("SELECT agg.refresh_performance_distribution(%s)", (cs,))
            conn.execute("SELECT agg.refresh_player_list(%s)", (cs,))
            conn.execute(
                """INSERT INTO ops.resource_versions(resource_kind,resource_id,published_at)
                   VALUES('competition_season',%s,now()) ON CONFLICT(resource_kind,resource_id)
                   DO UPDATE SET version=ops.resource_versions.version+1,published_at=now(),updated_at=now()""",
                (cs,),
            )
            conn.execute("DELETE FROM ops.deferred_edition_rollups WHERE competition_season_id = %s", (cs,))
        if deferred_rollups is not None:
            deferred_rollups.pop(cs, None)
        flushed += 1
    return flushed


def process_dirty(conn, *, limit=500, deferred_rollups=None, now=None):
    """Drain ops.dirty_scopes; returns the number of scopes processed.

    Uses non-blocking pg_try_advisory_xact_lock(92002, cs) per edition so two concurrent
    workers never serialize and recompute the same edition back-to-back while never blocking
    Store._dirty() writes on ops.dirty_scopes (#159). When `deferred_rollups` dict is passed,
    incremental player passes defer whole-edition rollups to `flush_deferred_rollups()` (PERF-WRK-4).
    """
    claimed = conn.execute(
        """SELECT id, scope_kind, player_id, team_id, competition_season_id, revision
           FROM ops.dirty_scopes WHERE scope_kind IN ('player_season','team_season','competition_season')
           ORDER BY queued_at, id LIMIT %s""",
        (limit,),
    ).fetchall()
    by_edition = {}
    for row in claimed:
        _, kind, player, team, cs, _ = row
        work = by_edition.setdefault(cs, {"players": set(), "teams": set(), "full": False, "rows": []})
        work["rows"].append(row)
        if kind == "competition_season":
            work["full"] = True
        elif kind == "player_season":
            work["players"].add((player, team))
        else:
            work["teams"].add(team)
    processed = 0
    for cs, work in sorted(by_edition.items()):
        defer = deferred_rollups is not None and not work["full"] and bool(work["players"])
        with conn.transaction():
            if not conn.execute("SELECT pg_try_advisory_xact_lock(92002, %s)", (cs,)).fetchone()[0]:
                continue
            if work["full"]:
                refresh_competition_season(conn, cs, _locked=True, defer_rollups=False)
                conn.execute("DELETE FROM ops.deferred_edition_rollups WHERE competition_season_id = %s", (cs,))
            else:
                refresh_competition_season(
                    conn,
                    cs,
                    players=work["players"],
                    teams=work["teams"] | {t for _, t in work["players"]},
                    _locked=True,
                    defer_rollups=defer,
                )
                if defer:
                    # Persist deferred edition marker transactionally BEFORE deleting ops.dirty_scopes (PERF-WRK-4).
                    conn.execute(
                        """INSERT INTO ops.deferred_edition_rollups(competition_season_id, first_queued_at, last_queued_at)
                           VALUES (%s, now(), now())
                           ON CONFLICT (competition_season_id) DO UPDATE SET last_queued_at = now()""",
                        (cs,),
                    )
            # In the collector's order of marking (store.dirty_scope_order), never oldest first.
            for ident, kind, player, team, _, revision in sorted(
                work["rows"], key=lambda row: dirty_scope_order(row[1], row[2], row[3])
            ):
                # Cleared only if no newer correction arrived meanwhile.
                conn.execute(
                    "DELETE FROM ops.dirty_scopes WHERE id=%s AND revision=%s", (ident, revision)
                )
            # The edition's cohorts (its league, Europe) are recalculated next, debounced.
            from .models import mark_cohorts

            mark_cohorts(conn, cs)
            published = {("competition_season", cs)} | {("team", t) for t in work["teams"]} | {
                ("player", p) for p, _ in work["players"]
            }
            for kind, ident in sorted(published):
                conn.execute(
                    """INSERT INTO ops.resource_versions(resource_kind,resource_id,published_at)
                       VALUES(%s,%s,now()) ON CONFLICT(resource_kind,resource_id)
                       DO UPDATE SET version=ops.resource_versions.version+1,published_at=now(),updated_at=now()""",
                    (kind, ident),
                )
            processed += len(work["rows"])
        if deferred_rollups is not None:
            if defer:
                ts = time.monotonic() if now is None else now
                prev = deferred_rollups.get(cs)
                first_seen = prev[0] if isinstance(prev, tuple) else (prev if prev is not None else ts)
                deferred_rollups[cs] = (first_seen, ts)
            elif work["full"]:
                deferred_rollups.pop(cs, None)
    return processed
