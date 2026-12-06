"""Players the ranking does not rank yet, already playing like its regulars (breakout-v3).

Migrates from club-confounded `agg.player_power.rate` to Score Vega v10 `agg.player_level.own`
(with explicit fallback to `agg.player_power.rate` only when no published level run exists),
resolves unified birth dates `coalesce(core.players.birth_date, linked.birth_date)` across
Wikidata, Transfermarkt, and Opta, separates men's and women's cohorts by `universe`, and
stores the normal-conjugate posterior exceedance probability `P(true_own >= threshold)`
alongside the posterior mean and percentile.
"""

from math import erfc, sqrt

MODEL_VERSION = "breakout-v3"
MIN_MINUTES = 270
TOP_SHARE = 0.8
MIN_REGULARS = 30  # regulars of a role+universe below which nobody is placed among them
MAX_AGE = 23
POSTERIOR_NOISE_MINUTES = 450.0  # effective observation noise minutes for posterior SD
POSTERIOR_PRIOR_SD = 6.0  # prior SD on v10 own scale


def exceedance_probability(observed_own, minutes, threshold, *, noise_minutes=POSTERIOR_NOISE_MINUTES, prior_sd=POSTERIOR_PRIOR_SD):
    """Posterior probability P(true_own >= threshold | observed_own, minutes) under a
    normal-conjugate model whose posterior variance shrinks as `noise_minutes / (minutes + noise_minutes)`."""
    if observed_own is None or threshold is None or minutes is None or minutes < 0:
        return None
    post_sd = prior_sd * sqrt(noise_minutes / (float(minutes) + noise_minutes))
    if post_sd <= 1e-12:
        return 1.0 if observed_own >= threshold else 0.0
    z = (float(threshold) - float(observed_own)) / (sqrt(2.0) * post_sd)
    return max(0.0, min(1.0, 0.5 * erfc(z)))


_SOURCE_CTE = """
v10_roles AS (
  SELECT universe, position AS role
  FROM agg.player_level
  WHERE season_id = %(season)s AND eligible AND linked AND own IS NOT NULL
  GROUP BY universe, position
  HAVING count(*) >= %(regulars)s
),
pool AS (
  SELECT lv.player_id, lv.position AS role, lv.team_id, lv.universe, lv.eligible, lv.linked,
    lv.minutes, lv.own::float8 AS rate
  FROM agg.player_level lv
  JOIN v10_roles vr ON vr.universe = lv.universe AND vr.role = lv.position
  WHERE lv.season_id = %(season)s AND lv.own IS NOT NULL
  UNION ALL
  SELECT p.player_id, p.role, p.team_id, coalesce(p.universe, 'men') AS universe, p.eligible, p.linked,
    p.minutes, p.rate::float8 AS rate
  FROM agg.player_power p
  WHERE p.season_id = %(season)s AND p.rate IS NOT NULL
    AND NOT EXISTS (
      SELECT 1 FROM v10_roles vr
      WHERE vr.universe = coalesce(p.universe, 'men') AND vr.role = p.role
    )
    AND NOT EXISTS (
      SELECT 1 FROM agg.player_level lv2
      JOIN v10_roles vr2 ON vr2.universe = lv2.universe AND vr2.role = lv2.position
      WHERE lv2.season_id = %(season)s AND lv2.player_id = p.player_id AND lv2.own IS NOT NULL
    )
),
linked_dob AS (
  SELECT DISTINCT ON (i.entity_id) i.entity_id AS player_id, pp.birth_date
  FROM core.provider_ids i
  JOIN core.provider_players pp ON pp.provider = i.provider AND pp.provider_key = i.provider_key
  WHERE i.entity_type = 'player' AND i.is_current
    AND i.provider IN ('transfermarkt', 'opta')
    AND pp.birth_date IS NOT NULL
    AND NOT EXISTS (
      SELECT 1 FROM ops.provider_links l
      WHERE l.entity_type = 'player' AND l.provider = i.provider
        AND l.provider_key = i.provider_key AND l.quarantined_at IS NOT NULL
    )
  ORDER BY i.entity_id, CASE i.provider WHEN 'transfermarkt' THEN 0 ELSE 1 END, i.provider_key
)
"""

