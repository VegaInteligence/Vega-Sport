"""The source's action values of a player's league season, set among his role.

The source sends, for each player of a match, sums that value his actions rather than
count them: "vaep" and "pv", each with an offensive and a defensive part, and "xt"
(docs/METHODE_CLASSEMENT_BALLON_D_OR.md § 10 gives the principle of such values). The
base keeps the sums as they come: nothing here computes them, and the base holds no
action to check them against.

A player's reading is that of his league: each sum per 90 minutes over the league he
played the most in the season, and its place among the players of his role in that
league. A league is a competition the ranking gives a level to (agg.league_levels: the
domestic competition a club plays the most), so a cup or an international competition is
none. The values are not corrected for a league's level, which is why a player is set
among his own league only. Goalkeepers have no reading.

The ranking does not read these values (docs/calculs/05-joueurs/11-valeur-des-actions.md
gives the measures behind that choice and behind the goalkeepers' exclusion).
"""

# v3: Empirical Bayes shrinkage on per-90 action values + native Opta xMetrics table (separately labelled).
MODEL_VERSION = "actions-v3"
MIN_MINUTES = 450  # of a league, measured; the site's lowest threshold for a rate per 90
MIN_PEERS = 20  # players of a role in a league below which nobody is placed among them
EXCLUDED_ROLES = ("goalkeeper",)
EB_PRIOR_MINUTES = 900.0
OPTA_SOURCE_LABEL = "opta_xmetrics"
OPTA_XMETRICS = ("chain_xg", "xpass_overperformance", "placement_added", "aerial_woe", "takeon_woe", "tackle_poss_woe")


def eb_shrink(sum_val, minutes, prior_mean, prior_minutes=EB_PRIOR_MINUTES):
    """Empirical Bayes per-90 shrinkage pulling small-sample rates toward the role prior mean."""
    m = float(minutes or 0.0)
    if m <= 0.0:
        return float(prior_mean)
    return 90.0 * (float(sum_val) + float(prior_mean) * (float(prior_minutes) / 90.0)) / (m + float(prior_minutes))

# The values kept, each with the season statistic it is read from (agg.player_season_stats).
VALUES = {
    "vaep": "adv_vaep_total", "vaep_offensive": "adv_vaep_offensive", "vaep_defensive": "adv_vaep_defensive",
    "pv": "adv_pv_total", "pv_offensive": "adv_pv_offensive", "pv_defensive": "adv_pv_defensive",
    "xt": "adv_xt_total",
}
PLACED = ("vaep", "pv", "xt")  # the totals: a part is read beside its total, not ranked

_SUMS = ", ".join(f"sum(s.{column}_sum)::float8 AS {name}_sum, sum(s.{column}_min)::float8 AS {name}_min" for name, column in VALUES.items())
_MEASURED = " AND ".join(f"sum(s.adv_{name}_total_min) >= %(minutes)s" for name in PLACED)
_RATES = ", ".join(
    f"90.0 * (m.{name}_sum + coalesce(90.0 * sum(m.{name}_sum) OVER (PARTITION BY m.competition_id, m.role) "
    f"/ nullif(sum(m.{name}_min) OVER (PARTITION BY m.competition_id, m.role), 0), 0.0) * (%(prior_minutes)s::float8 / 90.0)) "
    f"/ nullif(m.{name}_min + %(prior_minutes)s::float8, 0) AS {name}"
    for name in VALUES
)
# Rank 1 is the highest value; the percentile is the mean rank (below + half the equals) / peers.
_PLACES = ", ".join(
    f"""CASE WHEN r.peers >= %(peers)s THEN rank() OVER (w ORDER BY r.{name} DESC) END AS {name}_rank,
    CASE WHEN r.peers >= %(peers)s THEN
      (rank() OVER (w ORDER BY r.{name}) - 1 + 0.5 * count(*) OVER (PARTITION BY r.competition_id, r.role, r.{name})) * 100.0 / r.peers
    END AS {name}_percentile"""
    for name in PLACED
)
COLUMNS = ("season_id", "player_id", "competition_id", "role", "minutes", *VALUES, "peers",
           *(f"{name}_{what}" for name in PLACED for what in ("rank", "percentile")))

# A season's readings: one row per outfield player with MIN_MINUTES measured in a league.
SELECT = f"""
WITH league AS (
  SELECT s.player_id, cs.competition_id, {_SUMS}
  FROM agg.player_season_stats s
  JOIN core.competition_seasons cs ON cs.id = s.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
  JOIN agg.league_levels ll ON ll.competition_id = cs.competition_id
  WHERE s.season_id = %(season)s
  GROUP BY s.player_id, cs.competition_id
  HAVING {_MEASURED}),
main AS (
  SELECT DISTINCT ON (l.player_id) l.*, p.role
  FROM league l
  JOIN agg.player_power p ON p.season_id = %(season)s AND p.player_id = l.player_id AND p.role <> ALL(%(excluded)s)
  ORDER BY l.player_id, l.vaep_min DESC, l.competition_id),
rated AS (
  SELECT m.player_id, m.competition_id, m.role, m.vaep_min AS minutes, {_RATES},
    count(*) OVER (PARTITION BY m.competition_id, m.role) AS peers
  FROM main m)
SELECT %(season)s::smallint, r.player_id, r.competition_id, r.role, r.minutes::integer, {", ".join(f"r.{name}" for name in VALUES)}, r.peers::integer,
  {_PLACES}
FROM rated r
WINDOW w AS (PARTITION BY r.competition_id, r.role)
"""


