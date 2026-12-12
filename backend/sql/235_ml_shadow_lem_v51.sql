-- Vega-LEM v5.1 (signed release commit e510585) isolated ml_shadow sidecar tables
-- (Phase 2 / PRs 11-16 of the Vega-Prediction production integration architecture —
-- GPT-6.3 Astra §13.1-§13.5, §24).
--
-- Offline migration (references pre-existing ml_shadow.model_releases, ml_shadow.input_snapshots,
-- and ml_shadow.forecast_issues). Declares SET LOCAL lock_timeout = '3s' per Rule M1.
-- All 8 tables are strictly immutable (append-only roles + defensive BEFORE UPDATE OR DELETE
-- triggers), guarded by archive_removed_* triggers where match_id or (entity_type, entity_id)
-- appears, and completely isolated from vega_read (ZERO Read API exposure).
SET LOCAL lock_timeout = '3s';

-- ---------------------------------------------------------------------------
-- 1. Shot Predictions Sidecar (independent v4 xG & nested v5 PSxG; no realized goals)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.shot_predictions (
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  regime text NOT NULL CHECK (regime IN (
    'historical_asof',
    'production_frozen',
    'completed_match_serving'
  )),
  season_id smallint NOT NULL,
  match_id integer NOT NULL,
  event_key text NOT NULL CHECK (btrim(event_key) <> ''),
  shot_no smallint CHECK (shot_no IS NULL OR shot_no >= 0),
  team_id integer,
  shooter_id integer,
  goalkeeper_id integer,
  period_id smallint NOT NULL CHECK (period_id >= 1),
  event_at timestamptz,
  has_valid_gm102 boolean NOT NULL,
  is_on_target boolean NOT NULL,
  is_penalty boolean NOT NULL,
  xg double precision NOT NULL CHECK (xg >= 0.0 AND xg <= 1.0),
  psxg double precision CHECK (psxg IS NULL OR (psxg >= 0.0 AND psxg <= 1.0)),
  xg_recipe text NOT NULL CHECK (btrim(xg_recipe) <> ''),
  psxg_recipe text NOT NULL CHECK (btrim(psxg_recipe) <> ''),
  fit_end date,
  available_at timestamptz NOT NULL,
  identity_map_sha256 bytea NOT NULL CHECK (octet_length(identity_map_sha256) = 32),
  source_artifact_sha256 bytea NOT NULL CHECK (octet_length(source_artifact_sha256) = 32),
  quality_flags integer NOT NULL DEFAULT 0 CHECK (quality_flags >= 0),
  PRIMARY KEY (season_id, match_id, event_key, release_id, regime),
  -- Invalid post-shot goalmouth placements must remain NULL (Vega-LEM v5.1 contract).
  CHECK (has_valid_gm102 OR psxg IS NULL)
);

CREATE INDEX shot_predictions_release_match_idx
  ON ml_shadow.shot_predictions (release_id, regime, season_id, match_id);

CREATE INDEX shot_predictions_goalkeeper_idx
  ON ml_shadow.shot_predictions (release_id, regime, goalkeeper_id, season_id)
  WHERE goalkeeper_id IS NOT NULL;

CREATE TRIGGER archive_removed_match_id
  BEFORE INSERT OR UPDATE OF match_id ON ml_shadow.shot_predictions
  FOR EACH ROW WHEN (NEW.match_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'match_id');

CREATE TRIGGER reject_shot_predictions_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.shot_predictions
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 2. Gate A Ingestion Exclusions Audit (unresolved identities & coverage drops)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.ingestion_exclusions (
  exclusion_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  artifact_name text NOT NULL CHECK (btrim(artifact_name) <> ''),
  source_key text NOT NULL CHECK (btrim(source_key) <> ''),
  exclusion_reason text NOT NULL CHECK (btrim(exclusion_reason) <> ''),
  raw_entity_kind text NOT NULL CHECK (btrim(raw_entity_kind) <> ''),
  raw_entity_key text NOT NULL CHECK (btrim(raw_entity_key) <> ''),
  source_artifact_sha256 bytea NOT NULL CHECK (octet_length(source_artifact_sha256) = 32),
  recorded_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (release_id, artifact_name, source_key, exclusion_reason, raw_entity_kind, raw_entity_key)
);

CREATE INDEX ingestion_exclusions_release_idx
  ON ml_shadow.ingestion_exclusions (release_id, artifact_name, exclusion_reason);

