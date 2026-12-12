-- Vega-TacticRL v3.1 (signed release commit 8696b4a) isolated ml_shadow serving & caching
-- tables (Phase 3 / PRs 20-21 of the Vega-Prediction production integration architecture —
-- GPT-6.3 Astra §14.2-§14.6, §24, §25 Gate F).
--
-- Offline migration (references pre-existing ml_shadow.model_releases, ml_shadow.input_snapshots,
-- and ml_shadow.forecast_issues). Declares SET LOCAL lock_timeout = '3s' per Rule M1.
-- All 3 tables are strictly immutable (append-only roles + defensive BEFORE UPDATE OR DELETE
-- triggers), enforce evidence states and capability abstentions at the schema level, guard
-- match_id against archive removals, and have ZERO vega_read exposure.
SET LOCAL lock_timeout = '3s';

-- ---------------------------------------------------------------------------
-- 1. Content-Addressed Decision Reports (prematch / halftime / signing)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.decision_reports (
  report_id uuid PRIMARY KEY,
  request_type text NOT NULL CHECK (request_type IN ('prematch', 'halftime', 'signing')),
  model_release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  capability_manifest_sha256 bytea NOT NULL CHECK (octet_length(capability_manifest_sha256) = 32),
  input_snapshot_id uuid REFERENCES ml_shadow.input_snapshots(snapshot_id) ON DELETE RESTRICT,
  match_id integer,
  season_id smallint,
  acting_team_id integer,
  player_id integer,
  destination_team_id integer,
  incumbent_player_id integer,
  decision_at timestamptz NOT NULL,
  anchor_issue_id uuid REFERENCES ml_shadow.forecast_issues(issue_id) ON DELETE RESTRICT,
  anchor_mode text NOT NULL CHECK (anchor_mode IN (
    'EXACT_17X17_GRID',
    'HALFTIME_LIVEWP_PROJECTED_GRID',
    'WDL_MARGINAL_ONLY',
    'UNAVAILABLE'
  )),
  event_revision text,
  request_sha256 bytea NOT NULL UNIQUE CHECK (octet_length(request_sha256) = 32),
  input_sha256 bytea NOT NULL CHECK (octet_length(input_sha256) = 32),
  report_sha256 bytea NOT NULL CHECK (octet_length(report_sha256) = 32),
  decision_status text NOT NULL CHECK (decision_status IN (
    'NORMAL_MANAGEMENT',
    'DELIBERATE_HOLD',
    'RECOMMENDED_ADJUSTMENT',
    'ABSTAIN',
    'UNAVAILABLE',
    'SUPPORTED',
    'EXPLORATORY',
    'INSUFFICIENT_EVIDENCE'
  )),
  schema_version text NOT NULL CHECK (btrim(schema_version) <> ''),
  result_json jsonb NOT NULL CHECK (jsonb_typeof(result_json) = 'object'),
  generated_at timestamptz NOT NULL DEFAULT now(),
  -- Request-type entity & status discipline (Astra §14.1, §14.4).
  CHECK (
    request_type NOT IN ('prematch', 'halftime')
    OR (
      match_id IS NOT NULL
      AND season_id IS NOT NULL
      AND acting_team_id IS NOT NULL
      AND decision_status IN (
        'NORMAL_MANAGEMENT',
        'DELIBERATE_HOLD',
        'RECOMMENDED_ADJUSTMENT',
        'ABSTAIN',
        'UNAVAILABLE'
      )
    )
  ),
  -- Gate F: a projected halftime grid CANNOT be labeled an exact MatchNet distribution.
  CHECK (request_type <> 'halftime' OR anchor_mode <> 'EXACT_17X17_GRID'),
  -- Signing reports require canonical player & destination club and carry explicit no-euro policy.
  CHECK (
    request_type <> 'signing'
    OR (
      player_id IS NOT NULL
      AND destination_team_id IS NOT NULL
      AND anchor_mode = 'UNAVAILABLE'
      AND decision_status IN ('SUPPORTED', 'EXPLORATORY', 'INSUFFICIENT_EVIDENCE', 'UNAVAILABLE')
      AND result_json ->> 'euro_conversion_policy' = 'PROHIBITED_UNTIL_CAUSAL_CERTIFICATION'
    )
  ),
  -- Gate F: abstaining, hold, normal-management, or unavailable reports MUST NOT carry recommended_adjustment.
  CHECK (
    decision_status NOT IN ('ABSTAIN', 'DELIBERATE_HOLD', 'NORMAL_MANAGEMENT', 'UNAVAILABLE')
    OR (
      NOT (result_json ? 'recommended_adjustment')
      OR jsonb_typeof(result_json -> 'recommended_adjustment') = 'null'
    )
  )
);

CREATE INDEX decision_reports_match_idx
  ON ml_shadow.decision_reports (request_type, match_id, decision_at DESC)
  WHERE match_id IS NOT NULL;

CREATE INDEX decision_reports_signing_idx
  ON ml_shadow.decision_reports (request_type, player_id, destination_team_id, decision_at DESC)
  WHERE player_id IS NOT NULL;

