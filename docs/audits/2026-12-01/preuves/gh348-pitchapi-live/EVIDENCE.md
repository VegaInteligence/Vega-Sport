# E2E Verification Evidence — PitchAPI Live Data Integration (GH #348 / VI-191)

- **Date**: 2026-12-01 (Round 2 remediation after Fable + Astra `gpt-6.2-astra` `max` Round 1 review)
- **Branch**: `feat/pitchapi-live` (branched cleanly off `origin/main@d3ba9ea1`)
- **Workspace**: `/Users/lemonnierhugo/.gemini/antigravity/worktrees/d2e33795-d488-4492-b106-74247c758b94/swarm-live-builder-6a188ad3`
- **Failure Modes Documented First**: `backend/vega/live/FAILURE_MODES.md` (`PL-01..PL-30`)
- **Architecture Blueprint**: `/tmp/pitchapi_live_architecture.md` (Fable + Astra `gpt-6.2-astra` `max` reviewed)
- **Phase 1 Operational Selections**:
  - **Option A DB Connections**: `CONNECTION_LIMITS["collect"] = 10` (`backend/vega/migrate.py`) + `+4` on `DatabaseConnectionsAlarm` (`114/110/96/92`), synced in `test_account_capacity.py` and `backend/account/DEPLOYMENT.md`.
  - **Layer 1 Kill Switch / Rollout Self-Stop**: `scheduler:GetSchedule` every 30 s (`IngestorRole` grant + `ScheduleGuard` reading ECS Task Metadata V4 `family:revision`, fail-safe stop after 3 errors / 90 s) + `disable_live_stack` & fail-closed `wait_live_ingestor_stopped` (up to 45 s) in `infra/aws/deploy.sh` (zero `deploy-roles.yaml` `DeployGrants` bump required; stays `3`).
  - **Stage 1A Shadow Mode Default**: `LiveProvider: ''`, `LiveExposure: 'off'`; AppSync publishing gated on `IsExposed` / `V2_LIVE_EXPOSURE == "public"` (`NoopPublisher` when off); zero edits under `dashboard/frontend/` (respecting `AGENTS.md` mockup gate for Stage 1C).

---

## 1. Environment & Inputs

- **PostgreSQL**: Local disposable PostgreSQL **18.3** (`18.3 (Debian 18.3-1.pgdg13+1)`) on `127.0.0.1:55483`
- **Python**: Python 3.14 (`/Library/Frameworks/Python.framework/Versions/3.14/bin/python3`) with `psycopg`, `boto3`, `urllib3`, `cfnlint` (note: `test_live_pitchapi_e2e.py` has ZERO hard dependency on `cfnlint` so Python CI shards stay green)
- **Node.js**: `v26.4.0`
- **Docker**: Colima (`DOCKER_HOST=unix:///Users/lemonnierhugo/.colima/default/docker.sock`)
- **Boundary Diff Checks**:
  - `git diff --stat origin/main -- dashboard/frontend/` -> **empty (0 lines changed)**
  - `git diff --stat origin/main -- infra/aws/deploy-roles.yaml` -> **empty (0 lines changed)**

---

## 2. Exact Reproducible Rerun Commands

