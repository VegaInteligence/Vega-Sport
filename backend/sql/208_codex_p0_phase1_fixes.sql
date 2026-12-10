-- Codex review fixes for PRs #405 and #406 (Lot B):
-- 1. Seed canonical Opta CAF_CL prestige (matching backend/vega/panna/catalog.py key).
-- 2. Exclude quarantined Transfermarkt player links from historical api.club_squad valuations (160 contract).
-- 3. Rebuild existing agg.performance_distribution histograms after migration 203 updated api.performance_values.
SET LOCAL lock_timeout = '3s';

-- 1. Opta CAF_CL canonical prestige (panna/catalog.py uses 'CAF_CL').
INSERT INTO core.competition_prestige (competition_id, prestige, family, source)
SELECT DISTINCT pi.entity_id, seed.prestige, seed.family, 'migration-208'
FROM core.provider_ids pi
JOIN (VALUES
  ('opta', 'CAF_CL', 1.15::real, 'caf_champions_league')
) AS seed(provider, provider_key, prestige, family)
  ON pi.entity_type = 'competition'
 AND pi.provider::text = seed.provider
 AND pi.provider_key = seed.provider_key
 AND pi.is_current
ON CONFLICT (competition_id) DO NOTHING;

-- 2. api.club_squad: apply migration 160 Transfermarkt quarantine predicate to historical core.player_market_values.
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
        AND x.source = 'transfermarkt'
        AND x.value_eur >= 0
        AND x.valued_at <= make_date(season_key::integer + 1, 6, 30)
        AND NOT EXISTS (
          SELECT 1 FROM ops.provider_links l
          WHERE l.entity_type = 'player'
            AND l.provider = 'transfermarkt'
            AND l.entity_id = x.player_id
            AND l.quarantined_at IS NOT NULL
        )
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

-- 3. Rebuild persisted agg.performance_distribution histograms under the updated migration 203 api.performance_values view.
DO $$
DECLARE
  ed integer;
BEGIN
  FOR ed IN SELECT DISTINCT competition_season_id FROM agg.performance_distribution ORDER BY 1 LOOP
    PERFORM agg.refresh_performance_distribution(ed);
  END LOOP;
END
$$;
