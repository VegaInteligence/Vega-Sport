-- Phase 2 player ownership ledger column, promoted native-handle aliases, and
-- historical PitchAPI player/team key resolution in api.internal_id (GH #341 / VI-188, PN-51/PN-52).
SET LOCAL lock_timeout = '3s';

-- Marker for formerly published native p_v* handles on roots that later acquired a PitchAPI p_* key or merged.
-- Keeps arbitrary unissued p_v* handles (including always-PitchAPI losers) closed while preserving real published links.
CREATE TABLE IF NOT EXISTS core.player_native_aliases (
  player_id integer PRIMARY KEY REFERENCES core.players(id) ON DELETE RESTRICT,
  recorded_at timestamptz NOT NULL DEFAULT now()
);

-- Pre-197 backfill: preserve previously issued native p_v* redirects ONLY for merged losers with unambiguous
-- native-only lineage: NO PitchAPI provider_ids on either the loser OR its surviving merge target (since
-- pre-197 _rebind_provider_ids moved a loser's sole PitchAPI key onto a native root as is_current=true or
-- onto a PitchAPI root as is_current=false without recording origin), and NO PitchAPI entity_names or
-- ops.provider_links on the loser. Pre-197 merged losers whose surviving root holds any PitchAPI key are
-- indeterminate and kept out of core.player_native_aliases pending operator adjudication, while post-197
-- merges and key promotions preserve demonstrably issued native handles deterministically (Astra R5 P1-3).
INSERT INTO core.player_native_aliases(player_id)
SELECT p.id
FROM core.players p
WHERE p.merged_into IS NOT NULL
  AND NOT EXISTS (
    SELECT 1 FROM core.provider_ids r
    WHERE r.entity_type = 'player' AND r.provider = 'pitchapi'
      AND r.entity_id IN (p.id, p.merged_into)
  )
  AND NOT EXISTS (
    SELECT 1 FROM core.entity_names e
    WHERE e.entity_type = 'player' AND e.source = 'pitchapi' AND e.entity_id = p.id
  )
  AND NOT EXISTS (
    SELECT 1 FROM ops.provider_links l
    WHERE l.entity_type = 'player' AND l.provider = 'pitchapi' AND l.entity_id = p.id
  )
ON CONFLICT DO NOTHING;

GRANT SELECT, INSERT, UPDATE, DELETE ON core.player_native_aliases TO vega_collect;
GRANT SELECT ON core.player_native_aliases TO vega_calc, vega_read;

-- Stamp each core.opta_lineup_details row with its originating Opta player key (nullable, metadata-only DDL;
-- placed AFTER the player_native_aliases backfill so ACCESS EXCLUSIVE on 9.56M-row opta_lineup_details is held
-- only for the briefest metadata update, with no index built inside the migration transaction).
ALTER TABLE core.opta_lineup_details
  ADD COLUMN IF NOT EXISTS opta_player_key text;

-- Resolve current and historical PitchAPI keys for matches, players, and teams,
-- following merged_into to active roots and preserving only demonstrably issued native p_v* handles.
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
    WHEN kind = 'player' THEN (
      WITH src AS (
        SELECT coalesce(
          (SELECT i.entity_id
             FROM core.provider_ids AS i
            WHERE i.entity_type = 'player'
              AND i.provider = 'pitchapi'
              AND i.provider_key = key
            ORDER BY i.is_current DESC, i.entity_id
            LIMIT 1),
          (SELECT n.id
             FROM core.players AS n
            WHERE n.id = CASE WHEN key ~ '^p_v[0-9]{7}$' THEN substr(key, 4)::integer END
              AND ((n.merged_into IS NULL AND api.public_id('player', n.id) = key)
                   OR EXISTS (SELECT 1 FROM core.player_native_aliases a WHERE a.player_id = n.id)))
        ) AS id
      )
      SELECT r.id
        FROM src
        JOIN core.players p ON p.id = src.id
        JOIN core.players r ON r.id = coalesce(p.merged_into, p.id) AND r.merged_into IS NULL
    )
    WHEN kind = 'team' THEN (
      WITH src AS (
        SELECT coalesce(
          (SELECT i.entity_id
             FROM core.provider_ids AS i
            WHERE i.entity_type = 'team'
              AND i.provider = 'pitchapi'
              AND i.provider_key = key
            ORDER BY i.is_current DESC, i.entity_id
            LIMIT 1),
          (SELECT n.id
             FROM core.teams AS n
            WHERE n.id = CASE WHEN key ~ '^t_v[0-9]{7}$' THEN substr(key, 4)::integer END
              AND api.public_id('team', n.id) = key)
        ) AS id
      )
      SELECT r.id
        FROM src
        JOIN core.teams t ON t.id = src.id
        JOIN core.teams r ON r.id = coalesce(t.merged_into, t.id) AND r.merged_into IS NULL
    )
    ELSE (
      SELECT x.id
        FROM (
          SELECT coalesce(
            (SELECT p.entity_id FROM core.provider_ids p
              WHERE p.entity_type = kind AND p.provider = 'pitchapi' AND p.provider_key = key AND p.is_current),
            CASE WHEN key ~ '^[a-z]_v[0-9]{7}$' THEN substr(key, 4)::integer END) AS id
        ) x
       WHERE x.id IS NOT NULL AND api.public_id(kind, x.id) = key
    )
  END
$$;

GRANT EXECUTE ON FUNCTION api.internal_id(core.entity_type, text) TO vega_read, vega_calc, vega_collect;