```bash
# 1. PG-backed Live E2E & legacy live suites (ZERO skips)
VEGA_V2_LIVE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_live_test" \
  PYTHONPATH=backend:backend/tests python3 -B -m unittest -v \
    test_live_pitchapi_e2e test_live

# 2. Non-PG contract, alerts, capacity, cost caps, account deploy, infra, deploy state/grants, and CI zones suites (ZERO skips)
PYTHONPATH=backend:backend/tests python3 -B -m unittest \
  test_live_pitchapi_e2e.PitchApiLivePureContractTest \
  test_live.PureTest \
  test_alerts \
  test_api_capacity \
  test_account_capacity \
  test_cost_caps \
  test_account_deploy \
  test_vague3_infra_optimisations \
  test_deploy_state \
  test_deploy_grants \
  test_ci_zones \
  test_deploy_flow.DeployFakesDaemonTest

# 3. PG-backed Worker & Vague 2 worker optimisations suites (ZERO skips)
VEGA_V2_WORKER_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_worker_test" \
  VEGA_V2_AGG_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_agg_test" \
  VEGA_V2_LIVE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_live_test" \
  PYTHONPATH=backend:backend/tests python3 -B -m unittest \
    test_worker test_vague2_worker_optimisations

# 4. Deploy flow suite via Colima Docker + PG 18.3 (GH #348 live blocking-migration drain + bidirectional auto + VI-135 + GH #340 + GH #157)
DOCKER_HOST="unix:///Users/lemonnierhugo/.colima/default/docker.sock" \
  VEGA_V2_DEPLOY_FLOW_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_deploy_flow_test" \
  PYTHONPATH=backend:backend/tests python3 -B -m unittest -v \
    test_deploy_flow.DeployFlowTest.test_GH348_live_blocking_migration_disables_drains_and_bidirectional_auto_routing \
    test_deploy_flow.DeployFlowTest.test_VI135_i_api_only_deploy_and_guards \
    test_deploy_flow.DeployFlowTest.test_VI135_j_alerts_only_deploy_preserves_stack_state_and_guards \
    test_deploy_flow.DeployFlowTest.test_VI135_k_auto_component_selection_and_safe_fallback \
    test_deploy_flow.DeployFlowTest.test_GH340_step4_skip_static_offline_merge_buildx_and_s3_head \
    test_deploy_flow.DeployFlowTest.test_GH340_read_password_rotation_and_online_worker_template_update \
    test_deploy_flow.DeployFlowTest.test_GH157_a_production_then_the_same_commit_again \
    test_deploy_flow.DeployFlowTest.test_GH157_b_first_install \
    test_deploy_flow.DeployFlowTest.test_GH157_e_a_marked_migration_applies_while_the_worker_runs \
    test_deploy_flow.DeployFlowTest.test_GH157_f_an_unmarked_migration_stops_the_services_once \
    test_deploy_flow.DeployFakesDaemonTest

# 5. All Node API, edge-TTL, optimisations, live client, match render, and forecast suites (ZERO skips)
VEGA_V2_API_NODE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_api_node_test" \
  node --test --test-concurrency=1 \
    backend/api/test/live.test.mjs \
    backend/api/test/edge-ttl.test.mjs \
    backend/api/test/optimisations.test.mjs \
    tests/live-client.test.mjs \
    tests/match-live-render.test.mjs \
    tests/forecasts.test.mjs

# 6. CloudFormation lint (us-east-2 and us-east-1) + deploy.sh syntax check
python3 -c 'import sys, cfnlint.runner; sys.argv = ["cfn-lint", "--regions", "us-east-2", "--", "infra/aws/live.yaml", "infra/aws/alerts.yaml", "infra/aws/deploy-roles.yaml"]; sys.exit(cfnlint.runner.main())'
python3 -c 'import sys, cfnlint.runner; sys.argv = ["cfn-lint", "--regions", "us-east-1", "--", "infra/aws/alerts-edge.yaml"]; sys.exit(cfnlint.runner.main())'
bash -n infra/aws/deploy.sh
```

---

## 3. Observed Pass/Fail Results (Round 2)

| Suite / Check | Result | Skipped | Duration | Coverage |
|---|---:|---:|---:|---|
| `test_live_pitchapi_e2e` + `test_live` (PG 18.3) | **22 / 22 PASS** | 0 | 7.24s | `PL-01..PL-30` + all Round 2 P0/P1/P2 reproducers, PG key rotation/retirement, Branch 2 null kickoff, competition eligibility |
| Non-PG Python (`PitchApiLivePureContractTest`, `test_live.PureTest`, `test_alerts`, `test_api_capacity`, `test_account_capacity`, `test_cost_caps`, `test_account_deploy`, `test_vague3_infra_optimisations`, `DeployFakesDaemonTest`) | **107 / 107 PASS** | 0 | 103.03s | Capacity sum `104`, alerts (`WorkerProviderDeferrals`, `LiveSchedulerErrorsAlarm`), `wait_live_ingestor_stopped` fail-closed |
| `test_deploy_state` + `test_deploy_grants` (+ contract/alerts/capacity re-check) | **87 / 87 PASS** | 0 | 4.33s | `state.json` `deployed.live_sha`, `DeployGrants = 3` untouched |
| `test_ci_zones` | **30 / 30 PASS** | 0 | 5.43s | CI zone routing unchanged |
| `test_worker` + `test_vague2_worker_optimisations` (PG 18.3) | **67 / 67 PASS** | 0 | 27.23s | `PL-19` deferral + `planner.observe()` floor + process pause + clamp `[60, 86400]` + `release()` rowcount |
| `test_deploy_flow` (`GH348`, `VI135_i/j/k`, `GH340` x2, `GH157_a/b/e/f`, `DeployFakesDaemonTest` x2) | **12 / 12 PASS** | 0 | ~383s* | Blocking-migration live disable/drain/abort/restore, bidirectional `deployed.live_sha` auto-routing, integer preflight |
| Node (`live.test.mjs`, `edge-ttl.test.mjs`, `optimisations.test.mjs`, `live-client.test.mjs`, `match-live-render.test.mjs`, `forecasts.test.mjs` with PG DSN) | **39 / 39 PASS** | 0 | 1.94s | Fail-closed exposure, `removed` tombstones, `generation` filtering, `503 no-store Retry-After: 1`, client/render/forecasts |
| `cfn-lint` (`live.yaml`, `alerts.yaml`, `deploy-roles.yaml`, `alerts-edge.yaml`) + `bash -n infra/aws/deploy.sh` | **PASS (0 warnings/errors)** | 0 | ~4s | `us-east-2` & `us-east-1` CFN validation + bash syntax |