CREATE TRIGGER reject_ingestion_exclusions_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.ingestion_exclusions
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 3. Goalkeeper Fisher-EB Match Evidence & Frozen-Prior Profiles (Astra §13.2)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.goalkeeper_match_evidence (
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  season_id smallint NOT NULL,
  match_id integer NOT NULL,
  goalkeeper_id integer NOT NULL,
  eligible_shots integer NOT NULL CHECK (eligible_shots >= 0),
  unattributed_shots integer NOT NULL DEFAULT 0 CHECK (unattributed_shots >= 0),
  penalty_policy text NOT NULL CHECK (penalty_policy IN ('exclude_penalties', 'include_penalties')),
  score_sum double precision NOT NULL,
  fisher_information double precision NOT NULL CHECK (fisher_information >= 0.0),
  score_variance double precision NOT NULL CHECK (score_variance >= 0.0),
  as_of timestamptz NOT NULL,
  source_hash bytea NOT NULL CHECK (octet_length(source_hash) = 32),
  PRIMARY KEY (release_id, season_id, match_id, goalkeeper_id, penalty_policy)
);

CREATE INDEX goalkeeper_match_evidence_gk_idx
  ON ml_shadow.goalkeeper_match_evidence (release_id, goalkeeper_id, as_of DESC);

CREATE TRIGGER archive_removed_match_id
  BEFORE INSERT OR UPDATE OF match_id ON ml_shadow.goalkeeper_match_evidence
  FOR EACH ROW WHEN (NEW.match_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'match_id');

CREATE TRIGGER reject_goalkeeper_match_evidence_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.goalkeeper_match_evidence
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

CREATE TABLE ml_shadow.goalkeeper_profiles (
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  snapshot_id uuid NOT NULL REFERENCES ml_shadow.input_snapshots(snapshot_id) ON DELETE RESTRICT,
  player_id integer NOT NULL,
  universe text NOT NULL CHECK (universe IN ('men', 'women', 'international_men', 'international_women')),
  role text NOT NULL DEFAULT 'goalkeeper' CHECK (role = 'goalkeeper'),
  eligible_shots integer NOT NULL CHECK (eligible_shots >= 0),
  effective_information double precision NOT NULL CHECK (effective_information >= 0.0),
  theta_raw double precision,
  theta_eb double precision NOT NULL,
  posterior_sd double precision NOT NULL CHECK (posterior_sd > 0.0),
  prior_id text NOT NULL CHECK (btrim(prior_id) <> ''),
  prior_precision double precision NOT NULL CHECK (prior_precision > 0.0),
  coverage_status text NOT NULL CHECK (coverage_status IN ('sufficient', 'low_information', 'unmeasured')),
  PRIMARY KEY (release_id, snapshot_id, player_id, universe)
);

CREATE TRIGGER reject_goalkeeper_profiles_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.goalkeeper_profiles
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 4. Distinct Player Contribution Estimands (Astra §13.3 — never conflated)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.player_contributions (
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  snapshot_id uuid NOT NULL REFERENCES ml_shadow.input_snapshots(snapshot_id) ON DELETE RESTRICT,
  player_id integer NOT NULL,
  club_spell_id text NOT NULL CHECK (btrim(club_spell_id) <> ''),
  role_group text NOT NULL CHECK (btrim(role_group) <> ''),
  metric_id text NOT NULL CHECK (metric_id IN (
    'lem_vaep_spadl',
    'lem_vaep_opponent_adjusted',
    'atomic_receiving_contribution',
    'reception_opportunity',
    'conditional_receiving_execution'
  )),
  eligible_actions integer NOT NULL CHECK (eligible_actions >= 0),
  eligible_minutes double precision CHECK (eligible_minutes IS NULL OR eligible_minutes >= 0.0),
  raw_value double precision,
  shrunken_value double precision NOT NULL,
  posterior_se double precision CHECK (posterior_se IS NULL OR posterior_se >= 0.0),
  unit text NOT NULL CHECK (btrim(unit) <> ''),
  denominator_kind text NOT NULL CHECK (btrim(denominator_kind) <> ''),
  estimated_opportunity double precision,
  conditional_execution_residual double precision,
  competition_scope text NOT NULL CHECK (btrim(competition_scope) <> ''),
  fixture_set_sha256 bytea NOT NULL CHECK (octet_length(fixture_set_sha256) = 32),
  is_strict_asof boolean NOT NULL,
  evidence_status text NOT NULL CHECK (evidence_status IN (
    'supported',
    'descriptive_research_only',
    'exploratory',
    'withheld'
  )),
  PRIMARY KEY (release_id, snapshot_id, player_id, club_spell_id, role_group, metric_id)
);

CREATE INDEX player_contributions_metric_idx
  ON ml_shadow.player_contributions (release_id, snapshot_id, metric_id, role_group);

