-- Vague 2 Worker & BDD optimisations (GH #160, #162, #164, #169; 29 Nov 2026).
--
-- 1. ops.daily_steps (#164): persist daily/periodic worker step watermarks & failure retry_at across restarts.
-- 2. ops.rate_bucket + ops.acquire_rate_slot / ops.slow_rate_bucket (#162): shared cross-process PitchAPI pacing
--    and synchronized 429 cooldown across worker, backfill, and rolling deploy overlaps.
-- 3. ops.ensure_fetch_log_partition (#169 B2): move advisory lock class from 92002 (colliding with calculator
--    edition locks) to dedicated class 92006.
-- 4. agg.level_runs.prev_digest + agg.level_cells_digest(smallint, text) (#160): content-digest staleness check
--    in level.stale() so recomputing S-1 with identical cells never cascades into S, S+1, ...
SET LOCAL lock_timeout = '3s';

-- 1. Persisted daily step state (#164) --------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ops.daily_steps (
  step text PRIMARY KEY,
  last_success_on date,
  last_success_at timestamptz,
  retry_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT, UPDATE, DELETE ON ops.daily_steps TO vega_collect;

-- 2. Shared PitchAPI rate bucket (#162) -------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ops.rate_bucket (
  bucket text PRIMARY KEY,
  next_at timestamptz NOT NULL DEFAULT now(),
  interval_ms integer NOT NULL DEFAULT 500 CHECK (interval_ms >= 50),
  slowed_until timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT, UPDATE ON ops.rate_bucket TO vega_collect;

CREATE OR REPLACE FUNCTION ops.acquire_rate_slot(
  p_bucket text,
  p_interval_ms integer,
  p_now timestamptz DEFAULT clock_timestamp()
)
RETURNS double precision
LANGUAGE plpgsql
AS $$
DECLARE
  v_next_at timestamptz;
  v_interval_ms integer;
  v_slowed_until timestamptz;
  v_eff_ms integer;
  v_slot timestamptz;
BEGIN
  IF p_interval_ms < 50 THEN
    RAISE EXCEPTION 'interval_ms must be >= 50';
  END IF;
  INSERT INTO ops.rate_bucket(bucket, next_at, interval_ms, updated_at)
  VALUES (p_bucket, p_now, p_interval_ms, p_now)
  ON CONFLICT (bucket) DO NOTHING;

  SELECT next_at, interval_ms, slowed_until
    INTO v_next_at, v_interval_ms, v_slowed_until
    FROM ops.rate_bucket
   WHERE bucket = p_bucket
     FOR UPDATE;

  IF v_slowed_until IS NOT NULL AND v_slowed_until > p_now THEN
    v_eff_ms := GREATEST(p_interval_ms, v_interval_ms);
  ELSE
    v_eff_ms := p_interval_ms;
    v_slowed_until := NULL;
  END IF;

  v_slot := GREATEST(p_now, v_next_at);

  UPDATE ops.rate_bucket
     SET next_at = v_slot + make_interval(secs => v_eff_ms / 1000.0),
         interval_ms = v_eff_ms,
         slowed_until = v_slowed_until,
         updated_at = p_now
   WHERE bucket = p_bucket;

  RETURN GREATEST(0.0, EXTRACT(EPOCH FROM (v_slot - p_now)));
END $$;

CREATE OR REPLACE FUNCTION ops.slow_rate_bucket(
  p_bucket text,
  p_interval_ms integer,
  p_for_seconds integer,
  p_now timestamptz DEFAULT clock_timestamp()
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
  v_until timestamptz := p_now + make_interval(secs => GREATEST(1, p_for_seconds));
BEGIN
  IF p_interval_ms < 50 THEN
    RAISE EXCEPTION 'interval_ms must be >= 50';
  END IF;
  INSERT INTO ops.rate_bucket(bucket, next_at, interval_ms, slowed_until, updated_at)
  VALUES (p_bucket, p_now, p_interval_ms, v_until, p_now)
  ON CONFLICT (bucket) DO UPDATE
    SET interval_ms = GREATEST(ops.rate_bucket.interval_ms, EXCLUDED.interval_ms),
        slowed_until = GREATEST(COALESCE(ops.rate_bucket.slowed_until, EXCLUDED.slowed_until), EXCLUDED.slowed_until),
        updated_at = p_now;
END $$;

REVOKE ALL ON FUNCTION ops.acquire_rate_slot(text, integer, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION ops.slow_rate_bucket(text, integer, integer, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.acquire_rate_slot(text, integer, timestamptz) TO vega_collect;
GRANT EXECUTE ON FUNCTION ops.slow_rate_bucket(text, integer, integer, timestamptz) TO vega_collect;

-- 3. Dedicated advisory lock class 92006 for fetch_log partition creation (#169 B2) -----------------------------------
CREATE OR REPLACE FUNCTION ops.ensure_fetch_log_partition(at timestamptz)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
  first date := date_trunc('month', at AT TIME ZONE 'UTC')::date;
BEGIN
  PERFORM pg_advisory_xact_lock(92006, extract(year FROM first)::integer * 100 + extract(month FROM first)::integer);
  EXECUTE format('CREATE TABLE IF NOT EXISTS ops.%I PARTITION OF ops.fetch_log FOR VALUES FROM (%L) TO (%L)',
                 'fetch_log_' || to_char(first, 'YYYYMM'), first, (first + interval '1 month')::date);
END $$;

REVOKE ALL ON FUNCTION ops.ensure_fetch_log_partition(timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.ensure_fetch_log_partition(timestamptz) TO vega_collect;

-- 4. Content-digest staleness guard for agg.level_runs (#160) ---------------------------------------------------------
ALTER TABLE agg.level_runs ADD COLUMN IF NOT EXISTS prev_digest text;

CREATE OR REPLACE FUNCTION agg.level_cells_digest(
  p_season_id smallint,
  p_version text DEFAULT 'score-vega-v9.1'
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
          round(c.goals_prevented::numeric, 6)
        ),
        E'\n' ORDER BY c.player_id, c.position, c.team_id
      )
    ),
    ''
  )
  FROM agg.player_level_cells c
  JOIN agg.level_runs r
    ON r.id = c.run_id
   AND r.status = 'published'
   AND r.version = p_version
  WHERE c.season_id = p_season_id;
$$;

REVOKE ALL ON FUNCTION agg.level_cells_digest(smallint, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agg.level_cells_digest(smallint, text) TO vega_calc, vega_collect;
