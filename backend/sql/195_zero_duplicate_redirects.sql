-- Zero-duplicate match redirects, historical PitchAPI match key resolution,
-- and merged-entity exclusion on api.search's entity_names branch (GH #330 / VI-185, PN-47/PN-48).
SET LOCAL lock_timeout = '3s';

-- Former native Opta-only match IDs (e.g. m_v0768816) merged into a canonical match redirect cleanly.
CREATE TABLE IF NOT EXISTS core.match_redirects (
  old_match_id integer PRIMARY KEY,
  match_id integer NOT NULL REFERENCES core.matches(id) ON DELETE CASCADE,
  merged_at timestamptz NOT NULL DEFAULT now(),
  CHECK (old_match_id <> match_id)
);
CREATE INDEX IF NOT EXISTS match_redirects_target ON core.match_redirects(match_id);

-- Guard core.match_redirects.old_match_id against referencing a tombstoned archive removal (141_archive_removal_guards.sql).
DROP TRIGGER IF EXISTS archive_removed_old_match_id ON core.match_redirects;
CREATE TRIGGER archive_removed_old_match_id
  BEFORE INSERT OR UPDATE OF old_match_id ON core.match_redirects
  FOR EACH ROW WHEN (NEW.old_match_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'old_match_id');

-- Player-leading index on core.opta_lineup_details so co-listing probes use Index Only Scan instead of partition Seq Scans.
CREATE INDEX IF NOT EXISTS opta_lineup_details_player
  ON core.opta_lineup_details (player_id, season_id, match_id);

GRANT SELECT, INSERT, UPDATE, DELETE ON core.match_redirects TO vega_collect;
GRANT SELECT ON core.match_redirects TO vega_calc;

-- Resolve current and historical PitchAPI match keys + retired native m_v* match redirects,
-- while preserving 096/193 merged_into redirects for teams and players.
CREATE OR REPLACE FUNCTION api.internal_id(kind core.entity_type, key text)
RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
  SELECT CASE
    WHEN kind = 'match' THEN coalesce(
      (SELECT m.id
         FROM core.provider_ids p
         JOIN core.matches m ON m.id = p.entity_id
        WHERE p.entity_type = 'match' AND p.provider = 'pitchapi' AND p.provider_key = key
        ORDER BY p.is_current DESC, m.id
        LIMIT 1),
      CASE WHEN key ~ '^m_v[0-9]{7}$' THEN coalesce(
        (SELECT r.match_id
           FROM core.match_redirects r
           JOIN core.matches m ON m.id = r.match_id
          WHERE r.old_match_id = substr(key, 4)::integer),
        (SELECT m.id
           FROM core.matches m
          WHERE m.id = substr(key, 4)::integer)
      ) END
    )
    ELSE (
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
    )
  END
$$;

-- Exclude merged players and merged teams from BOTH direct entity rows AND core.entity_names aliases.
-- Retry short non-blocking lock attempts so brief live api.search reads complete without failing migration (55P03).
DO $$
DECLARE
  attempts integer := 0;
BEGIN
  LOOP
    BEGIN
      SET LOCAL lock_timeout = '500ms';
      CREATE OR REPLACE VIEW api.search AS
      SELECT n.entity_type::text AS entity_type, n.entity_id, api.public_id(n.entity_type, n.entity_id) AS public_id,
        n.name, n.normalized, n.kind::text AS name_kind
      FROM core.entity_names n
      WHERE (n.entity_type <> 'player' OR EXISTS (SELECT 1 FROM core.players p WHERE p.id = n.entity_id AND p.merged_into IS NULL))
        AND (n.entity_type <> 'team' OR EXISTS (SELECT 1 FROM core.teams t WHERE t.id = n.entity_id AND t.merged_into IS NULL))
      UNION ALL
      SELECT 'player', p.id, api.public_id('player', p.id), p.name, lower(p.name), 'official'
      FROM core.players p WHERE p.name IS NOT NULL AND p.merged_into IS NULL
      UNION ALL
      SELECT 'team', t.id, api.public_id('team', t.id), t.name, lower(t.name), 'official'
      FROM core.teams t WHERE t.merged_into IS NULL
      UNION ALL
      SELECT 'competition', c.id, api.public_id('competition', c.id), c.name, lower(c.name), 'official'
      FROM core.competitions c;
      EXIT;
    EXCEPTION WHEN lock_not_available THEN
      attempts := attempts + 1;
      IF attempts >= 10 THEN
        RAISE;
      END IF;
      PERFORM pg_catalog.pg_sleep(0.1);
    END;
  END LOOP;
END $$;
SET LOCAL lock_timeout = '3s';

GRANT SELECT ON api.search TO vega_read;
GRANT EXECUTE ON FUNCTION api.internal_id(core.entity_type, text) TO vega_read;
