-- vega:online
-- Track Club Elo version & parameters per published agg.power_runs row without altering agg.power_runs
-- (preserves open_matchday_restore binary parity and guarantees atomic club-elo-v2 invalidation across
-- worker.elo_due and power.stale_rankings, 05-elo-clubs-et-selections.md §2.B).
SET LOCAL lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS agg.club_elo_runs (
  run_id integer PRIMARY KEY,
  version text NOT NULL,
  margin_lam real NOT NULL,
  margin_a real NOT NULL,
  margin_b real NOT NULL,
  pooled_home_prior real NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT, UPDATE, DELETE ON agg.club_elo_runs TO vega_calc;

-- Include prior-season player league_level / linked / universe in agg.level_cells_digest() so
-- historical league-context corrections invalidate dependent season+1 Score Vega runs cleanly.
CREATE OR REPLACE FUNCTION agg.level_cells_digest(
  p_season_id smallint,
  p_version text DEFAULT 'score-vega-v11'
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
          coalesce(c.components::text, ''),
          coalesce(round(p.league_level::numeric, 6)::text, ''),
          coalesce(p.linked::text, ''),
          coalesce(p.universe, '')
        ),
        E'\n' ORDER BY c.player_id, c.position, c.team_id
      )
    ),
    ''
  )
  FROM agg.player_level_cells c
  JOIN agg.level_runs r
    ON r.id = c.run_id AND r.status = 'published' AND r.version = p_version
  LEFT JOIN agg.player_level p
    ON p.run_id = r.id AND p.season_id = c.season_id AND p.player_id = c.player_id
  WHERE c.season_id = p_season_id;
$$;

REVOKE ALL ON FUNCTION agg.level_cells_digest(smallint, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agg.level_cells_digest(smallint, text) TO vega_calc, vega_collect;