def parameters(season):
    return {"season": season, "minutes": MIN_MINUTES, "peers": MIN_PEERS, "excluded": list(EXCLUDED_ROLES), "prior_minutes": EB_PRIOR_MINUTES}


def refresh(conn, season):
    """Read the season's action values (after its ranking, which gives each player's role)
    and refresh native Opta xMetrics (agg.player_opta_xmetrics); returns (players read, players placed)."""
    with conn.transaction():
        conn.execute("DELETE FROM agg.player_action_values WHERE season_id = %s", (season,))
        players = conn.execute(f"INSERT INTO agg.player_action_values({', '.join(COLUMNS)}) {SELECT}", parameters(season)).rowcount
        placed = conn.execute(
            "SELECT count(*) FROM agg.player_action_values WHERE season_id = %s AND vaep_percentile IS NOT NULL", (season,)
        ).fetchone()[0]
        conn.execute(
            """INSERT INTO agg.action_value_runs(season_id, version, players, placed) VALUES (%s, %s, %s, %s)
               ON CONFLICT (season_id) DO UPDATE SET version = EXCLUDED.version, computed_at = now(),
                 players = EXCLUDED.players, placed = EXCLUDED.placed""",
            (season, MODEL_VERSION, players, placed),
        )
    refresh_opta_xmetrics(conn, season)
    return players, placed


def refresh_opta_xmetrics(conn, season):
    """Populate agg.player_opta_xmetrics with empirical-Bayes-regularized Opta native xMetrics,
    explicitly labelled `source = 'opta_xmetrics'` (never blended with PitchAPI VAEP/PV/xT)."""
    rows = conn.execute(
        """SELECT x.player_id, cs.competition_id, p.role,
             sum(coalesce(x.minutes, 0))::float8 AS minutes,
             sum(coalesce(x.chain_xg, 0))::float8,
             sum(coalesce(x.xpass_overperformance, 0))::float8,
             sum(coalesce(x.placement_added, 0))::float8,
             sum(coalesce(x.aerial_woe, 0))::float8,
             sum(coalesce(x.takeon_woe, 0))::float8,
             sum(coalesce(x.tackle_poss_woe, 0))::float8
           FROM core.opta_player_xmetrics x
           JOIN core.matches m ON m.id = x.match_id AND m.season_id = x.season_id AND m.status = 'finished'
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
           LEFT JOIN agg.player_power p ON p.season_id = x.season_id AND p.player_id = x.player_id
           WHERE x.season_id = %s
           GROUP BY x.player_id, cs.competition_id, p.role
           HAVING sum(coalesce(x.minutes, 0)) >= %s""",
        (season, MIN_MINUTES),
    ).fetchall()
    # Keep each player's main competition (most minutes) and compute role-level prior means
    best = {}
    for row in rows:
        pid, comp_id, role, mins = row[0], row[1], row[2], float(row[3])
        if pid not in best or mins > best[pid][3]:
            best[pid] = row
    role_totals = {}
    for row in best.values():
        role = row[2] or "unknown"
        acc = role_totals.setdefault(role, [0.0] * 7)
        acc[0] += float(row[3])
        for i in range(6):
            acc[i + 1] += float(row[4 + i])
    priors = {
        role: [90.0 * acc[i + 1] / acc[0] if acc[0] > 0 else 0.0 for i in range(6)]
        for role, acc in role_totals.items()
    }
    with conn.transaction():
        conn.execute("DELETE FROM agg.player_opta_xmetrics WHERE season_id = %s", (season,))
        for pid, comp_id, role, mins, *vals in sorted(best.values()):
            pr = priors.get(role or "unknown", [0.0] * 6)
            shrunk = [eb_shrink(v, mins, pr[i]) for i, v in enumerate(vals)]
            conn.execute(
                """INSERT INTO agg.player_opta_xmetrics(
                     season_id, player_id, competition_id, role, minutes, source,
                     chain_xg_p90, xpass_overperf_p90, placement_added_p90,
                     aerial_woe_p90, takeon_woe_p90, tackle_poss_woe_p90, version)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (season, pid, comp_id, role, int(round(mins)), OPTA_SOURCE_LABEL, *shrunk, MODEL_VERSION),
            )
    return len(best)


def pending(conn):
    """The seasons with a published player ranking and no reading of the present version,
    the most recent first: a reading is one statement, so such a season gets it without
    waiting for a whole pass of its models."""
    return [
        season
        for (season,) in conn.execute(
            """SELECT DISTINCT r.season_id FROM agg.power_runs r
               WHERE r.kind = 'players' AND r.status = 'published' AND r.season_id IS NOT NULL
                 AND NOT EXISTS (SELECT 1 FROM agg.action_value_runs a WHERE a.season_id = r.season_id AND a.version = %s)
               ORDER BY 1 DESC""",
            (MODEL_VERSION,),
        ).fetchall()
    ]
