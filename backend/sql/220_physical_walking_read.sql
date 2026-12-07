-- vega:online
-- Expose walking_m (added to core.player_match_stats in 074_source_fields.sql) on the player
-- physical tracking read functions (117_real_profile_blocks.sql). Adding a trailing column to
-- RETURNS TABLE preserves backwards compatibility with callers selecting explicit columns or
-- row_to_json().
SET LOCAL lock_timeout = '3s';

DROP FUNCTION api.player_physical_matches(smallint, integer);
CREATE FUNCTION api.player_physical_matches(season_key smallint, player_key integer)
RETURNS TABLE(match_id integer, competition_id integer, competition_name text, match_date date, opponent_name text, role text,
  minutes integer, distance_m float8, running_m float8, sprinting_m float8, sprints integer, top_speed_kmh float8,
  walking_m float8)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  SELECT s.match_id, cs.competition_id, co.name, m.match_date, o.name, pp.role,
    s.minutes_played::integer, s.distance_m::float8, s.running_m::float8, s.sprinting_m::float8, s.sprints::integer,
    CASE WHEN s.top_speed_kmh <= 38 AND s.minutes_played >= 20 THEN s.top_speed_kmh::float8 END,
    s.walking_m::float8
  FROM core.player_match_stats s
  JOIN core.matches m ON m.season_id = s.season_id AND m.id = s.match_id AND m.status = 'finished'
  JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
  JOIN core.competitions co ON co.id = cs.competition_id
  LEFT JOIN core.teams o ON o.id = CASE WHEN m.home_team_id = s.team_id THEN m.away_team_id ELSE m.home_team_id END
  LEFT JOIN agg.player_power pp ON pp.season_id = s.season_id AND pp.player_id = s.player_id
  WHERE s.season_id = season_key AND s.player_id = player_key AND s.distance_m IS NOT NULL AND s.minutes_played > 0
$$;

DROP FUNCTION api.competition_physical_peers(smallint, integer);
CREATE FUNCTION api.competition_physical_peers(season_key smallint, competition_key integer)
RETURNS TABLE(player_id integer, role text, matches integer, minutes integer, distance_m float8, running_m float8,
  sprinting_m float8, sprints float8, top_speed_kmh float8, tracked integer, finished integer, walking_m float8)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH matches AS MATERIALIZED (
    SELECT m.id FROM core.matches m
    JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.competition_id = competition_key
    WHERE m.season_id = season_key AND m.status = 'finished'
  ), played AS MATERIALIZED (
    SELECT s.match_id, s.player_id, s.minutes_played, s.distance_m, s.running_m, s.sprinting_m, s.walking_m, s.sprints,
      CASE WHEN s.top_speed_kmh <= 38 AND s.minutes_played >= 20 THEN s.top_speed_kmh END AS top_speed_kmh
    FROM core.player_match_stats s
    WHERE s.season_id = season_key AND s.match_id = ANY(ARRAY(SELECT id FROM matches))
      AND s.distance_m IS NOT NULL AND s.minutes_played > 0
  ), counts AS (
    SELECT (SELECT count(DISTINCT match_id)::integer FROM played) AS tracked, (SELECT count(*)::integer FROM matches) AS finished
  )
  SELECT s.player_id, pp.role, count(*)::integer, sum(s.minutes_played)::integer,
    (90 * sum(s.distance_m) / sum(s.minutes_played))::float8,
    (90 * sum(s.running_m) / nullif(sum(s.minutes_played) FILTER (WHERE s.running_m IS NOT NULL), 0))::float8,
    (90 * sum(s.sprinting_m) / nullif(sum(s.minutes_played) FILTER (WHERE s.sprinting_m IS NOT NULL), 0))::float8,
    (90.0 * sum(s.sprints) / nullif(sum(s.minutes_played) FILTER (WHERE s.sprints IS NOT NULL), 0))::float8,
    (percentile_cont(0.5) WITHIN GROUP (ORDER BY s.top_speed_kmh))::float8,
    (SELECT tracked FROM counts), (SELECT finished FROM counts),
    (90 * sum(s.walking_m) / nullif(sum(s.minutes_played) FILTER (WHERE s.walking_m IS NOT NULL), 0))::float8
  FROM played s
  LEFT JOIN agg.player_power pp ON pp.season_id = season_key AND pp.player_id = s.player_id
  GROUP BY s.player_id, pp.role
$$;

REVOKE ALL ON FUNCTION api.player_physical_matches(smallint, integer),
  api.competition_physical_peers(smallint, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.player_physical_matches(smallint, integer),
  api.competition_physical_peers(smallint, integer) TO vega_read;
