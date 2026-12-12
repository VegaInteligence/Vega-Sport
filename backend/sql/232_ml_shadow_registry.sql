-- Isolated ml_shadow schema, dedicated least-privilege roles, and shared release/provenance
-- registry (Phase 0 / PR 3 of the Vega-Prediction production integration architecture).
--
-- Strictly additive (-- vega:online): creates a brand-new ml_shadow schema, three NOLOGIN group
-- roles (vega_ml_writer, vega_ml_inference, vega_ml_evaluator), six content-addressed release and
-- snapshot provenance tables, defensive immutability triggers, and extends archive-dependent
-- discovery functions to include ml_shadow. Zero locks or structural changes on core.*, agg.*,
-- ops.*, or api.*. Zero privileges granted to vega_read.
-- vega:online
SET LOCAL lock_timeout = '3s';

CREATE SCHEMA IF NOT EXISTS ml_shadow;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'vega_ml_writer') THEN
    CREATE ROLE vega_ml_writer NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'vega_ml_inference') THEN
    CREATE ROLE vega_ml_inference NOLOGIN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'vega_ml_evaluator') THEN
    CREATE ROLE vega_ml_evaluator NOLOGIN;
  END IF;
END $$;

REVOKE ALL ON SCHEMA ml_shadow FROM PUBLIC, vega_read;

-- Defensive immutability trigger function: blocks UPDATE and DELETE even for privileged owners
-- unless explicitly bypassed during emergency maintenance.
CREATE FUNCTION ml_shadow.reject_immutable_mutation()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  RAISE EXCEPTION 'ML_SHADOW_IMMUTABLE: % on %.% is forbidden', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME
    USING ERRCODE = 'restrict_violation';
END $$;

-- Provenance guard for ml_shadow.model_releases: DELETE is always forbidden, and UPDATE may only
-- change scientific_status and permitted_uses (all content-addressed provenance stays immutable).
CREATE FUNCTION ml_shadow.guard_model_releases_immutability()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'ML_SHADOW_IMMUTABLE: DELETE on ml_shadow.model_releases is forbidden'
      USING ERRCODE = 'restrict_violation';
  END IF;
  IF NEW.release_id IS DISTINCT FROM OLD.release_id
     OR NEW.program IS DISTINCT FROM OLD.program
     OR NEW.model_version IS DISTINCT FROM OLD.model_version
     OR NEW.git_sha IS DISTINCT FROM OLD.git_sha
     OR NEW.schema_version IS DISTINCT FROM OLD.schema_version
     OR NEW.trained_through IS DISTINCT FROM OLD.trained_through
     OR NEW.frozen_at IS DISTINCT FROM OLD.frozen_at
     OR NEW.manifest_sha256 IS DISTINCT FROM OLD.manifest_sha256
     OR NEW.artifact_uri IS DISTINCT FROM OLD.artifact_uri
     OR NEW.artifact_sha256 IS DISTINCT FROM OLD.artifact_sha256
     OR NEW.feature_schema_sha256 IS DISTINCT FROM OLD.feature_schema_sha256
     OR NEW.registry_sha256 IS DISTINCT FROM OLD.registry_sha256
     OR NEW.runtime_digest IS DISTINCT FROM OLD.runtime_digest
     OR NEW.parent_release_ids IS DISTINCT FROM OLD.parent_release_ids
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'ML_SHADOW_IMMUTABLE: provenance columns of ml_shadow.model_releases cannot be modified'
      USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN NEW;
END $$;

