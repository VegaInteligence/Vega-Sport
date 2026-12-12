-- Immutable 2027 H1 prospective forecast ledger and separately permissioned outcome/benchmark
-- evaluation tables (Phase 1 / PR 6 of the Vega-Prediction production integration architecture —
-- GPT-6.3 Astra §12.1–§12.7, §18.4, §24).
--
-- Intentionally omits `-- vega:online` because foreign keys reference pre-existing tables in
-- `ml_shadow` (`model_releases`, `input_snapshots` from 232). Declares `SET LOCAL lock_timeout`
-- per Rule M1. Enforces database-level immutability (roles + defensive triggers) and strict
-- ZERO-ODDS / evaluator privilege separation: `vega_ml_inference` and `vega_ml_writer` receive
-- ZERO privileges on outcomes, bookmaker odds, external benchmark predictions, or evaluations;
-- `vega_read` receives ZERO privileges on `ml_shadow`.
SET LOCAL lock_timeout = '3s';

-- ---------------------------------------------------------------------------
-- 1. Prospective Forecast Ledger (append-only, immutable)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.forecast_opportunities (
  opportunity_id uuid PRIMARY KEY,
  experiment_id uuid NOT NULL,
  season_id smallint NOT NULL,
  match_id integer NOT NULL,
  competition_id integer NOT NULL,
  universe text NOT NULL CHECK (universe IN (
    'men',
    'women',
    'international_men',
    'international_women'
  )),
  schedule_revision integer NOT NULL CHECK (schedule_revision >= 1),
  scheduled_kickoff_at timestamptz NOT NULL,
  horizon text NOT NULL CHECK (horizon IN ('J2', 'T60')),
  opportunity_kind text NOT NULL DEFAULT 'primary' CHECK (opportunity_kind IN (
    'primary',
    'supplemental_confirmed_xi'
  )),
  target_issue_at timestamptz NOT NULL,
  window_open_at timestamptz NOT NULL,
  registered_at timestamptz NOT NULL DEFAULT now(),
  eligibility_rule_sha256 bytea NOT NULL CHECK (octet_length(eligibility_rule_sha256) = 32),
  schedule_snapshot_sha256 bytea NOT NULL CHECK (octet_length(schedule_snapshot_sha256) = 32),
  parent_opportunity_id uuid REFERENCES ml_shadow.forecast_opportunities(opportunity_id) ON DELETE RESTRICT,
  UNIQUE (experiment_id, season_id, match_id, schedule_revision, horizon, opportunity_kind),
  CHECK (window_open_at <= target_issue_at AND target_issue_at <= scheduled_kickoff_at)
);

CREATE INDEX forecast_opportunities_due_idx
  ON ml_shadow.forecast_opportunities (experiment_id, horizon, target_issue_at, opportunity_id);

CREATE INDEX forecast_opportunities_match_idx
  ON ml_shadow.forecast_opportunities (season_id, match_id, schedule_revision DESC, horizon);

CREATE TRIGGER archive_removed_match_id
  BEFORE INSERT OR UPDATE OF match_id ON ml_shadow.forecast_opportunities
  FOR EACH ROW WHEN (NEW.match_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'match_id');

CREATE TRIGGER reject_forecast_opportunities_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.forecast_opportunities
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

