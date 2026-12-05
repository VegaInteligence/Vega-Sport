-- GH #402 / VI-210 (P0-2): Match engine, Opta clock & SQL/API correctness fixes.
-- Online-only views & functions: zero DDL on core.* or agg.power_runs; keeps all existing grants.
SET LOCAL lock_timeout = '3s';

-- 1. api.match_inplay_events: include Opta second_yellow (deduplicated against PitchAPI companion
--    red_card for the same player), exclude penalty shoot-outs, and append e.period::text AS period.
CREATE OR REPLACE VIEW api.match_inplay_events AS
WITH raw AS (
  SELECT e.season_id, e.match_id AS match_key, e.seq,
    CASE e.event_type WHEN 'goal' THEN 'goal' ELSE 'red' END AS kind,
    e.minute, coalesce(e.minute_added, 0) AS minute_added,
    CASE WHEN e.team_id = m.home_team_id THEN 'home' WHEN e.team_id = m.away_team_id THEN 'away' END AS side,
    e.period::text AS period,
    e.team_id, e.player_id, e.event_type::text AS raw_type
  FROM core.match_events e
  JOIN core.matches m ON m.id = e.match_id AND m.season_id = e.season_id
  WHERE e.event_type IN ('goal', 'red_card', 'second_yellow')
    AND e.minute IS NOT NULL
    AND e.period IS DISTINCT FROM 'penalties'
), ranked AS (
  SELECT r.*,
    CASE
      WHEN r.kind = 'goal' THEN 1
      WHEN r.player_id IS NOT NULL THEN row_number() OVER (
        PARTITION BY r.season_id, r.match_key, r.kind, r.team_id, r.player_id
        ORDER BY CASE r.raw_type WHEN 'red_card' THEN 0 ELSE 1 END, r.seq
      )
      ELSE row_number() OVER (
        PARTITION BY r.season_id, r.match_key, r.kind, r.team_id, r.minute, r.minute_added
        ORDER BY CASE r.raw_type WHEN 'red_card' THEN 0 ELSE 1 END, r.seq
      )
    END AS rn
  FROM raw r
)
SELECT season_id, match_key, seq, kind, minute, minute_added, side, period
FROM ranked
WHERE rn = 1;

-- 2. api.home_weight_v2: clamp level term at >= 0 so ratings below centre (1400 Elo) never
--    invert the sign of stakes multipliers (e.g. World Cup final below 1400 Elo).
CREATE OR REPLACE FUNCTION api.home_weight_v2(
  stakes double precision, home_rating double precision, away_rating double precision,
  centre double precision, divisor double precision,
  home_win double precision, away_win double precision, home_advantage double precision
)
RETURNS double precision LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
  SELECT coalesce(stakes, 1) * greatest(0.0::double precision, ((coalesce(home_rating, centre) + coalesce(away_rating, centre)) / 2 - centre) / divisor)
    + coalesce(1 - abs(home_win - away_win),
               1 - abs(2 / (1 + power(10::double precision, (away_rating - home_rating - home_advantage) / 400)) - 1),
               0.5)
$$;