CREATE INDEX decision_reports_release_idx
  ON ml_shadow.decision_reports (model_release_id, generated_at DESC);

CREATE TRIGGER archive_removed_match_id
  BEFORE INSERT OR UPDATE OF match_id ON ml_shadow.decision_reports
  FOR EACH ROW WHEN (NEW.match_id IS NOT NULL)
  EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'match_id');

CREATE TRIGGER reject_decision_reports_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.decision_reports
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 2. Independently Qualified Decision Dimensions (Schema-Enforced Evidence States)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.decision_dimensions (
  report_id uuid NOT NULL REFERENCES ml_shadow.decision_reports(report_id) ON DELETE RESTRICT,
  dimension text NOT NULL CHECK (btrim(dimension) <> ''),
  status text NOT NULL CHECK (status IN (
    'SUPPORTED',
    'EXPLORATORY',
    'INSUFFICIENT_EVIDENCE',
    'UNAVAILABLE',
    'ABSTAIN'
  )),
  metric_values jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metric_values) = 'object'),
  uncertainty jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(uncertainty) = 'object'),
  support_counts jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(support_counts) = 'object'),
  reason_codes text[] NOT NULL DEFAULT '{}',
  evidence_release_id uuid REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  PRIMARY KEY (report_id, dimension),
  -- Astra §14.4 + Gate F: INSUFFICIENT_EVIDENCE & UNAVAILABLE MUST carry zero effect/prediction values.
  CHECK (
    status NOT IN ('INSUFFICIENT_EVIDENCE', 'UNAVAILABLE')
    OR metric_values = '{}'::jsonb
  ),
  -- Gate F: ABSTAIN dimension MUST NOT display tactical uplift or recommended action IDs.
  CHECK (
    status <> 'ABSTAIN'
    OR NOT (
      metric_values ? 'tactical_uplift_pts'
      OR metric_values ? 'recommended_action_id'
      OR metric_values ? 'lift_vs_hold_pts'
      OR metric_values ? 'lift_vs_normal_mgmt_pts'
    )
  )
);

CREATE INDEX decision_dimensions_status_idx
  ON ml_shadow.decision_dimensions (dimension, status);

CREATE TRIGGER reject_decision_dimensions_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.decision_dimensions
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 3. Conditional Club Repertoire Profiles (M=3, opponent style disabled)
-- ---------------------------------------------------------------------------

CREATE TABLE ml_shadow.repertoire_profiles (
  release_id uuid NOT NULL REFERENCES ml_shadow.model_releases(release_id) ON DELETE RESTRICT,
  snapshot_id uuid NOT NULL REFERENCES ml_shadow.input_snapshots(snapshot_id) ON DELETE RESTRICT,
  team_id integer NOT NULL,
  competition_scope text NOT NULL CHECK (btrim(competition_scope) <> ''),
  context_bucket text NOT NULL CHECK (btrim(context_bucket) <> ''),
  opportunity_type text NOT NULL CHECK (opportunity_type IN (
    'buildup_given_pass',
    'pressing_trigger',
    'progression_lane',
    'transition_response'
  )),
  choice_category text NOT NULL CHECK (btrim(choice_category) <> ''),
  conditional_probability double precision NOT NULL CHECK (
    conditional_probability >= 0.0 AND conditional_probability <= 1.0
  ),
  effective_exposure double precision NOT NULL CHECK (effective_exposure >= 0.0),
  uncertainty jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(uncertainty) = 'object'),
  -- Signed Vega-TacticRL v3.1 (8696b4a): opponent style is permanently disabled in repertoire forecasts.
  opponent_style_in_forecast boolean NOT NULL DEFAULT false CHECK (opponent_style_in_forecast = false),
  PRIMARY KEY (
    release_id,
    snapshot_id,
    team_id,
    competition_scope,
    context_bucket,
    opportunity_type,
    choice_category
  )
);

CREATE INDEX repertoire_profiles_team_idx
  ON ml_shadow.repertoire_profiles (release_id, team_id, competition_scope, context_bucket);

CREATE TRIGGER reject_repertoire_profiles_mutation
  BEFORE UPDATE OR DELETE ON ml_shadow.repertoire_profiles
  FOR EACH ROW
  EXECUTE FUNCTION ml_shadow.reject_immutable_mutation();

-- ---------------------------------------------------------------------------
-- 4. Least-Privilege Grants (ZERO vega_read access; append-only vega_ml_writer)
-- ---------------------------------------------------------------------------

REVOKE ALL ON
  ml_shadow.decision_reports,
  ml_shadow.decision_dimensions,
  ml_shadow.repertoire_profiles
FROM PUBLIC, vega_read, vega_collect, vega_calc;

GRANT SELECT, INSERT ON
  ml_shadow.decision_reports,
  ml_shadow.decision_dimensions,
  ml_shadow.repertoire_profiles
TO vega_ml_writer;

GRANT SELECT ON
  ml_shadow.decision_reports,
  ml_shadow.decision_dimensions,
  ml_shadow.repertoire_profiles
TO vega_ml_inference, vega_ml_evaluator;