CREATE TABLE ml_shadow.forecast_issues (
  issue_id uuid PRIMARY KEY,
  opportunity_id uuid NOT NULL REFERENCES ml_shadow.forecast_opportunities(opportunity_id) ON DELETE RESTRICT,
  system_id text NOT NULL CHECK (btrim(system_id) <> ''),
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  input_snapshot_id uuid NOT NULL REFERENCES ml_shadow.input_snapshots(snapshot_id) ON DELETE RESTRICT,
  issued_at timestamptz NOT NULL,
  computed_at timestamptz NOT NULL,
  latest_observation_at timestamptz NOT NULL,
  latest_available_at timestamptz NOT NULL,
  recorded_at timestamptz NOT NULL DEFAULT now(),
  filter_state_sha256 bytea NOT NULL CHECK (octet_length(filter_state_sha256) = 32),
  filter_state_uri text NOT NULL CHECK (btrim(filter_state_uri) <> ''),
  calibration_sha256 bytea NOT NULL CHECK (octet_length(calibration_sha256) = 32),
  feature_vector_sha256 bytea NOT NULL CHECK (octet_length(feature_vector_sha256) = 32),
  input_manifest_sha256 bytea NOT NULL CHECK (octet_length(input_manifest_sha256) = 32),
  home_xi_status text NOT NULL CHECK (home_xi_status IN (
    'excluded_j2',
    'confirmed',
    'fallback_missing',
    'probable',
    'unconfirmed',
    'unavailable'
  )),
  away_xi_status text NOT NULL CHECK (away_xi_status IN (
    'excluded_j2',
    'confirmed',
    'fallback_missing',
    'probable',
    'unconfirmed',
    'unavailable'
  )),
  home_xi_published_at timestamptz,
  away_xi_published_at timestamptz,
  home_xi_received_at timestamptz,
  away_xi_received_at timestamptz,
  lineup_snapshot_sha256 bytea NOT NULL CHECK (octet_length(lineup_snapshot_sha256) = 32),
  fallback_code text,
  fallback_model_id text,
  coverage_flags integer NOT NULL DEFAULT 0 CHECK (coverage_flags >= 0),
  missing_sources text[] NOT NULL DEFAULT '{}'::text[],
  grid_payload bytea NOT NULL,
  grid_sha256 bytea NOT NULL CHECK (octet_length(grid_sha256) = 32),
  grid_format text NOT NULL CHECK (grid_format = 'float64_le'),
  grid_rows smallint NOT NULL CHECK (grid_rows IN (11, 17)),
  grid_cols smallint NOT NULL CHECK (grid_cols IN (11, 17) AND grid_cols = grid_rows),
  tail_policy text NOT NULL CHECK (tail_policy IN ('truncate_and_renormalize', 'tail_bin_lumped')),
  axis_order text NOT NULL CHECK (axis_order = 'row_major_home_away'),
  p_home double precision NOT NULL CHECK (p_home >= 0.0 AND p_home <= 1.0),
  p_draw double precision NOT NULL CHECK (p_draw >= 0.0 AND p_draw <= 1.0),
  p_away double precision NOT NULL CHECK (p_away >= 0.0 AND p_away <= 1.0),
  p_over_25 double precision NOT NULL CHECK (p_over_25 >= 0.0 AND p_over_25 <= 1.0),
  p_btts double precision NOT NULL CHECK (p_btts >= 0.0 AND p_btts <= 1.0),
  expected_home_goals double precision NOT NULL CHECK (expected_home_goals >= 0.0),
  expected_away_goals double precision NOT NULL CHECK (expected_away_goals >= 0.0),
  record_sha256 bytea NOT NULL UNIQUE CHECK (octet_length(record_sha256) = 32),
  idempotency_key text NOT NULL UNIQUE CHECK (btrim(idempotency_key) <> ''),
  writer_version text NOT NULL CHECK (btrim(writer_version) <> ''),
  -- Primary uniqueness intentionally excludes release_id so a replacement release can never
  -- issue a second primary forecast for the same opportunity (Astra §12.2).
  UNIQUE (opportunity_id, system_id),
  CHECK (octet_length(grid_payload) = grid_rows * grid_cols * 8),
  CHECK (abs((p_home + p_draw + p_away) - 1.0) <= 1e-6),
  CHECK (latest_observation_at <= issued_at AND latest_available_at <= issued_at)
);

CREATE INDEX forecast_issues_system_issued_idx
  ON ml_shadow.forecast_issues (system_id, issued_at DESC, issue_id);

CREATE INDEX forecast_issues_release_idx
  ON ml_shadow.forecast_issues (release_id, recorded_at DESC);

CREATE TRIGGER reject_forecast_issues_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.forecast_issues
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

