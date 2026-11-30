-- A player merged into another (vega/panna/reconcile.py, GH #309 PN-37/PN-40) stays as a
-- pointer to the canonical player it is, mirroring core.teams.merged_into (094/096): deleting
-- rows from core.players made PostgreSQL run 32 unindexed FK sequential scans per deleted row
-- (22,641 * 32 = 724k full scans, running for hours).
-- Waits 3 s at most for core.players: a migration queued behind a long writer never holds reads.
SET LOCAL lock_timeout = '3s';
ALTER TABLE core.players ADD COLUMN merged_into integer REFERENCES core.players(id) CHECK (merged_into <> id);
CREATE INDEX players_merged_into ON core.players(merged_into) WHERE merged_into IS NOT NULL;

-- A merged player's legacy public id (e.g. p_v0099998 kept from before its merge) resolves to
-- the canonical player it was merged into, matching the team behavior from 096.
CREATE OR REPLACE FUNCTION api.internal_id(kind core.entity_type, key text)
RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
  SELECT coalesce(
    CASE
      WHEN kind = 'team' THEN (SELECT t.merged_into FROM core.teams t WHERE t.id = x.id)
      WHEN kind = 'player' THEN (SELECT p.merged_into FROM core.players p WHERE p.id = x.id)
    END,
    x.id
  ) FROM (
    SELECT coalesce(
      (SELECT p.entity_id FROM core.provider_ids p
        WHERE p.entity_type = kind AND p.provider = 'pitchapi' AND p.provider_key = key AND p.is_current),
      CASE WHEN key ~ '^[a-z]_v[0-9]{7}$' THEN substr(key, 4)::integer END) AS id
  ) x WHERE x.id IS NOT NULL AND api.public_id(kind, x.id) = key
$$;

-- A merged player is excluded from search, identity key scans, profiles, and fact coverage.
CREATE OR REPLACE VIEW api.search AS
SELECT n.entity_type::text AS entity_type, n.entity_id, api.public_id(n.entity_type, n.entity_id) AS public_id,
  n.name, n.normalized, n.kind::text AS name_kind
FROM core.entity_names n
UNION ALL
SELECT 'player', p.id, api.public_id('player', p.id), p.name, lower(p.name), 'official'
FROM core.players p WHERE p.name IS NOT NULL AND p.merged_into IS NULL
UNION ALL
SELECT 'team', t.id, api.public_id('team', t.id), t.name, lower(t.name), 'official' FROM core.teams t WHERE t.merged_into IS NULL
UNION ALL
SELECT 'competition', c.id, api.public_id('competition', c.id), c.name, lower(c.name), 'official'
FROM core.competitions c;

CREATE OR REPLACE VIEW api.player_keys AS
SELECT p.id AS player_id, coalesce(pk.provider_key, 'p_v' || lpad(p.id::text, 7, '0')) AS public_id,
  p.name, ph.source_url AS image_url, p.search_name
FROM core.players p
LEFT JOIN core.assets ph ON ph.id = p.photo_asset_id
LEFT JOIN core.provider_ids pk ON pk.entity_type = 'player' AND pk.entity_id = p.id
  AND pk.provider = 'pitchapi' AND pk.is_current
WHERE p.merged_into IS NULL;

CREATE OR REPLACE VIEW api.players AS
SELECT p.id AS player_id, api.public_id('player', p.id) AS public_id, p.name, p.short_name,
  p.shirt_number, p.position_id, p.country_code, ph.s3_key AS photo_key, p.birth_date,
  core.age_on(p.birth_date, current_date) AS age, p.height_cm, p.weight_kg, p.preferred_foot::text AS preferred_foot,
  last.team_id AS last_observed_team_id, api.public_id('team', last.team_id) AS last_observed_team_public_id,
  last.kickoff_at AS last_observed_at
FROM core.players p
LEFT JOIN core.assets ph ON ph.id = p.photo_asset_id
LEFT JOIN LATERAL (
  -- Last observed club: the latest club match played, never a national team.
  SELECT s.team_id, m.kickoff_at
  FROM core.player_match_stats s
  JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id
  JOIN core.teams t ON t.id = s.team_id AND t.is_national IS NOT TRUE
  WHERE s.player_id = p.id AND s.minutes_played > 0
  ORDER BY m.kickoff_at DESC NULLS LAST, m.id DESC LIMIT 1
) last ON true
WHERE p.merged_into IS NULL;

CREATE OR REPLACE VIEW api.player_profiles AS
SELECT p.id AS player_id, api.public_id('player', p.id) AS public_id, p.name, p.short_name, p.position_id, p.country_code,
  p.shirt_number, ph.source_url AS image_url, p.birth_date::text AS birth_date, p.height_cm,
  p.preferred_foot::text AS preferred_foot, contract.end_date::text AS contract_until,
  t.name AS contract_team,
  coalesce(live.contract_until, observed.contract_until)::text AS observed_contract_until,
  CASE WHEN live.contract_until IS NOT NULL THEN coalesce(live_team.name, live_club.name) ELSE observed.club_name END AS observed_contract_team,
  CASE WHEN live.contract_until IS NOT NULL THEN live.read_on ELSE observed.observed_on END::text AS observed_contract_on,
  contract.end_season_year AS contract_until_season,
  contract.end_season_competition AS contract_season_competition,
  market.value_eur AS market_value_eur, market.valued_at::text AS market_value_updated_at
FROM core.players p
LEFT JOIN core.assets ph ON ph.id = p.photo_asset_id
LEFT JOIN api.confirmed_player_contracts contract ON contract.player_id = p.id
LEFT JOIN core.teams t ON t.id = contract.team_id
LEFT JOIN LATERAL (
  SELECT true AS doubted FROM ops.provider_links d WHERE d.entity_type = 'player' AND d.provider = 'transfermarkt'
    AND d.quarantined_at IS NOT NULL
    AND (d.entity_id = p.id OR d.provider_key IN (
      SELECT i.provider_key FROM core.provider_ids i
      WHERE i.entity_type = 'player' AND i.provider = 'transfermarkt' AND i.entity_id = p.id AND i.is_current))
  LIMIT 1
) doubt ON true
LEFT JOIN core.player_fact_observations observed
  ON observed.player_id = p.id AND observed.source = 'transfermarkt_snapshot' AND doubt.doubted IS NULL
  AND observed.contract_until IS NOT NULL AND observed.club_name IS NOT NULL
  AND (observed.birth_date IS NULL OR observed.birth_date = p.birth_date)
LEFT JOIN core.provider_ids link ON link.entity_type = 'player' AND link.provider = 'transfermarkt'
  AND link.entity_id = p.id AND link.is_current AND doubt.doubted IS NULL
LEFT JOIN core.provider_players live ON live.provider = 'transfermarkt' AND live.provider_key = link.provider_key
  AND live.contract_until >= current_date
LEFT JOIN core.provider_ids club_link ON club_link.entity_type = 'team' AND club_link.provider = 'transfermarkt'
  AND club_link.provider_key = live.provider_club AND club_link.is_current
LEFT JOIN core.teams live_team ON live_team.id = club_link.entity_id
LEFT JOIN core.provider_clubs live_club ON live_club.provider = 'transfermarkt' AND live_club.provider_key = live.provider_club
LEFT JOIN LATERAL (
  SELECT v.value_eur, v.valued_at FROM api.player_market_values v
  WHERE v.player_id = p.id ORDER BY v.valued_at DESC LIMIT 1
) market ON true
WHERE p.merged_into IS NULL;

CREATE OR REPLACE VIEW api.player_fact_coverage AS
SELECT count(*)::int AS players, count(p.birth_date)::int AS birth_dates,
  count(p.preferred_foot)::int AS preferred_feet,
  (SELECT count(*)::int FROM core.player_fact_observations) AS snapshot_matches,
  (SELECT count(*)::int FROM core.player_fact_observations
    WHERE contract_until IS NOT NULL AND club_name IS NOT NULL) AS observed_expiries,
  (SELECT count(*)::int FROM api.confirmed_player_contracts) AS confirmed_expiries,
  (SELECT count(DISTINCT player_id)::int FROM api.player_market_values) AS market_value_players,
  (SELECT count(*)::int FROM api.player_market_values) AS market_value_points
FROM core.players p
WHERE p.merged_into IS NULL;

GRANT SELECT ON api.search, api.player_keys, api.players, api.player_profiles, api.player_fact_coverage TO vega_read;
GRANT EXECUTE ON FUNCTION api.internal_id(core.entity_type, text) TO vega_read;