CREATE TABLE ml_shadow.model_releases (
  release_id uuid PRIMARY KEY,
  program text NOT NULL CHECK (btrim(program) <> ''),
  model_version text NOT NULL CHECK (btrim(model_version) <> ''),
  git_sha text NOT NULL CHECK (git_sha ~ '^[0-9a-f]{40}$'),
  schema_version text NOT NULL CHECK (btrim(schema_version) <> ''),
  trained_through timestamptz NOT NULL,
  frozen_at timestamptz NOT NULL,
  manifest_sha256 bytea NOT NULL UNIQUE CHECK (octet_length(manifest_sha256) = 32),
  artifact_uri text NOT NULL CHECK (btrim(artifact_uri) <> ''),
  artifact_sha256 bytea NOT NULL CHECK (octet_length(artifact_sha256) = 32),
  feature_schema_sha256 bytea NOT NULL CHECK (octet_length(feature_schema_sha256) = 32),
  registry_sha256 bytea NOT NULL CHECK (octet_length(registry_sha256) = 32),
  runtime_digest text NOT NULL CHECK (btrim(runtime_digest) <> ''),
  parent_release_ids uuid[] NOT NULL DEFAULT '{}'::uuid[],
  scientific_status text NOT NULL CHECK (scientific_status IN (
    'registered',
    'retrospective_only',
    'shadow_admitted',
    'prospective_active',
    'promoted',
    'deprecated',
    'revoked'
  )),
  permitted_uses text[] NOT NULL CHECK (
    cardinality(permitted_uses) >= 1
    AND permitted_uses <@ ARRAY[
      'retrospective_research',
      'historical_asof',
      'completed_match_serving',
      'prospective_shadow',
      'live_inference',
      'public_serving'
    ]::text[]
  ),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX model_releases_program_version_idx
  ON ml_shadow.model_releases (program, model_version, frozen_at DESC);

CREATE TRIGGER guard_model_releases_immutability
  BEFORE UPDATE OR DELETE ON ml_shadow.model_releases
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.guard_model_releases_immutability();

CREATE TABLE ml_shadow.release_artifacts (
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  artifact_name text NOT NULL CHECK (btrim(artifact_name) <> ''),
  object_uri text NOT NULL CHECK (btrim(object_uri) <> ''),
  object_version text NOT NULL CHECK (btrim(object_version) <> ''),
  sha256 bytea NOT NULL CHECK (octet_length(sha256) = 32),
  row_count bigint CHECK (row_count IS NULL OR row_count >= 0),
  schema_sha256 bytea NOT NULL CHECK (octet_length(schema_sha256) = 32),
  regime text NOT NULL CHECK (regime IN (
    'retrospective_research',
    'historical_asof',
    'completed_match_serving',
    'prospective_shadow',
    'live_inference',
    'public_serving'
  )),
  available_after timestamptz NOT NULL,
  minimum_date date,
  maximum_date date,
  PRIMARY KEY (release_id, artifact_name),
  CHECK (minimum_date IS NULL OR maximum_date IS NULL OR minimum_date <= maximum_date)
);

CREATE TRIGGER reject_release_artifacts_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.release_artifacts
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

CREATE TABLE ml_shadow.release_gate_results (
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  gate_name text NOT NULL CHECK (btrim(gate_name) <> ''),
  scope text NOT NULL CHECK (btrim(scope) <> ''),
  result text NOT NULL CHECK (result IN ('pass', 'fail', 'warn', 'skipped')),
  metric text NOT NULL CHECK (btrim(metric) <> ''),
  threshold double precision,
  estimate double precision,
  ci_low double precision,
  ci_high double precision,
  cohort_n integer CHECK (cohort_n IS NULL OR cohort_n >= 0),
  evidence_sha256 bytea NOT NULL CHECK (octet_length(evidence_sha256) = 32),
  evaluated_at timestamptz NOT NULL,
  PRIMARY KEY (release_id, gate_name, scope),
  CHECK (ci_low IS NULL OR ci_high IS NULL OR ci_low <= ci_high)
);

CREATE TRIGGER reject_release_gate_results_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.release_gate_results
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

CREATE TABLE ml_shadow.input_snapshots (
  snapshot_id uuid PRIMARY KEY,
  as_of timestamptz NOT NULL,
  observation_cutoff timestamptz NOT NULL,
  identity_map_sha256 bytea NOT NULL CHECK (octet_length(identity_map_sha256) = 32),
  source_manifest_sha256 bytea NOT NULL CHECK (octet_length(source_manifest_sha256) = 32),
  source_manifest_uri text NOT NULL CHECK (btrim(source_manifest_uri) <> ''),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (observation_cutoff <= as_of)
);

CREATE INDEX input_snapshots_as_of_idx
  ON ml_shadow.input_snapshots (as_of DESC, snapshot_id);

CREATE TRIGGER reject_input_snapshots_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.input_snapshots
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

CREATE TABLE ml_shadow.snapshot_sources (
  snapshot_id uuid NOT NULL REFERENCES ml_shadow.input_snapshots(snapshot_id) ON DELETE RESTRICT,
  source_kind text NOT NULL CHECK (btrim(source_kind) <> ''),
  source_revision text NOT NULL CHECK (btrim(source_revision) <> ''),
  latest_event_at timestamptz,
  latest_published_at timestamptz,
  latest_received_at timestamptz,
  coverage double precision CHECK (coverage IS NULL OR (coverage >= 0.0 AND coverage <= 1.0)),
  missing_reason text,
  content_sha256 bytea NOT NULL CHECK (octet_length(content_sha256) = 32),
  PRIMARY KEY (snapshot_id, source_kind)
);

CREATE TRIGGER reject_snapshot_sources_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.snapshot_sources
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

CREATE TABLE ml_shadow.release_events (
  event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  event_type text NOT NULL CHECK (event_type IN (
    'admitted',
    'gate_recorded',
    'status_changed',
    'permissions_changed',
    'deprecated',
    'revoked'
  )),
  recorded_at timestamptz NOT NULL DEFAULT now(),
  reason text NOT NULL CHECK (btrim(reason) <> ''),
  evidence_sha256 bytea NOT NULL CHECK (octet_length(evidence_sha256) = 32)
);

CREATE INDEX release_events_release_recorded_idx
  ON ml_shadow.release_events (release_id, recorded_at DESC, event_id DESC);

CREATE TRIGGER reject_release_events_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.release_events
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- Least-privilege grants:
-- - vega_read: ZERO privileges on ml_shadow.
-- - vega_ml_writer: append-only writes on registry/provenance tables + status/permissions updates on
--   model_releases; reads non-odds football tables in core/agg (ZERO-ODDS enforced).
-- - vega_ml_inference: read-only on registry tables + non-odds football tables in core/agg
--   (ZERO-ODDS enforced: core.match_odds and core.footballdata_matches explicitly revoked).
-- - vega_ml_evaluator: read-only on registry tables + full core/agg including odds/benchmarks.
GRANT USAGE ON SCHEMA ml_shadow, core, agg TO vega_ml_writer, vega_ml_inference, vega_ml_evaluator;

GRANT SELECT ON ALL TABLES IN SCHEMA core, agg TO vega_ml_writer, vega_ml_inference, vega_ml_evaluator;
REVOKE ALL ON core.match_odds, core.footballdata_matches FROM vega_ml_writer, vega_ml_inference;

REVOKE ALL ON ALL TABLES IN SCHEMA ml_shadow FROM PUBLIC, vega_read;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA ml_shadow FROM PUBLIC, vega_read;

GRANT SELECT, INSERT ON
  ml_shadow.model_releases,
  ml_shadow.release_artifacts,
  ml_shadow.release_gate_results,
  ml_shadow.input_snapshots,
  ml_shadow.snapshot_sources,
  ml_shadow.release_events
TO vega_ml_writer;

GRANT UPDATE (scientific_status, permitted_uses) ON ml_shadow.model_releases TO vega_ml_writer;
GRANT USAGE, SELECT ON SEQUENCE ml_shadow.release_events_event_id_seq TO vega_ml_writer;

GRANT SELECT ON
  ml_shadow.model_releases,
  ml_shadow.release_artifacts,
  ml_shadow.release_gate_results,
  ml_shadow.input_snapshots,
  ml_shadow.snapshot_sources,
  ml_shadow.release_events
TO vega_ml_inference, vega_ml_evaluator;

-- Extend archive dependency discovery functions (134 / 141) to include ml_shadow so immutable
-- scientific evidence naming core.matches or core.competition_seasons can never be silently
-- orphaned by archive repairs.
CREATE OR REPLACE FUNCTION ops.archive_match_dependents(match_ids integer[])
RETURNS TABLE(match_id integer, dependency text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  ref record;
BEGIN
  IF match_ids IS NULL OR cardinality(match_ids) > 5000 THEN
    RAISE EXCEPTION 'archive_match_dependents takes at most 5000 match ids';
  END IF;
  FOR ref IN
    SELECT n.nspname AS schema_name, c.relname AS table_name, a.attname AS column_name
    FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname IN ('core', 'agg', 'ops', 'ml_shadow') AND c.relkind IN ('r', 'p') AND NOT c.relispartition
      AND a.attnum > 0 AND NOT a.attisdropped AND a.atttypid IN ('integer'::regtype, 'bigint'::regtype)
      AND (a.attname = 'match_id' OR a.attname LIKE '%\_match\_id' ESCAPE '\')
      AND NOT (n.nspname = 'core' AND c.relname = 'match_events')
    ORDER BY 1, 2, 3
  LOOP
    RETURN QUERY EXECUTE format('SELECT DISTINCT t.%I::integer, %L::text FROM %I.%I t WHERE t.%I = ANY($1)',
      ref.column_name, ref.schema_name || '.' || ref.table_name || '.' || ref.column_name,
      ref.schema_name, ref.table_name, ref.column_name) USING match_ids;
  END LOOP;
  FOR ref IN
    SELECT n.nspname AS schema_name, c.relname AS table_name
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname IN ('core', 'agg', 'ops', 'ml_shadow') AND c.relkind IN ('r', 'p') AND NOT c.relispartition
      AND EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'entity_type' AND NOT a.attisdropped)
      AND EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'entity_id' AND NOT a.attisdropped)
    ORDER BY 1, 2
  LOOP
    RETURN QUERY EXECUTE format(
      'SELECT DISTINCT t.entity_id::integer, %L::text FROM %I.%I t WHERE t.entity_type::text = ''match'' AND t.entity_id = ANY($1)',
      ref.schema_name || '.' || ref.table_name || '.entity_id', ref.schema_name, ref.table_name) USING match_ids;
  END LOOP;
  RETURN QUERY SELECT DISTINCT v.resource_id::integer, 'ops.resource_versions.resource_id'::text FROM ops.resource_versions v
    WHERE v.resource_kind::text = 'match' AND v.resource_id = ANY(match_ids);
  RETURN QUERY SELECT DISTINCT e.match_id::integer,
      'core.match_events.' || CASE WHEN e.event_type::text <> 'goal' THEN e.event_type::text ELSE 'enriched_goal' END
    FROM core.match_events e WHERE e.match_id = ANY(match_ids)
      AND (e.event_type::text <> 'goal' OR e.player_id IS NOT NULL OR e.related_player_id IS NOT NULL
           OR e.is_own_goal IS NOT NULL OR e.is_penalty IS NOT NULL OR e.period IS NOT NULL);
END $$;

REVOKE ALL ON FUNCTION ops.archive_match_dependents(integer[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.archive_match_dependents(integer[]) TO vega_collect;

CREATE OR REPLACE FUNCTION ops.archive_edition_dependents(edition_ids integer[], round_ids integer[])
RETURNS TABLE(kind text, id integer, dependency text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  ref record;
BEGIN
  IF cardinality(coalesce(edition_ids, '{}')) > 5000 OR cardinality(coalesce(round_ids, '{}')) > 5000 THEN
    RAISE EXCEPTION 'archive_edition_dependents takes at most 5000 ids of each kind';
  END IF;
  FOR ref IN
    SELECT n.nspname AS schema_name, c.relname AS table_name, a.attname AS column_name,
           CASE WHEN a.attname LIKE '%round\_id' ESCAPE '\' THEN 'round' ELSE 'edition' END AS kind
    FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname IN ('core', 'agg', 'ops', 'ml_shadow') AND c.relkind IN ('r', 'p') AND NOT c.relispartition
      AND a.attnum > 0 AND NOT a.attisdropped AND a.atttypid IN ('integer'::regtype, 'bigint'::regtype)
      AND (a.attname = 'competition_season_id' OR a.attname LIKE '%\_competition\_season\_id' ESCAPE '\'
           OR a.attname = 'round_id' OR a.attname LIKE '%\_round\_id' ESCAPE '\')
      AND NOT (n.nspname = 'core' AND c.relname = 'matches')
      AND NOT (n.nspname = 'core' AND c.relname = 'rounds' AND a.attname = 'competition_season_id')
    ORDER BY 1, 2, 3
  LOOP
    RETURN QUERY EXECUTE format('SELECT DISTINCT %L::text, t.%I::integer, %L::text FROM %I.%I t WHERE t.%I = ANY($1)',
      ref.kind, ref.column_name, ref.schema_name || '.' || ref.table_name || '.' || ref.column_name,
      ref.schema_name, ref.table_name, ref.column_name)
      USING CASE WHEN ref.kind = 'round' THEN round_ids ELSE edition_ids END;
  END LOOP;
  RETURN QUERY SELECT 'edition'::text, v.resource_id::integer, 'ops.resource_versions.resource_id'::text FROM ops.resource_versions v
    WHERE v.resource_kind::text = 'competition_season' AND v.resource_id = ANY(edition_ids);
  RETURN QUERY SELECT 'edition'::text, cs.id, 'core.competition_seasons.emblem_asset_id'::text FROM core.competition_seasons cs
    WHERE cs.id = ANY(edition_ids) AND cs.emblem_asset_id IS NOT NULL;
END $$;

REVOKE ALL ON FUNCTION ops.archive_edition_dependents(integer[], integer[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.archive_edition_dependents(integer[], integer[]) TO vega_collect;