CREATE TABLE ml_shadow.forecast_attempts (
  attempt_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  opportunity_id uuid NOT NULL REFERENCES ml_shadow.forecast_opportunities(opportunity_id) ON DELETE RESTRICT,
  system_id text NOT NULL CHECK (btrim(system_id) <> ''),
  release_id uuid REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  worker_id text NOT NULL CHECK (btrim(worker_id) <> ''),
  attempt_no integer NOT NULL CHECK (attempt_no >= 1),
  started_at timestamptz NOT NULL,
  finished_at timestamptz NOT NULL,
  duration_ms integer NOT NULL CHECK (duration_ms >= 0),
  outcome text NOT NULL CHECK (outcome IN (
    'issued',
    'duplicate_noop',
    'fallback_issued',
    'skipped',
    'failed'
  )),
  error_code text,
  issue_id uuid REFERENCES ml_shadow.forecast_issues(issue_id) ON DELETE RESTRICT,
  CHECK (finished_at >= started_at)
);

CREATE INDEX forecast_attempts_opportunity_idx
  ON ml_shadow.forecast_attempts (opportunity_id, system_id, started_at DESC, attempt_id DESC);

CREATE TRIGGER reject_forecast_attempts_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.forecast_attempts
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

CREATE TABLE ml_shadow.forecast_opportunity_events (
  event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  opportunity_id uuid NOT NULL REFERENCES ml_shadow.forecast_opportunities(opportunity_id) ON DELETE RESTRICT,
  event_type text NOT NULL CHECK (event_type IN (
    'registered',
    'missed',
    'postponed',
    'cancelled',
    'superseded_schedule',
    'replaced_by',
    'late_confirmed_xi_received',
    'non_exact_kickoff_excluded'
  )),
  replacement_opportunity_id uuid REFERENCES ml_shadow.forecast_opportunities(opportunity_id) ON DELETE RESTRICT,
  reason_code text NOT NULL CHECK (btrim(reason_code) <> ''),
  recorded_at timestamptz NOT NULL DEFAULT now(),
  evidence_sha256 bytea NOT NULL CHECK (octet_length(evidence_sha256) = 32)
);

CREATE INDEX forecast_opportunity_events_opp_idx
  ON ml_shadow.forecast_opportunity_events (opportunity_id, recorded_at DESC, event_id DESC);

CREATE TRIGGER reject_forecast_opportunity_events_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.forecast_opportunity_events
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 2. Separately Permissioned Outcomes, Benchmarks & Evaluations (vega_ml_evaluator ONLY)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.match_outcomes (
  outcome_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  season_id smallint NOT NULL,
  match_id integer NOT NULL,
  outcome_revision integer NOT NULL CHECK (outcome_revision >= 1),
  source text NOT NULL CHECK (btrim(source) <> ''),
  status text NOT NULL CHECK (status IN ('finished', 'postponed', 'cancelled', 'abandoned', 'awarded')),
  home_goals_90 smallint CHECK (home_goals_90 IS NULL OR home_goals_90 >= 0),
  away_goals_90 smallint CHECK (away_goals_90 IS NULL OR away_goals_90 >= 0),
  regulation_complete boolean NOT NULL DEFAULT false,
  observed_at timestamptz NOT NULL,
  recorded_at timestamptz NOT NULL DEFAULT now(),
  source_hash bytea NOT NULL CHECK (octet_length(source_hash) = 32),
  UNIQUE (season_id, match_id, outcome_revision),
  CHECK (
    NOT regulation_complete
    OR (status = 'finished' AND home_goals_90 IS NOT NULL AND away_goals_90 IS NOT NULL)
  )
);

CREATE INDEX match_outcomes_latest_idx
  ON ml_shadow.match_outcomes (season_id, match_id, outcome_revision DESC);

CREATE TRIGGER archive_removed_match_id
  BEFORE INSERT OR UPDATE OF match_id ON ml_shadow.match_outcomes
  FOR EACH ROW WHEN (NEW.match_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'match_id');

CREATE TRIGGER reject_match_outcomes_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.match_outcomes
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

