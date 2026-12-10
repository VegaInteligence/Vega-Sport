-- vega:online
-- GH #305 / VI-182: eliminate 8 s statement_timeout on /api/players/{id}/similar ("Remplaçant").
--
-- 1. Targeted indexes for per-player lookups in api.player_replacement_facts and set-based filter views:
--    - agg.player_grade_editions (season_id, player_id) avoids full-season PK scans per listed player.
--    - ops.provider_links partial indexes on quarantined rows keep quarantine anti-joins O(1).
--    - core.player_market_values covering partial index serves active Transfermarkt valuations index-only.
-- 2. Dedicated set-based views api.player_replacement_ages and api.player_replacement_values reading base
--    tables only, so filtered replacement gates compute only the requested attribute(s) instead of running
--    three per-row LATERAL subqueries over every player of the season.
SET LOCAL lock_timeout = '3s';

CREATE INDEX IF NOT EXISTS player_grade_editions_season_player
  ON agg.player_grade_editions (season_id, player_id);

CREATE INDEX IF NOT EXISTS provider_links_quarantined_key
  ON ops.provider_links (entity_type, provider, provider_key)
  WHERE quarantined_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS provider_links_quarantined_entity
  ON ops.provider_links (entity_type, provider, entity_id)
  WHERE quarantined_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS player_market_values_tm_active
  ON core.player_market_values (player_id, valued_at DESC) INCLUDE (value_eur)
  WHERE source = 'transfermarkt' AND value_eur > 0 AND absent_since IS NULL;

CREATE VIEW api.player_replacement_ages AS
WITH linked AS (
  SELECT DISTINCT ON (i.entity_id) i.entity_id AS player_id, pp.birth_date
  FROM core.provider_ids i
  JOIN core.provider_players pp ON pp.provider = i.provider AND pp.provider_key = i.provider_key
  WHERE i.entity_type = 'player' AND i.provider = 'transfermarkt' AND i.is_current
    AND pp.birth_date IS NOT NULL
    AND NOT EXISTS (
      SELECT 1 FROM ops.provider_links l
      WHERE l.entity_type = 'player' AND l.provider = 'transfermarkt'
        AND l.provider_key = i.provider_key AND l.quarantined_at IS NOT NULL
    )
  ORDER BY i.entity_id, i.provider_key
)
SELECT e.season_id, e.player_id AS player_key,
  core.age_on(
    coalesce(p.birth_date, l.birth_date),
    least(current_date, CASE
      WHEN s.label ~ '^\d{4}/\d{4}$' THEN make_date(split_part(s.label, '/', 2)::int, 6, 30)
      WHEN s.label ~ '^\d{4}$' THEN make_date(s.label::int, 12, 31)
    END)
  ) AS age
FROM agg.player_embeddings e
JOIN core.seasons s ON s.id = e.season_id
JOIN core.players p ON p.id = e.player_id
LEFT JOIN linked l ON l.player_id = e.player_id AND p.birth_date IS NULL;

CREATE VIEW api.player_replacement_values AS
SELECT s.id AS season_id, v.player_id AS player_key, v.value_eur::float8 AS value_eur
FROM core.seasons s
CROSS JOIN LATERAL (
  SELECT DISTINCT ON (mv.player_id) mv.player_id, mv.value_eur
  FROM core.player_market_values mv
  WHERE mv.source = 'transfermarkt' AND mv.value_eur > 0 AND mv.absent_since IS NULL
    AND mv.valued_at <= least(current_date, CASE
      WHEN s.label ~ '^\d{4}/\d{4}$' THEN make_date(split_part(s.label, '/', 2)::int, 6, 30)
      WHEN s.label ~ '^\d{4}$' THEN make_date(s.label::int, 12, 31)
    END)
    AND NOT EXISTS (
      SELECT 1 FROM ops.provider_links l
      WHERE l.entity_type = 'player' AND l.provider = 'transfermarkt'
        AND l.entity_id = mv.player_id AND l.quarantined_at IS NOT NULL
    )
  ORDER BY mv.player_id, mv.valued_at DESC
) v;

GRANT SELECT ON api.player_replacement_ages, api.player_replacement_values TO vega_read;
