-- vega:online
-- Reep v1 deterministic Stage 0 entity bridge audit ledger (GH #347 / VI-190, PN-57..PN-62).
-- Strictly additive online migration: zero DDL or locks on any core.* or agg.* table.
-- Tracks per-link Reep release pin, anchor lineage, quarantine state, and prevents circular self-corroboration.
SET LOCAL lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS ops.reep_links (
  entity_type core.entity_type NOT NULL,
  target_provider core.provider NOT NULL,
  target_key text NOT NULL,
  entity_id integer NOT NULL,
  reep_id text NOT NULL,
  release_stamp text NOT NULL,
  release_sha256 text NOT NULL CHECK (release_sha256 ~ '^[0-9a-f]{64}$'),
  direction text NOT NULL CHECK (direction IN ('forward', 'reverse')),
  anchor_tier text NOT NULL CHECK (anchor_tier IN ('tier0a', 'tier0b')),
  anchor_provider core.provider NOT NULL,
  anchor_key text NOT NULL,
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'quarantined', 'superseded')),
  status_reason text CHECK (status_reason IS NULL OR status_reason ~ '^[a-z_]{1,40}$'),
  lineup_verified boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (entity_type, target_provider, target_key)
);

CREATE INDEX IF NOT EXISTS reep_links_entity ON ops.reep_links (entity_type, entity_id, target_provider);
CREATE INDEX IF NOT EXISTS reep_links_status ON ops.reep_links (status, entity_type, target_provider);
CREATE INDEX IF NOT EXISTS reep_links_reep_id ON ops.reep_links (reep_id);

-- Guard polymorphic match entity_id references against tombstoned archive matches (141_archive_removal_guards.sql, §24).
CREATE TRIGGER archive_removed_entity_id
  BEFORE INSERT OR UPDATE OF entity_type, entity_id ON ops.reep_links
  FOR EACH ROW
  WHEN (NEW.entity_type::text = 'match')
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'entity_id');

REVOKE ALL ON ops.reep_links FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON ops.reep_links TO vega_collect;
GRANT SELECT ON ops.reep_links TO vega_calc;