CREATE TABLE ml_shadow.forecast_benchmark_odds (
  benchmark_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  season_id smallint NOT NULL,
  match_id integer NOT NULL,
  horizon text NOT NULL CHECK (horizon IN ('J2', 'T60', 'closing')),
  bookmaker text NOT NULL CHECK (btrim(bookmaker) <> ''),
  captured_at timestamptz NOT NULL,
  odds_home double precision NOT NULL CHECK (odds_home > 1.0),
  odds_draw double precision NOT NULL CHECK (odds_draw > 1.0),
  odds_away double precision NOT NULL CHECK (odds_away > 1.0),
  p_home_novig double precision NOT NULL CHECK (p_home_novig > 0.0 AND p_home_novig < 1.0),
  p_draw_novig double precision NOT NULL CHECK (p_draw_novig > 0.0 AND p_draw_novig < 1.0),
  p_away_novig double precision NOT NULL CHECK (p_away_novig > 0.0 AND p_away_novig < 1.0),
  overround double precision NOT NULL CHECK (overround > 0.0),
  source_hash bytea NOT NULL CHECK (octet_length(source_hash) = 32),
  recorded_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (season_id, match_id, horizon, bookmaker, captured_at),
  CHECK (abs((p_home_novig + p_draw_novig + p_away_novig) - 1.0) <= 1e-6)
);

CREATE INDEX forecast_benchmark_odds_match_idx
  ON ml_shadow.forecast_benchmark_odds (season_id, match_id, horizon, captured_at DESC);

CREATE TRIGGER archive_removed_match_id
  BEFORE INSERT OR UPDATE OF match_id ON ml_shadow.forecast_benchmark_odds
  FOR EACH ROW WHEN (NEW.match_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'match_id');

CREATE TRIGGER reject_forecast_benchmark_odds_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.forecast_benchmark_odds
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

CREATE TABLE ml_shadow.forecast_benchmark_predictions (
  prediction_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  season_id smallint NOT NULL,
  match_id integer NOT NULL,
  horizon text NOT NULL CHECK (horizon IN ('J2', 'T60', 'closing')),
  provider text NOT NULL CHECK (btrim(provider) <> ''),
  captured_at timestamptz NOT NULL,
  p_home double precision NOT NULL CHECK (p_home > 0.0 AND p_home < 1.0),
  p_draw double precision NOT NULL CHECK (p_draw > 0.0 AND p_draw < 1.0),
  p_away double precision NOT NULL CHECK (p_away > 0.0 AND p_away < 1.0),
  p_over_25 double precision CHECK (p_over_25 IS NULL OR (p_over_25 > 0.0 AND p_over_25 < 1.0)),
  p_btts double precision CHECK (p_btts IS NULL OR (p_btts > 0.0 AND p_btts < 1.0)),
  source_hash bytea NOT NULL CHECK (octet_length(source_hash) = 32),
  recorded_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (season_id, match_id, horizon, provider, captured_at),
  CHECK (abs((p_home + p_draw + p_away) - 1.0) <= 1e-6)
);

CREATE INDEX forecast_benchmark_predictions_match_idx
  ON ml_shadow.forecast_benchmark_predictions (season_id, match_id, horizon, captured_at DESC);

CREATE TRIGGER archive_removed_match_id
  BEFORE INSERT OR UPDATE OF match_id ON ml_shadow.forecast_benchmark_predictions
  FOR EACH ROW WHEN (NEW.match_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'match_id');

CREATE TRIGGER reject_forecast_benchmark_predictions_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.forecast_benchmark_predictions
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

CREATE TABLE ml_shadow.forecast_evaluations (
  evaluation_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  issue_id uuid NOT NULL REFERENCES ml_shadow.forecast_issues(issue_id) ON DELETE RESTRICT,
  outcome_id bigint NOT NULL REFERENCES ml_shadow.match_outcomes(outcome_id) ON DELETE RESTRICT,
  evaluation_version text NOT NULL CHECK (btrim(evaluation_version) <> ''),
  included_in_primary boolean NOT NULL,
  inclusion_reason text NOT NULL CHECK (btrim(inclusion_reason) <> ''),
  ll_1x2 double precision CHECK (ll_1x2 IS NULL OR ll_1x2 >= 0.0),
  ll_score_common_11 double precision CHECK (ll_score_common_11 IS NULL OR ll_score_common_11 >= 0.0),
  ll_score_native double precision CHECK (ll_score_native IS NULL OR ll_score_native >= 0.0),
  ll_ou25 double precision CHECK (ll_ou25 IS NULL OR ll_ou25 >= 0.0),
  ll_btts double precision CHECK (ll_btts IS NULL OR ll_btts >= 0.0),
  brier_1x2 double precision CHECK (brier_1x2 IS NULL OR (brier_1x2 >= 0.0 AND brier_1x2 <= 2.0)),
  evaluated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (issue_id, outcome_id, evaluation_version)
);