-- 3. api.club_squad: prevent temporal leakage of current core.provider_clubs snapshot into
--    historical seasons. Current/latest season keeps core.provider_clubs; historical seasons
--    reconstruct as-of season end (30 June of season_key + 1) from core.player_market_values.
CREATE OR REPLACE FUNCTION api.club_squad(season_key smallint, club_key integer)
RETURNS TABLE(squad_value_eur bigint, top18_value_eur bigint, average_age float8, squad_size integer, read_on date,
  league_rank integer, league_clubs integer, league_valued integer)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH current_season AS MATERIALIZED (
    SELECT coalesce(max(cs.season_id), season_key) AS max_season
    FROM core.competition_seasons cs
    WHERE cs.archive_key IS NULL AND cs.cup_key IS NULL
  ), league AS MATERIALIZED (
    SELECT m.competition_season_id AS id
    FROM core.matches m
    JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
    JOIN agg.league_levels l ON l.competition_id = cs.competition_id
    WHERE m.season_id = season_key AND (m.home_team_id = club_key OR m.away_team_id = club_key)
    GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1
  ), clubs AS MATERIALIZED (
    SELECT t.id AS team_id
    FROM core.matches m CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) t(id)
    WHERE m.season_id = season_key AND m.competition_season_id = (SELECT id FROM league) AND t.id IS NOT NULL
    UNION SELECT club_key
  ), is_live AS MATERIALIZED (
    SELECT season_key >= (SELECT max_season FROM current_season) AS current_flag
  ), historical_players AS MATERIALIZED (
    SELECT DISTINCT s.team_id, s.player_id
    FROM core.player_match_stats s
    JOIN core.matches m ON m.season_id = s.season_id AND m.id = s.match_id AND m.status = 'finished'
    JOIN clubs c ON c.team_id = s.team_id
    WHERE NOT (SELECT current_flag FROM is_live)
      AND s.season_id = season_key AND s.minutes_played > 0
  ), historical_values AS MATERIALIZED (
    SELECT hp.team_id, hp.player_id, mv.value_eur, mv.valued_at,
      coalesce(p.birth_date, pp.birth_date) AS birth_date,
      row_number() OVER (PARTITION BY hp.team_id ORDER BY mv.value_eur DESC NULLS LAST, hp.player_id) AS val_rank
    FROM historical_players hp
    JOIN core.players p ON p.id = hp.player_id
    LEFT JOIN LATERAL (
      SELECT x.value_eur, x.valued_at
      FROM core.player_market_values x
      WHERE x.player_id = hp.player_id
        AND x.valued_at <= make_date(season_key::integer + 1, 6, 30)
      ORDER BY x.valued_at DESC, x.as_of DESC LIMIT 1
    ) mv ON true
    LEFT JOIN LATERAL (
      SELECT pr.birth_date
      FROM core.provider_ids pi
      JOIN core.provider_players pr ON pr.provider = pi.provider AND pr.provider_key = pi.provider_key
      WHERE pi.entity_type = 'player' AND pi.provider = 'transfermarkt' AND pi.entity_id = hp.player_id AND pi.is_current
        AND NOT EXISTS (SELECT 1 FROM ops.provider_links q WHERE q.entity_type = 'player' AND q.provider = 'transfermarkt'
                        AND q.provider_key = pi.provider_key AND q.quarantined_at IS NOT NULL)
      ORDER BY pr.read_on DESC LIMIT 1
    ) pp ON p.birth_date IS NULL
  ), historical_clubs AS MATERIALIZED (
    SELECT hv.team_id,
      sum(hv.value_eur)::bigint AS squad_value_eur,
      sum(hv.value_eur) FILTER (WHERE hv.val_rank <= 18)::bigint AS top18_value_eur,
      avg(core.age_on(hv.birth_date, make_date(season_key::integer + 1, 1, 1)))::numeric(4,1) AS average_age,
      count(*)::integer AS squad_size,
      max(hv.valued_at)::date AS read_on
    FROM historical_values hv
    GROUP BY hv.team_id
    HAVING sum(hv.value_eur) > 0
  ), valued AS MATERIALIZED (
    SELECT c.team_id, r.squad_value_eur, r.top18_value_eur, r.average_age::float8 AS average_age, r.squad_size::integer AS squad_size, r.read_on
    FROM clubs c
    LEFT JOIN LATERAL (
      SELECT p.squad_value_eur, p.top18_value_eur, p.average_age, p.squad_size, p.read_on
      FROM core.provider_ids i
      JOIN core.provider_clubs p ON p.provider = i.provider AND p.provider_key = i.provider_key
      WHERE (SELECT current_flag FROM is_live)
        AND i.entity_type = 'team' AND i.provider = 'transfermarkt' AND i.entity_id = c.team_id AND i.is_current
        AND NOT EXISTS (SELECT 1 FROM ops.provider_links q WHERE q.entity_type = 'team' AND q.provider = 'transfermarkt'
                        AND q.provider_key = i.provider_key AND q.quarantined_at IS NOT NULL)
      ORDER BY p.read_on DESC LIMIT 1
    ) r ON (SELECT current_flag FROM is_live)
    WHERE (SELECT current_flag FROM is_live)
    UNION ALL
    SELECT c.team_id, hc.squad_value_eur, hc.top18_value_eur, hc.average_age::float8, hc.squad_size, hc.read_on
    FROM clubs c
    LEFT JOIN historical_clubs hc ON hc.team_id = c.team_id
    WHERE NOT (SELECT current_flag FROM is_live)
  )
  SELECT v.squad_value_eur, v.top18_value_eur, v.average_age, v.squad_size, v.read_on,
    CASE WHEN EXISTS (SELECT 1 FROM league) THEN (SELECT count(*)::integer + 1 FROM valued o WHERE o.squad_value_eur > v.squad_value_eur) END,
    CASE WHEN EXISTS (SELECT 1 FROM league) THEN (SELECT count(*)::integer FROM valued) END,
    CASE WHEN EXISTS (SELECT 1 FROM league) THEN (SELECT count(o.squad_value_eur)::integer FROM valued o) END
  FROM valued v
  WHERE v.team_id = club_key AND v.squad_value_eur IS NOT NULL
