-- Score Vega v12 Pure-A0 Shadow Challenger (Astra §16, PR 22) & Multi-Dimensional Scouting
-- Evidence Profiles + Observed Market Context (Astra §17, PR 19) in isolated ml_shadow schema.
--
-- Offline migration (references pre-existing ml_shadow.model_releases and
-- ml_shadow.input_snapshots). Declares SET LOCAL lock_timeout = '3s' per Rule M1.
-- All 3 tables are strictly immutable (append-only roles + BEFORE UPDATE OR DELETE triggers)
-- and completely isolated from vega_read (ZERO Read API exposure).
SET LOCAL lock_timeout = '3s';

-- ---------------------------------------------------------------------------
-- 1. Score Vega v12 Challenger Arms (Temporally Cross-Fitted Innovations, §16)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.player_ability_candidates (
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  snapshot_id uuid NOT NULL REFERENCES ml_shadow.input_snapshots(snapshot_id) ON DELETE RESTRICT,
  season_id smallint NOT NULL,
  player_id integer NOT NULL,
  arm text NOT NULL CHECK (arm IN (
    'v11_incumbent',
    'v12_a_lem',
    'v12_b_pure_a0',
    'v12_c_joint',
    'v12_d_atomic_research',
    'gk_v5_fisher'
  )),
  role_group text NOT NULL CHECK (btrim(role_group) <> ''),
  as_of timestamptz NOT NULL,
  own_11 double precision NOT NULL,
  raw_signal_z double precision,
  expected_past_z double precision,
  innovation_e double precision NOT NULL DEFAULT 0.0,
  reliability_r double precision NOT NULL DEFAULT 0.0 CHECK (reliability_r >= 0.0 AND reliability_r <= 1.0),
  scale_s double precision NOT NULL DEFAULT 1.0 CHECK (scale_s > 0.0),
  gamma_r double precision NOT NULL DEFAULT 0.0,
  own_12 double precision NOT NULL,
  uncertainty_sd double precision NOT NULL CHECK (uncertainty_sd >= 0.0),
  effective_exposure double precision NOT NULL CHECK (effective_exposure >= 0.0),
  -- Enforces pure A0 player-state inputs (zero legacy A3 offsets or betting odds).
  is_pure_a0 boolean NOT NULL DEFAULT true CHECK (is_pure_a0 = true),
  -- Enforces Astra §16.1: GK challenger replaces v11 save evidence rather than double-counting saves.
  gk_replaces_v11_save_evidence boolean NOT NULL DEFAULT false,
  -- Enforces Astra §16.3: Model 3 contributes zero destination-specific bonus to universal Score Vega.
  has_m3_destination_bonus boolean NOT NULL DEFAULT false CHECK (has_m3_destination_bonus = false),
  fallback_reason text,
  component_weights jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(component_weights) = 'object'),
  PRIMARY KEY (release_id, snapshot_id, season_id, player_id, arm),
  -- Missing unsupported evidence MUST produce exact zero innovation (exact v11 fallback parity).
  CHECK (fallback_reason IS NULL OR (innovation_e = 0.0 AND own_12 = own_11)),
  -- GK challenger arm must apply only to goalkeepers and explicitly replace v11 save evidence.
  CHECK (arm <> 'gk_v5_fisher' OR (role_group = 'GK' AND gk_replaces_v11_save_evidence = true))
);

CREATE INDEX player_ability_candidates_lookup_idx
  ON ml_shadow.player_ability_candidates (release_id, season_id, arm, role_group, as_of DESC);