*\*`10/12` passed in the initial 267.42s batch (`VI135_i`, `GH340` x2, `GH157_a/b/e/f`, `GH348`, `DeployFakesDaemonTest` x2), followed by `5/5` passing in 115.74s (`GH348`, `VI135_j`, `VI135_k`, `DeployFakesDaemonTest` x2) after fixing `deployed.live_sha` and the legacy `"sportmonks"` fixture.*

---

## 4. Round 2 Red-to-Green Remediations Verified

All Round 1 Fable (`1 P0, 5 P1, 11 P2`) and Astra (`1 P0, 18 P1, 14 P2`) blockers were reproduced red-first in committed tests before fixing:

1. **P0-01 (`worker.connect`, `store.connect_local`, `ingestor.py`)**: Added `connect_timeout` & `options` merging preserving `autocommit=True` and TLS validation; handled `psycopg.errors.QueryCanceled` without closing a healthy DB connection; moved adapter init and initial DB connect inside the bounded reconnect loop and `finally` lease-release block (`P2-01`, `P2-09`).
2. **CI Fixes (`Fable P1-1`)**: Updated `test_account_capacity.py` (`104`) & `backend/account/DEPLOYMENT.md`; removed hard `import cfnlint` from `test_live_pitchapi_e2e.py`.
3. **Durable Watermarks & Stale EMF (`Fable P1-2`, `Astra P1-07`, `P2-11`)**: Added fenced non-revision-bumping `store.touch_watermarks()`, newest-wins watermark merging on cache reloads, distinct `fetched_at` ISO absence sets, and persisted `unconfirmed_fresh_since` so stale-only outages emit climbing `MaxFreshnessAgeSeconds`.
4. **Deploy Blocking-Migration Drain & Bidirectional Routing (`Fable P1-4/P1-5`, `Astra P1-01/P1-02/P2-09`)**: Added integer preflight validation in `deploy.sh`; disabled `vega-v2-live` via `--use-previous-template` before draining on `STOP=true`; made `wait_live_ingestor_stopped` fail closed on CLI error or deadline; tracked `deployed.live_sha` in `state.json` (`deploy_state.py` / `deploy_components.py`) for zero-extra-AWS-call bidirectional `auto` routing.
5. **Responsive `ScheduleGuard` & Shadow AppSync Gate (`Astra P1-03/P1-17`, `Fable P2-9`)**: Read own ECS Task Metadata V4 `family:revision` at startup; fail-safe stop after 3 consecutive `GetSchedule` errors / 90 s; serviced guard + SIGTERM between waves, snapshots, publishes, and expiry updates; gated AppSync publishing on `V2_LIVE_EXPOSURE == "public"` (`NoopPublisher` + `live.yaml` `IsExposed`).
6. **Wave Admission, `quota#account`, Plan Breaker, 429 & 503 (`Astra P1-04..06/P1-16/P2-06`, `Fable P1-3/P2-2..5/P2-7`)**: Wave-by-wave admission on fresh clock with `ROUND_FETCH_BUDGET_SECONDS` & `on_wave` lease/guard callback; account-wide monotonic embargo on `quota#account` across UTC midnight & restarts; sliding 15 m current-season plan breaker cleared on 200 and suppressed by recent 200; single adaptive widening per 429 embargo and thread-safe `PitchClient` keeping `interval=0.0`; `Retry-After` clamped at `86400s`; pre-kickoff 503 cadence at 15–30 s; strict bools & stat-key isolation; unverifiable neutral/Opta orientation rejected.
7. **Provisional Finish, `suspended`, Event Reconciliation, VAR & Phantoms (`Astra P1-08..10`, `Fable P2-1/P2-8`)**: Cold undated terminal guard at `revision == 0`; cleared `provisional_finished_since` on resumed play; mapped `"suspended"` non-terminally to `"in_play"`; separated yellow vs red categories with `<= 5m` bound on all paths; preserved `penalty_goal` only for `unclassified_penalty=True`; persisted `unresolved_score_drop` across frames; soft-removed excess phantom goals on authoritative frames without fabricating VAR cancellations.
8. **Staging, Tombstones, Generation, Throttling & Rotation (`Astra P1-11..15/P2-04/P2-05/P2-07`, `Fable P2-6/P2-10`)**: Byte-bounded + item-bounded DynamoDB chunking; safe intermediate staging parent preserving old revision/status/freshness and blocking state-only finalization; `removed=True` + recent past TTL tombstones preserved by fenced `set_expiry()`; monotonic `generation` filtering prior-incarnation children in `live.mjs`; `TransactionCanceledException` throttling re-raises `ClientError`; mid-game key rotation migrates live state/events/stats onto the new public-ID partition while tracking `key_retired` & `out_of_scope` separately from `live_finalized`; Branch 2 `coalesce(m.kickoff_at, w.kickoff_at)`.
9. **Worker Deferral vs `planner.observe()`, Handoff, Fallback ID, Node & Alerts (`Astra P1-18/P2-02/P2-03/P2-08/P2-10/P2-12/P2-13`, `Fable P2-5`)**: `jobs.release()` returns `bool` and records `last_error_code` so `planner.observe()` honors `GREATEST(run_after, ...)`; process-wide pause + `[60, 86400]` clamp in `worker.py`; `WorkerProviderDeferralsFilter`/`Alarm` in `alerts.yaml`; single-metric `TargetErrorCount` on `LiveSchedulerErrorsAlarm`; chronological core goal sort, idle-connection enforcement, and 30 s settled-match handoff throttle; unified `_format_fallback_id` in `link.py`; fail-closed default in `live.mjs`.