CREATE TRIGGER reject_player_contributions_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.player_contributions
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 5. Family A & Family B Representation Snapshots (Astra §13.4)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.representation_snapshots (
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  family text NOT NULL CHECK (family IN ('A', 'B')),
  as_of_utc timestamptz NOT NULL,
  entity_type text NOT NULL CHECK (entity_type IN ('player', 'club_role')),
  entity_id integer NOT NULL,
  role_group text NOT NULL CHECK (btrim(role_group) <> ''),
  occupancy_vec double precision[] NOT NULL CHECK (array_length(occupancy_vec, 1) = 16),
  choice_vec double precision[] NOT NULL CHECK (array_length(choice_vec, 1) = 8),
  state_prob_vec double precision[] NOT NULL CHECK (array_length(state_prob_vec, 1) = 16),
  exec_vec double precision[] NOT NULL CHECK (array_length(exec_vec, 1) = 16),
  exec_per_100 double precision NOT NULL,
  n_actions_prior integer NOT NULL CHECK (n_actions_prior >= 0),
  posterior_se_bound double precision NOT NULL CHECK (posterior_se_bound >= 0.0),
  coverage_status text NOT NULL CHECK (btrim(coverage_status) <> ''),
  role_vintage date NOT NULL,
  encoder_version text NOT NULL CHECK (btrim(encoder_version) <> ''),
  encoder_train_end date,
  basis_fit_end date,
  baseline_fit_end date,
  latest_source_event_utc timestamptz NOT NULL,
  artifact_sha256 bytea NOT NULL CHECK (octet_length(artifact_sha256) = 32),
  contribution_sha256 bytea NOT NULL CHECK (octet_length(contribution_sha256) = 32),
  PRIMARY KEY (release_id, family, as_of_utc, entity_type, entity_id, role_group),
  CHECK (latest_source_event_utc <= as_of_utc),
  CHECK (role_vintage <= (as_of_utc AT TIME ZONE 'UTC')::date),
  CHECK (basis_fit_end IS NULL OR basis_fit_end < (as_of_utc AT TIME ZONE 'UTC')::date),
  CHECK (baseline_fit_end IS NULL OR baseline_fit_end < (as_of_utc AT TIME ZONE 'UTC')::date),
  CHECK (encoder_train_end IS NULL OR encoder_train_end < (as_of_utc AT TIME ZONE 'UTC')::date),
  -- Never backdate Family B neural hazard representations to pre-2026 Family A dates.
  CHECK (family <> 'B' OR (as_of_utc AT TIME ZONE 'UTC')::date >= DATE '2026-03-31')
);

CREATE INDEX representation_snapshots_lookup_idx
  ON ml_shadow.representation_snapshots (release_id, family, entity_type, entity_id, role_group, as_of_utc DESC);

CREATE TRIGGER archive_removed_entity_id
  BEFORE INSERT OR UPDATE OF entity_type, entity_id ON ml_shadow.representation_snapshots
  FOR EACH ROW WHEN (NEW.entity_type::text = 'match')
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'entity_id');

CREATE TRIGGER reject_representation_snapshots_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.representation_snapshots
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 6. Offline Exact Similarity Neighbors for Tactical Atlas (PR 15)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.similarity_neighbors (
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  snapshot_id uuid NOT NULL REFERENCES ml_shadow.input_snapshots(snapshot_id) ON DELETE RESTRICT,
  family text NOT NULL CHECK (family IN ('A', 'B', 'embedding_1024')),
  anchor_entity_kind text NOT NULL CHECK (anchor_entity_kind IN ('player', 'club_role')),
  anchor_entity_id integer NOT NULL,
  role_group text NOT NULL CHECK (btrim(role_group) <> ''),
  neighbor_rank smallint NOT NULL CHECK (neighbor_rank >= 1),
  neighbor_entity_id integer NOT NULL,
  cosine_similarity double precision NOT NULL CHECK (cosine_similarity >= -1.000001 AND cosine_similarity <= 1.000001),
  role_compatible boolean NOT NULL DEFAULT true,
  coverage_tier text NOT NULL CHECK (btrim(coverage_tier) <> ''),
  source_embedding_sha256 bytea NOT NULL CHECK (octet_length(source_embedding_sha256) = 32),
  PRIMARY KEY (release_id, snapshot_id, family, anchor_entity_kind, anchor_entity_id, role_group, neighbor_rank),
  CHECK (anchor_entity_id <> neighbor_entity_id)
);

CREATE INDEX similarity_neighbors_anchor_idx
  ON ml_shadow.similarity_neighbors (release_id, snapshot_id, family, anchor_entity_kind, anchor_entity_id, neighbor_rank);

