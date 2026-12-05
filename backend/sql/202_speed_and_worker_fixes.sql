-- GH #394 / VI-207: Top RDS DB-load index and missing vega_calc daily_steps grant (SP-1).
--
-- 1. matches_revision_idx ON core.matches (revision DESC): eliminates full sequential scans on
--    SELECT coalesce(max(revision), 0) FROM core.matches (models.py:162, power.py:2333 — #1 DB
--    load query in RDS Performance Insights). Deliberately NOT marked `-- vega:online` because
--    CREATE INDEX on core.matches acquires a SHARE lock.
-- 2. GRANT SELECT, INSERT, UPDATE, DELETE ON ops.daily_steps TO vega_calc: fixes silent
--    "ERROR: permission denied for table daily_steps" failures in daily calc runs (residual #164).
SET LOCAL lock_timeout = '3s';

CREATE INDEX IF NOT EXISTS matches_revision_idx
  ON core.matches (revision DESC);

GRANT SELECT, INSERT, UPDATE, DELETE ON ops.daily_steps TO vega_calc;