CREATE INDEX forecast_evaluations_version_idx
  ON ml_shadow.forecast_evaluations (evaluation_version, evaluated_at DESC, evaluation_id);

CREATE TRIGGER reject_forecast_evaluations_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.forecast_evaluations
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 3. Strict Least-Privilege & ZERO-ODDS Role Separation
-- ---------------------------------------------------------------------------

REVOKE ALL ON
  ml_shadow.forecast_opportunities,
  ml_shadow.forecast_issues,
  ml_shadow.forecast_attempts,
  ml_shadow.forecast_opportunity_events,
  ml_shadow.match_outcomes,
  ml_shadow.forecast_benchmark_odds,
  ml_shadow.forecast_benchmark_predictions,
  ml_shadow.forecast_evaluations
FROM PUBLIC, vega_read, vega_collect, vega_calc;

REVOKE ALL ON
  ml_shadow.match_outcomes,
  ml_shadow.forecast_benchmark_odds,
  ml_shadow.forecast_benchmark_predictions,
  ml_shadow.forecast_evaluations
FROM vega_ml_inference, vega_ml_writer;

REVOKE ALL ON SEQUENCE
  ml_shadow.forecast_attempts_attempt_id_seq,
  ml_shadow.forecast_opportunity_events_event_id_seq,
  ml_shadow.match_outcomes_outcome_id_seq,
  ml_shadow.forecast_benchmark_odds_benchmark_id_seq,
  ml_shadow.forecast_benchmark_predictions_prediction_id_seq,
  ml_shadow.forecast_evaluations_evaluation_id_seq
FROM PUBLIC, vega_read, vega_collect, vega_calc, vega_ml_inference, vega_ml_writer;

-- Writer: append-only SELECT, INSERT on the 4 prospective ledger tables ONLY.
GRANT SELECT, INSERT ON
  ml_shadow.forecast_opportunities,
  ml_shadow.forecast_issues,
  ml_shadow.forecast_attempts,
  ml_shadow.forecast_opportunity_events
TO vega_ml_writer;

GRANT USAGE, SELECT ON SEQUENCE
  ml_shadow.forecast_attempts_attempt_id_seq,
  ml_shadow.forecast_opportunity_events_event_id_seq
TO vega_ml_writer;

-- Inference: read-only on the 4 prospective ledger tables; ZERO access to outcomes/odds/benchmarks.
GRANT SELECT ON
  ml_shadow.forecast_opportunities,
  ml_shadow.forecast_issues,
  ml_shadow.forecast_attempts,
  ml_shadow.forecast_opportunity_events
TO vega_ml_inference;

-- Evaluator: read-only on ledger tables + append-only SELECT, INSERT on outcomes, benchmarks & evaluations.
GRANT SELECT ON
  ml_shadow.forecast_opportunities,
  ml_shadow.forecast_issues,
  ml_shadow.forecast_attempts,
  ml_shadow.forecast_opportunity_events
TO vega_ml_evaluator;

GRANT SELECT, INSERT ON
  ml_shadow.match_outcomes,
  ml_shadow.forecast_benchmark_odds,
  ml_shadow.forecast_benchmark_predictions,
  ml_shadow.forecast_evaluations
TO vega_ml_evaluator;

GRANT USAGE, SELECT ON SEQUENCE
  ml_shadow.match_outcomes_outcome_id_seq,
  ml_shadow.forecast_benchmark_odds_benchmark_id_seq,
  ml_shadow.forecast_benchmark_predictions_prediction_id_seq,
  ml_shadow.forecast_evaluations_evaluation_id_seq
TO vega_ml_evaluator;