CREATE TRIGGER reject_similarity_neighbors_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.similarity_neighbors
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 7. LiveWP v2.1 Checkpoints (Arm 4 primary / Arm 5 shadow; REPLAY_ONLY default)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.live_probability_checkpoints (
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  season_id smallint NOT NULL,
  match_id integer NOT NULL,
  arm text NOT NULL CHECK (arm IN ('1', '4', '5')),
  checkpoint_id text NOT NULL CHECK (btrim(checkpoint_id) <> ''),
  event_revision integer NOT NULL CHECK (event_revision >= 0),
  serving_status text NOT NULL DEFAULT 'replay_only' CHECK (serving_status IN ('replay_only', 'shadow', 'primary_live')),
  period_id smallint NOT NULL CHECK (period_id IN (1, 2)),
  checkpoint_at timestamptz NOT NULL,
  requested_match_minute double precision NOT NULL CHECK (requested_match_minute >= 0.0),
  last_event_seq integer NOT NULL CHECK (last_event_seq >= 0),
  latest_event_received_at timestamptz NOT NULL,
  input_state_sha256 bytea NOT NULL CHECK (octet_length(input_state_sha256) = 32),
  prematch_issue_id uuid REFERENCES ml_shadow.forecast_issues(issue_id) ON DELETE RESTRICT,
  home_score smallint NOT NULL CHECK (home_score >= 0),
  away_score smallint NOT NULL CHECK (away_score >= 0),
  red_cards_home smallint NOT NULL DEFAULT 0 CHECK (red_cards_home BETWEEN 0 AND 5),
  red_cards_away smallint NOT NULL DEFAULT 0 CHECK (red_cards_away BETWEEN 0 AND 5),
  active_xi_hash bytea NOT NULL CHECK (octet_length(active_xi_hash) = 32),
  p_home double precision NOT NULL CHECK (p_home >= 0.0 AND p_home <= 1.0),
  p_draw double precision NOT NULL CHECK (p_draw >= 0.0 AND p_draw <= 1.0),
  p_away double precision NOT NULL CHECK (p_away >= 0.0 AND p_away <= 1.0),
  remaining_home_rate double precision NOT NULL CHECK (remaining_home_rate >= 0.0),
  remaining_away_rate double precision NOT NULL CHECK (remaining_away_rate >= 0.0),
  coverage_status text NOT NULL CHECK (coverage_status IN ('ok', 'degraded', 'fallback_inplay')),
  fallback_reason text,
  PRIMARY KEY (release_id, season_id, match_id, arm, checkpoint_id, event_revision),
  CHECK (abs((p_home + p_draw + p_away) - 1.0) <= 1e-6),
  -- Arm 5 is permanently shadow/replay-only; never primary_live (Astra §13.5).
  CHECK (arm <> '5' OR serving_status <> 'primary_live')
);

CREATE INDEX live_probability_checkpoints_match_idx
  ON ml_shadow.live_probability_checkpoints (season_id, match_id, arm, checkpoint_at DESC);

CREATE TRIGGER archive_removed_match_id
  BEFORE INSERT OR UPDATE OF match_id ON ml_shadow.live_probability_checkpoints
  FOR EACH ROW WHEN (NEW.match_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'match_id');

CREATE TRIGGER reject_live_probability_checkpoints_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.live_probability_checkpoints
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 8. Least-Privilege Grants (ZERO vega_read access; append-only vega_ml_writer)
-- ---------------------------------------------------------------------------

REVOKE ALL ON
  ml_shadow.shot_predictions,
  ml_shadow.ingestion_exclusions,
  ml_shadow.goalkeeper_match_evidence,
  ml_shadow.goalkeeper_profiles,
  ml_shadow.player_contributions,
  ml_shadow.representation_snapshots,
  ml_shadow.similarity_neighbors,
  ml_shadow.live_probability_checkpoints
FROM PUBLIC, vega_read, vega_collect, vega_calc;

REVOKE ALL ON SEQUENCE
  ml_shadow.ingestion_exclusions_exclusion_id_seq
FROM PUBLIC, vega_read, vega_collect, vega_calc, vega_ml_inference, vega_ml_evaluator;

GRANT SELECT, INSERT ON
  ml_shadow.shot_predictions,
  ml_shadow.ingestion_exclusions,
  ml_shadow.goalkeeper_match_evidence,
  ml_shadow.goalkeeper_profiles,
  ml_shadow.player_contributions,
  ml_shadow.representation_snapshots,
  ml_shadow.similarity_neighbors,
  ml_shadow.live_probability_checkpoints
TO vega_ml_writer;

GRANT USAGE, SELECT ON SEQUENCE
  ml_shadow.ingestion_exclusions_exclusion_id_seq
TO vega_ml_writer;

GRANT SELECT ON
  ml_shadow.shot_predictions,
  ml_shadow.ingestion_exclusions,
  ml_shadow.goalkeeper_match_evidence,
  ml_shadow.goalkeeper_profiles,
  ml_shadow.player_contributions,
  ml_shadow.representation_snapshots,
  ml_shadow.similarity_neighbors,
  ml_shadow.live_probability_checkpoints
TO vega_ml_inference, vega_ml_evaluator;
