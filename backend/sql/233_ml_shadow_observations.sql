-- Append-only fixture schedule revision history and lineup publication/receipt timeline
-- (Phase 1 / PR 5 of the Vega-Prediction production integration architecture — Astra §12.4, §24).
--
-- Strictly additive (-- vega:online): creates two immutable append-only tables in ml_shadow with
-- zero foreign keys onto pre-existing tables (archive_removed_* triggers guard match_id and
-- competition_season_id without taking locks on core.*). Captures exact kickoff precision
-- ('exact', 'date_only', 'missing' — never fabricating midnight UTC) and dual lineup timestamps
-- (published_at vs received_at) for strict T-60 / J-2 as-of admissibility.
-- vega:online
SET LOCAL lock_timeout = '3s';

CREATE TABLE ml_shadow.fixture_schedule_revisions (
  revision_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  season_id smallint NOT NULL,
  match_id integer NOT NULL,
  competition_season_id integer,
  schedule_revision integer NOT NULL CHECK (schedule_revision >= 1),
  source text NOT NULL CHECK (btrim(source) <> ''),
  status text NOT NULL CHECK (btrim(status) <> ''),
  match_date date,
  scheduled_kickoff_at timestamptz,
  kickoff_precision text NOT NULL CHECK (kickoff_precision IN ('exact', 'date_only', 'missing')),
  home_team_id integer,
  away_team_id integer,
  schedule_hash bytea NOT NULL CHECK (octet_length(schedule_hash) = 32),
  observed_at timestamptz NOT NULL,
  received_at timestamptz NOT NULL DEFAULT now(),
  source_snapshot_id uuid,
  UNIQUE (season_id, match_id, schedule_revision),
  CHECK (
    (kickoff_precision = 'exact' AND scheduled_kickoff_at IS NOT NULL)
    OR (kickoff_precision = 'date_only' AND scheduled_kickoff_at IS NULL AND match_date IS NOT NULL)
    OR (kickoff_precision = 'missing' AND scheduled_kickoff_at IS NULL)
  )
);

CREATE INDEX fixture_schedule_revisions_match_latest_idx
  ON ml_shadow.fixture_schedule_revisions (season_id, match_id, schedule_revision DESC);

CREATE INDEX fixture_schedule_revisions_asof_idx
  ON ml_shadow.fixture_schedule_revisions (season_id, match_id, received_at DESC, schedule_revision DESC);

CREATE INDEX fixture_schedule_revisions_kickoff_idx
  ON ml_shadow.fixture_schedule_revisions (scheduled_kickoff_at, season_id, match_id)
  WHERE scheduled_kickoff_at IS NOT NULL;

CREATE TRIGGER archive_removed_match_id
  BEFORE INSERT OR UPDATE OF match_id ON ml_shadow.fixture_schedule_revisions
  FOR EACH ROW WHEN (NEW.match_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'match_id');

CREATE TRIGGER archive_removed_competition_season_id
  BEFORE INSERT OR UPDATE OF competition_season_id ON ml_shadow.fixture_schedule_revisions
  FOR EACH ROW WHEN (NEW.competition_season_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('edition', 'competition_season_id');

CREATE TRIGGER reject_fixture_schedule_revisions_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.fixture_schedule_revisions
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

CREATE TABLE ml_shadow.lineup_observations (
  observation_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  season_id smallint NOT NULL,
  match_id integer NOT NULL,
  team_id integer NOT NULL,
  source_revision integer NOT NULL CHECK (source_revision >= 1),
  source text NOT NULL DEFAULT 'pitchapi' CHECK (btrim(source) <> ''),
  observed_at timestamptz NOT NULL,
  published_at timestamptz,
  received_at timestamptz NOT NULL DEFAULT now(),
  confirmation_status text NOT NULL CHECK (confirmation_status IN (
    'predicted',
    'probable',
    'unconfirmed',
    'confirmed',
    'unavailable'
  )),
  starter_ids integer[] NOT NULL DEFAULT '{}'::integer[],
  bench_ids integer[] NOT NULL DEFAULT '{}'::integer[],
  lineup_hash bytea NOT NULL CHECK (octet_length(lineup_hash) = 32),
  source_snapshot_id uuid,
  UNIQUE (season_id, match_id, team_id, source_revision)
);

CREATE INDEX lineup_observations_asof_idx
  ON ml_shadow.lineup_observations (season_id, match_id, team_id, received_at DESC, source_revision DESC);

CREATE INDEX lineup_observations_match_latest_idx
  ON ml_shadow.lineup_observations (season_id, match_id, team_id, source_revision DESC);

CREATE TRIGGER archive_removed_match_id
  BEFORE INSERT OR UPDATE OF match_id ON ml_shadow.lineup_observations
  FOR EACH ROW WHEN (NEW.match_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'match_id');

CREATE TRIGGER reject_lineup_observations_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.lineup_observations
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

REVOKE ALL ON ml_shadow.fixture_schedule_revisions, ml_shadow.lineup_observations FROM PUBLIC, vega_read;
REVOKE ALL ON SEQUENCE
  ml_shadow.fixture_schedule_revisions_revision_id_seq,
  ml_shadow.lineup_observations_observation_id_seq
FROM PUBLIC, vega_read;

-- Allow vega_collect (ingestion worker) and vega_ml_writer append-only INSERT/SELECT strictly on
-- these two observation tables (zero UPDATE/DELETE/TRUNCATE, zero access to other ml_shadow tables
-- for vega_collect).
GRANT USAGE ON SCHEMA ml_shadow TO vega_collect;
GRANT SELECT, INSERT ON
  ml_shadow.fixture_schedule_revisions,
  ml_shadow.lineup_observations
TO vega_ml_writer, vega_collect;
GRANT USAGE, SELECT ON SEQUENCE
  ml_shadow.fixture_schedule_revisions_revision_id_seq,
  ml_shadow.lineup_observations_observation_id_seq
TO vega_ml_writer, vega_collect;

GRANT SELECT ON
  ml_shadow.fixture_schedule_revisions,
  ml_shadow.lineup_observations
TO vega_ml_inference, vega_ml_evaluator;
