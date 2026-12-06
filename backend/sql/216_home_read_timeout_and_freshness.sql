-- Eliminate remaining /api/read/home 503 statement_timeout bottlenecks on top of 215_perf_read_api_hotpaths.sql:
-- Deliberately omits `-- vega:online` because CREATE INDEX on core.matches acquires a SHARE lock;
-- infra/aws/deploy.sh stops worker and backfill before running vega.migrate (same contract as 199, 201, 215).
--
-- 1. matches_finished_season_kickoff: covering partial expression index on core.matches matching
--    api.season_finished_matches.kickoff DESC so homeReadQuery / homeFavouritesQuery last_finished stops at the
--    first matching row in <1 ms instead of scanning every finished match of the season.
-- 2. api.home_forecast_log: zero-join projection of agg.match_forecast_log for liveForecastSql in home.mjs
--    (avoiding api.match_forecast_log's 5 inner joins per active match).
-- 3. Partition-pruned, UTC-day-indexed api.home_internationals(start_day, end_day): combines 215's provider_ids
--    LEFT JOINs (no per-row SECURITY DEFINER api.public_id) with cs.season_id pruning, m.season_id = e.season_id,
--    and matches_season_utc_day range pushdown (~2.1 s x 2 -> <5 ms per /api/read/home miss).
SET LOCAL lock_timeout = '3s';

CREATE INDEX IF NOT EXISTS matches_finished_season_kickoff
  ON core.matches (
    season_id,
    (coalesce(kickoff_at, (match_date + time '12:00') AT TIME ZONE 'UTC')) DESC,
    id
  )
  INCLUDE (competition_season_id)
  WHERE status = 'finished'
    AND home_score IS NOT NULL AND away_score IS NOT NULL
    AND home_score >= 0 AND away_score >= 0;

CREATE OR REPLACE VIEW api.home_forecast_log AS
SELECT l.match_id AS match_key,
  l.season_id,
  l.home_win::numeric::float8 AS home_win,
  l.draw::numeric::float8 AS draw,
  l.away_win::numeric::float8 AS away_win,
  l.home_goals::numeric::float8 AS home_goals,
  l.away_goals::numeric::float8 AS away_goals,
  l.computed_at
FROM agg.match_forecast_log l;

GRANT SELECT ON api.home_forecast_log TO vega_read;

CREATE OR REPLACE FUNCTION api.home_internationals(start_day date, end_day date)
RETURNS TABLE(match_id text, match_date date, tournament text, home_id text, home_name text, home_score integer,
  home_page boolean, away_id text, away_name text, away_score integer, away_page boolean)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH editions AS MATERIALIZED (
    SELECT cs.id, cs.season_id, cs.cup_name,
      split_part(cs.cup_key, ':', 2) AS competition,
      left(cs.cup_key, 11) = 'openligadb:' AS fast
    FROM core.competition_seasons cs
    WHERE (cs.cup_key LIKE 'nations-results:%' OR cs.cup_key LIKE 'openligadb:nations-league:%')
      AND (
        start_day < DATE '2021-01-01'
        OR cs.season_id BETWEEN (extract(year FROM start_day)::int - 2) AND (extract(year FROM end_day)::int + 1)
      )
  ), played AS MATERIALIZED (
    SELECT m.id, coalesce(m.match_date, (m.kickoff_at AT TIME ZONE 'Europe/Paris')::date) AS d,
      coalesce(h.merged_into, h.id) AS home, coalesce(a.merged_into, a.id) AS away, m.home_score, m.away_score,
      CASE WHEN e.competition = 'nations-league' THEN 'UEFA Nations League'
           WHEN e.competition = 'internationals' THEN r.name ELSE e.cup_name END AS tournament, e.fast
    FROM editions e
    JOIN core.matches m
      ON m.season_id = e.season_id
     AND m.competition_season_id = e.id
     AND coalesce(m.match_date, (m.kickoff_at AT TIME ZONE 'UTC')::date) BETWEEN start_day - 1 AND end_day + 1
    JOIN core.teams h ON h.id = m.home_team_id
    JOIN core.teams a ON a.id = m.away_team_id
    LEFT JOIN core.rounds r ON r.id = m.round_id
    WHERE m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
      AND coalesce(m.match_date, (m.kickoff_at AT TIME ZONE 'Europe/Paris')::date) BETWEEN start_day AND end_day
  ), once AS (
    SELECT DISTINCT ON (p.d, least(p.home, p.away), greatest(p.home, p.away)) p.*
    FROM played p ORDER BY p.d, least(p.home, p.away), greatest(p.home, p.away), p.fast DESC, p.id
  ), elo AS MATERIALIZED (
    SELECT o.*, eh.elo AS home_elo, ea.elo AS away_elo
    FROM once o
    LEFT JOIN LATERAL (SELECT x.elo_after::float8 AS elo FROM agg.team_elo x WHERE x.team_id = o.home
      ORDER BY x.kickoff_at DESC NULLS LAST LIMIT 1) eh ON true
    LEFT JOIN LATERAL (SELECT x.elo_after::float8 AS elo FROM agg.team_elo x WHERE x.team_id = o.away
      ORDER BY x.kickoff_at DESC NULLS LAST LIMIT 1) ea ON true
  ), strength AS (
    -- A side without an Elo (a nation the Elo never read) counts as the week's weakest rated side.
    SELECT e.*, (coalesce(e.home_elo, w.low) + coalesce(e.away_elo, w.low)) / 2 AS mean
    FROM elo e CROSS JOIN (SELECT min(least(home_elo, away_elo)) AS low FROM elo) w
  ), ranked AS (
    SELECT s.*, dense_rank() OVER (ORDER BY s.d DESC) AS day_number,
      row_number() OVER (PARTITION BY s.d ORDER BY s.mean DESC NULLS LAST, s.id) AS daily_number
    FROM strength s
  )
  SELECT coalesce(mk.provider_key, 'm_v' || lpad(k.id::text, 7, '0')), k.d, k.tournament,
    coalesce(hk.provider_key, 't_v' || lpad(k.home::text, 7, '0')), h.name, k.home_score::integer, coalesce(h.is_national, false),
    coalesce(ak.provider_key, 't_v' || lpad(k.away::text, 7, '0')), a.name, k.away_score::integer, coalesce(a.is_national, false)
  FROM ranked k
  JOIN core.teams h ON h.id = k.home
  JOIN core.teams a ON a.id = k.away
  LEFT JOIN core.provider_ids mk ON mk.entity_type = 'match' AND mk.provider = 'pitchapi' AND mk.entity_id = k.id AND mk.is_current
  LEFT JOIN core.provider_ids hk ON hk.entity_type = 'team' AND hk.provider = 'pitchapi' AND hk.entity_id = k.home AND hk.is_current
  LEFT JOIN core.provider_ids ak ON ak.entity_type = 'team' AND ak.provider = 'pitchapi' AND ak.entity_id = k.away AND ak.is_current
  WHERE k.day_number <= 4 AND k.daily_number <= 8
  ORDER BY k.d DESC, k.daily_number
$$;

REVOKE ALL ON FUNCTION api.home_internationals(date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.home_internationals(date, date) TO vega_read;

SELECT ops.track_data_changes();