---

## 5. Remaining Pre-Rollout Gates & Explicit Scope Boundaries (Astra P2-14)

- **Stage 1A Scope Boundary (`PL-30` Browser Evidence)**: This PR delivers **Stage 1A Shadow Mode** (`LiveProvider: ''`, `LiveExposure: 'off'`, zero frontend edits). Handler-level, live-client, match-render, and forecast Node contracts (`39/39`) are verified here; real-browser Playwright network traces and screenshots for T+3h01, handoff order, and an active kill switch are **NOT** captured in this PR and remain an explicit certification gate before Stage 1B public activation (`LiveExposure=public`) and Stage 1C frontend hardening.
- **Gate 1 (Plan Tier & SSM KMS Probe)**: Run 1 authenticated probe with production `/vega/v2/pitchapi-key` (never printing the key) to confirm Free vs Pro/Data tier and AWS-managed vs CMK KMS encryption before setting `V2_LIVE_PROVIDER=pitchapi`.
- **Gate 2 (Stage 1A Shadow Mode Real Payloads)**: Capture real `/v1/matches/{id}/live` payloads in Shadow Mode (`LiveProvider=pitchapi`, `LiveExposure=off`) across regular, ET/PEN, VAR reversal, own goal, and scored/missed penalty matches before flipping `LiveExposure=public`.
- **Gate 3 (Production-Scale Query Plan)**: Run `EXPLAIN (ANALYZE, BUFFERS)` on `DISCOVERY_SQL` against a production-scale snapshot before activation.
- **Stage 1C Frontend Hardening**: Explicitly deferred to a separate PR requiring visual mockup approval per `AGENTS.md` (zero edits in `dashboard/frontend/`).