CREATE TRIGGER reject_player_ability_candidates_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.player_ability_candidates
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 2. Multi-Dimensional Scouting Evidence Profiles (Astra §17.1-§17.2)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.scouting_profiles (
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  snapshot_id uuid NOT NULL REFERENCES ml_shadow.input_snapshots(snapshot_id) ON DELETE RESTRICT,
  season_id smallint NOT NULL,
  player_id integer NOT NULL,
  role_group text NOT NULL CHECK (btrim(role_group) <> ''),
  as_of timestamptz NOT NULL,
  ability_percentile double precision CHECK (
    ability_percentile IS NULL OR (ability_percentile >= 0.0 AND ability_percentile <= 100.0)
  ),
  ability_uncertainty_sd double precision CHECK (
    ability_uncertainty_sd IS NULL OR ability_uncertainty_sd >= 0.0
  ),
  recent_minutes double precision NOT NULL CHECK (recent_minutes >= 0.0),
  historical_minutes double precision NOT NULL CHECK (historical_minutes >= 0.0),
  opp_adjusted_contribution double precision,
  -- Strictly descriptive Atomic receiving contribution (receiving execution skill withdrawn in M1 v5.1).
  atomic_receiving_contribution double precision,
  evidence_coverage double precision NOT NULL CHECK (evidence_coverage >= 0.0 AND evidence_coverage <= 1.0),
  availability_ratio double precision CHECK (
    availability_ratio IS NULL OR (availability_ratio >= 0.0 AND availability_ratio <= 1.0)
  ),
  age_years double precision CHECK (age_years IS NULL OR age_years > 0.0),
  dimensions_json jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(dimensions_json) = 'object'),
  -- Astra §17.2: AI-generated recommended transfer fee is unsupported and prohibited.
  ai_recommended_fee_prohibited boolean NOT NULL DEFAULT true CHECK (ai_recommended_fee_prohibited = true),
  PRIMARY KEY (release_id, snapshot_id, season_id, player_id)
);

CREATE INDEX scouting_profiles_role_idx
  ON ml_shadow.scouting_profiles (release_id, season_id, role_group, ability_percentile DESC);

CREATE TRIGGER reject_scouting_profiles_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.scouting_profiles
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 3. Separately Dated Observed Market Context (strict d-7 cutoff, Astra §17.1)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.player_market_context (
  snapshot_id uuid NOT NULL REFERENCES ml_shadow.input_snapshots(snapshot_id) ON DELETE RESTRICT,
  player_id integer NOT NULL,
  as_of_date date NOT NULL,
  valuation_as_of_date date,
  observed_market_value_eur bigint CHECK (
    observed_market_value_eur IS NULL OR observed_market_value_eur >= 0
  ),
  contract_expires_on date,
  source_name text NOT NULL CHECK (btrim(source_name) <> ''),
  source_coverage double precision NOT NULL CHECK (source_coverage >= 0.0 AND source_coverage <= 1.0),
  -- Strictly observed external valuations; never AI-estimated fair transfer fees.
  observed_only boolean NOT NULL DEFAULT true CHECK (observed_only = true),
  source_sha256 bytea NOT NULL CHECK (octet_length(source_sha256) = 32),
  PRIMARY KEY (snapshot_id, player_id, as_of_date, source_name),
  -- Gate B strict d-7 valuation cutoff policy.
  CHECK (valuation_as_of_date IS NULL OR valuation_as_of_date <= (as_of_date - 7))
);

CREATE INDEX player_market_context_player_idx
  ON ml_shadow.player_market_context (player_id, as_of_date DESC);

CREATE TRIGGER reject_player_market_context_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.player_market_context
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 4. Least-Privilege Grants (ZERO vega_read access; append-only vega_ml_writer)
-- ---------------------------------------------------------------------------

REVOKE ALL ON
  ml_shadow.player_ability_candidates,
  ml_shadow.scouting_profiles,
  ml_shadow.player_market_context
FROM PUBLIC, vega_read, vega_collect, vega_calc;

GRANT SELECT, INSERT ON
  ml_shadow.player_ability_candidates,
  ml_shadow.scouting_profiles,
  ml_shadow.player_market_context
TO vega_ml_writer;

GRANT SELECT ON
  ml_shadow.player_ability_candidates,
  ml_shadow.scouting_profiles,
  ml_shadow.player_market_context
TO vega_ml_inference, vega_ml_evaluator;