$$;

-- 4. Finished-match & shoot-out guards on public read views/functions.
CREATE OR REPLACE VIEW api.keeper_shot_totals AS
SELECT s.season_id, s.keeper_id AS keeper_key,
  count(*)::integer AS shots,
  (count(*) FILTER (WHERE s.outcome = 'goal'))::integer AS goals,
  sum(s.xgot)::numeric::float8 AS xgot
FROM core.shots s
JOIN core.matches m ON m.season_id = s.season_id AND m.id = s.match_id AND m.status = 'finished'
WHERE s.keeper_id IS NOT NULL AND s.is_own_goal IS NOT TRUE AND s.is_on_target
  AND s.is_blocked IS NOT TRUE AND s.xgot IS NOT NULL AND s.period IS DISTINCT FROM 'penalties'
GROUP BY s.season_id, s.keeper_id;

CREATE OR REPLACE FUNCTION api.player_shot_profile(season_key smallint, player_key integer)
RETURNS TABLE(shots integer, right_foot integer, left_foot integer, header integer, other integer, inside_box integer)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  SELECT count(*)::integer,
    count(*) FILTER (WHERE s.body_part = 'right_foot')::integer,
    count(*) FILTER (WHERE s.body_part = 'left_foot')::integer,
    count(*) FILTER (WHERE s.body_part = 'header')::integer,
    count(*) FILTER (WHERE s.body_part = 'other')::integer,
    count(*) FILTER (WHERE s.is_inside_box)::integer
  FROM core.shots s
  JOIN core.matches m ON m.season_id = s.season_id AND m.id = s.match_id AND m.status = 'finished'
  WHERE s.season_id = season_key AND s.player_id = player_key
    AND s.situation IS DISTINCT FROM 'penalty' AND s.is_own_goal IS NOT TRUE
    AND s.period IS DISTINCT FROM 'penalties'
$$;

CREATE OR REPLACE FUNCTION api.player_pass_share(season_key smallint, player_key integer)
RETURNS TABLE(competition_name text, player_id integer, role text, networks integer, received integer, total integer)
LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog AS $$
  WITH league AS MATERIALIZED (
    SELECT cs.id, cs.competition_id
    FROM core.player_match_stats s
    JOIN core.matches m ON m.season_id = s.season_id AND m.id = s.match_id AND m.status = 'finished'
    JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
    JOIN agg.league_levels l ON l.competition_id = cs.competition_id
    WHERE s.season_id = season_key AND s.player_id = player_key AND s.minutes_played > 0
    GROUP BY 1, 2 ORDER BY sum(s.minutes_played) DESC, 1 LIMIT 1
  ), matches AS MATERIALIZED (
    SELECT m.id FROM core.matches m
    WHERE m.season_id = season_key AND m.competition_season_id = (SELECT id FROM league) AND m.status = 'finished'
  ), edges AS MATERIALIZED (
    SELECT e.match_id, e.team_id, e.from_player_id, e.to_player_id, coalesce(e.passes, 0) AS passes
    FROM core.pass_network_edges e
    WHERE e.season_id = season_key AND e.match_id = ANY(ARRAY(SELECT id FROM matches))
      AND e.team_id IS NOT NULL AND e.from_player_id <> e.to_player_id
  ), networks AS (
    SELECT e.match_id, e.team_id, sum(e.passes) AS total FROM edges e GROUP BY 1, 2
  ), members AS (
    SELECT e.match_id, e.team_id, e.from_player_id AS player_id FROM edges e
    UNION SELECT e.match_id, e.team_id, e.to_player_id FROM edges e
  ), received AS (
    SELECT e.match_id, e.team_id, e.to_player_id AS player_id, sum(e.passes) AS received FROM edges e GROUP BY 1, 2, 3
  )
  SELECT (SELECT co.name FROM league l JOIN core.competitions co ON co.id = l.competition_id), b.player_id, pp.role, count(*)::integer,
    coalesce(sum(r.received), 0)::integer, sum(n.total)::integer
  FROM members b
  JOIN networks n ON n.match_id = b.match_id AND n.team_id = b.team_id AND n.total > 0
  LEFT JOIN received r ON r.match_id = b.match_id AND r.team_id = b.team_id AND r.player_id = b.player_id
  LEFT JOIN agg.player_power pp ON pp.season_id = season_key AND pp.player_id = b.player_id
  GROUP BY b.player_id, pp.role
$$;