_CANDIDATES = "p.eligible IS FALSE AND p.linked AND p.minutes >= %(minutes)s AND p.rate IS NOT NULL"

FLAG = f"""
WITH {_SOURCE_CTE},
regular AS (
  SELECT universe, role, rate FROM pool WHERE eligible AND linked AND rate IS NOT NULL),
cut AS (
  SELECT universe, role, percentile_cont(%(top)s) WITHIN GROUP (ORDER BY rate) AS threshold,
    count(*) AS regulars, greatest(stddev_pop(rate), 1e-6) AS role_sd
  FROM regular GROUP BY universe, role),
candidate AS (
  SELECT p.player_id, p.role, p.team_id, p.universe, p.minutes, p.rate, c.regulars, c.threshold, c.role_sd
  FROM pool p
  JOIN cut c ON c.universe = p.universe AND c.role = p.role AND c.regulars >= %(regulars)s
  JOIN core.players pl ON pl.id = p.player_id
  LEFT JOIN linked_dob linked ON linked.player_id = p.player_id
  WHERE {_CANDIDATES} AND p.rate >= c.threshold
    AND NOT EXISTS (SELECT 1 FROM agg.player_power e WHERE e.player_id = p.player_id AND e.season_id < %(season)s AND e.eligible)
    AND coalesce(pl.birth_date, linked.birth_date) > make_date(%(season)s - %(age)s, 8, 1)),
placed AS (
  SELECT c.*,
    (SELECT count(*) FILTER (WHERE r.rate < c.rate) * 100.0 / count(*)
     FROM regular r WHERE r.universe = c.universe AND r.role = c.role) AS percentile
  FROM candidate c)
SELECT player_id, role, team_id, universe, minutes, rate, percentile, regulars, threshold, role_sd
FROM placed
ORDER BY percentile DESC, rate DESC, player_id
"""

COUNT_CANDIDATES = f"""
WITH {_SOURCE_CTE}
SELECT count(*) FROM pool p WHERE {_CANDIDATES}
"""


def refresh(conn, season):
    """Flag the season's breakout players (after its ranking / level); returns (candidates, flagged)."""
    params = {"season": season, "minutes": MIN_MINUTES, "top": TOP_SHARE, "regulars": MIN_REGULARS, "age": MAX_AGE}
    rows = conn.execute(FLAG, params).fetchall()
    candidates = conn.execute(COUNT_CANDIDATES, params).fetchone()[0]
    with conn.transaction():
        conn.execute("DELETE FROM agg.player_breakouts WHERE season_id = %s", (season,))
        for rank, (player_id, role, team_id, universe, minutes, rate, percentile, regulars, threshold, role_sd) in enumerate(rows, 1):
            prob = exceedance_probability(rate, minutes, threshold, prior_sd=max(float(role_sd or 0.0), 1.0))
            conn.execute(
                """INSERT INTO agg.player_breakouts(season_id, player_id, role, team_id, minutes, rate, percentile, regulars, rank, universe, exceedance_prob)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (season, player_id, role, team_id, minutes, rate, percentile, regulars, rank, universe, prob),
            )
        conn.execute(
            """INSERT INTO agg.breakout_runs(season_id, version, candidates, flagged) VALUES (%s, %s, %s, %s)
               ON CONFLICT (season_id) DO UPDATE SET version = EXCLUDED.version, computed_at = now(),
                 candidates = EXCLUDED.candidates, flagged = EXCLUDED.flagged""",
            (season, MODEL_VERSION, candidates, len(rows)),
        )
    return candidates, len(rows)
