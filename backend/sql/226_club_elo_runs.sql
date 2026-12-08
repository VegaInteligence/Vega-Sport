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
GRANT SELECT ON agg.club_elo_runs TO vega_read;