CREATE OR REPLACE VIEW api.player_pass_partners AS
SELECT s.season_id, s.player_id AS player_key, x.partner AS partner_key, api.public_id('player', x.partner) AS partner_id,
  p.name AS partner_name, ph.source_url AS partner_image_url,
  sum(x.given)::integer AS given, sum(x.received)::integer AS received, count(DISTINCT s.match_id)::integer AS matches
FROM core.player_match_stats s
JOIN core.matches m ON m.season_id = s.season_id AND m.id = s.match_id AND m.status = 'finished'
JOIN core.pass_network_edges e ON e.season_id = s.season_id AND e.match_id = s.match_id
  AND (e.from_player_id = s.player_id OR e.to_player_id = s.player_id)
CROSS JOIN LATERAL (
  SELECT CASE WHEN e.from_player_id = s.player_id THEN e.to_player_id ELSE e.from_player_id END AS partner,
    CASE WHEN e.from_player_id = s.player_id THEN coalesce(e.passes, 0) ELSE 0 END AS given,
    CASE WHEN e.to_player_id = s.player_id THEN coalesce(e.passes, 0) ELSE 0 END AS received
) x
JOIN core.players p ON p.id = x.partner
LEFT JOIN core.assets ph ON ph.id = p.photo_asset_id
WHERE e.from_player_id <> e.to_player_id
GROUP BY s.season_id, s.player_id, x.partner, p.name, ph.source_url;

CREATE OR REPLACE VIEW api.team_pass_edges AS
SELECT m.season_id, m.home_team_id AS team_key, e.match_id, e.from_player_id, e.to_player_id, coalesce(e.passes, 0) AS passes
FROM core.matches m
JOIN core.pass_network_edges e ON e.season_id = m.season_id AND e.match_id = m.id AND e.team_id = m.home_team_id
WHERE m.status = 'finished'
UNION ALL
SELECT m.season_id, m.away_team_id AS team_key, e.match_id, e.from_player_id, e.to_player_id, coalesce(e.passes, 0) AS passes
FROM core.matches m
JOIN core.pass_network_edges e ON e.season_id = m.season_id AND e.match_id = m.id AND e.team_id = m.away_team_id
WHERE m.status = 'finished';

CREATE OR REPLACE VIEW api.team_change_matches AS
SELECT m.season_id, m.home_team_id AS team_key, m.id AS match_key, m.competition_season_id, f.minute AS change_minute,
  g.scored::smallint AS goals_for_then, g.conceded::smallint AS goals_against_then,
  m.home_score AS goals_for, m.away_score AS goals_against,
  z.scored = m.home_score AND z.conceded = m.away_score AS complete
FROM core.matches m
JOIN LATERAL (SELECT e.seq, e.minute FROM core.match_events e
              WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.team_id = m.home_team_id AND e.event_type = 'substitution'
              ORDER BY e.seq LIMIT 1) f ON true
CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE e.team_id = m.home_team_id) AS scored,
                      count(*) FILTER (WHERE e.team_id = m.away_team_id) AS conceded
                    FROM core.match_events e
                    WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.event_type = 'goal'
                      AND e.period IS DISTINCT FROM 'penalties' AND e.seq < f.seq) g
CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE e.team_id = m.home_team_id) AS scored,
                      count(*) FILTER (WHERE e.team_id = m.away_team_id) AS conceded
                    FROM core.match_events e
                    WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.event_type = 'goal'
                      AND e.period IS DISTINCT FROM 'penalties') z
WHERE m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
UNION ALL
SELECT m.season_id, m.away_team_id AS team_key, m.id AS match_key, m.competition_season_id, f.minute AS change_minute,
  g.scored::smallint AS goals_for_then, g.conceded::smallint AS goals_against_then,
  m.away_score AS goals_for, m.home_score AS goals_against,
  z.scored = m.away_score AND z.conceded = m.home_score AS complete
FROM core.matches m
JOIN LATERAL (SELECT e.seq, e.minute FROM core.match_events e
              WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.team_id = m.away_team_id AND e.event_type = 'substitution'
              ORDER BY e.seq LIMIT 1) f ON true
CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE e.team_id = m.away_team_id) AS scored,
                      count(*) FILTER (WHERE e.team_id = m.home_team_id) AS conceded
                    FROM core.match_events e
                    WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.event_type = 'goal'
                      AND e.period IS DISTINCT FROM 'penalties' AND e.seq < f.seq) g
CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE e.team_id = m.away_team_id) AS scored,
                      count(*) FILTER (WHERE e.team_id = m.home_team_id) AS conceded
                    FROM core.match_events e
                    WHERE e.season_id = m.season_id AND e.match_id = m.id AND e.event_type = 'goal'
                      AND e.period IS DISTINCT FROM 'penalties') z
WHERE m.status = 'finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL;
