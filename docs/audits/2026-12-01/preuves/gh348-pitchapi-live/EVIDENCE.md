# E2E Verification Evidence — PitchAPI Live Data Integration (GH #348 / VI-191)

- **Date**: 2026-12-01 (Round 4 remediation after Claude Opus `max` CLEAR FOR PROD + Astra `gpt-6.2-astra` `max` Round 3 review, rebased cleanly onto `origin/main@cdd8a051`)
- **Branch**: `feat/pitchapi-live` (rebased onto `origin/main@cdd8a051`, integrating `#349`..`#353`)
- **Workspace**: `/Users/lemonnierhugo/.gemini/antigravity/worktrees/d2e33795-d488-4492-b106-74247c758b94/swarm-live-builder-6a188ad3`
- **Failure Modes Documented First**: `backend/vega/live/FAILURE_MODES.md` (`PL-01..PL-30`)
- **Architecture Blueprint**: `/tmp/pitchapi_live_architecture.md` (Fable + Astra `gpt-6.2-astra` `max` reviewed)
- **Phase 1 Operational Selections**:
  - **Option A DB Connections**: `CONNECTION_LIMITS["collect"] = 10` (`backend/vega/migrate.py`) + `+4` on `DatabaseConnectionsAlarm` (`114/110/96/92`), synced in `test_account_capacity.py` and `backend/account/DEPLOYMENT.md`. Verified post-`#349` (`DailyTask` + `media` child + `panna-sync`): steady peak `collect` = `3 (worker: collector + media + tm) + 1 (daily) + 1 (backfill) + 1 (panna-sync) + 1 (live) = 7 <= 10`; short rollover peak (duplicate daily loser + replacement live) = `9 <= 10`. Zero SQL migration and zero new SSM secret.
  - **Layer 1 Kill Switch / Rollout Self-Stop**: `scheduler:GetSchedule` every 30 s (`IngestorRole` grant + `ScheduleGuard` reading ECS Task Metadata V4 `family:revision`, retrying & failing closed `schedule_metadata_failed` in ECS, fail-safe stop after 3 errors / 90 s, latched `_should_stop()`, and per-chunk `_guard_chunk()` inside multi-tx writes) + `disable_live_stack` & unified fail-closed `wait_ecs_family_stopped` (used for BOTH `vega-v2-daily` and `vega-v2-live`, retaining observed ARNs across `RUNNING` and `STOPPED` inventories and verifying every ARN in `aws ecs describe-tasks --output json` reports `lastStatus=STOPPED` with zero `failures[]`) in `infra/aws/deploy.sh` (zero `deploy-roles.yaml` `DeployGrants` bump required; stays `3`).
  - **Stage 1A Shadow Mode Default**: `LiveProvider: ''`, `LiveExposure: 'off'`; AppSync publishing gated on `IsExposed` / `V2_LIVE_EXPOSURE == "public"` (`NoopPublisher` when off); zero edits under `dashboard/frontend/` (respecting `AGENTS.md` mockup gate for Stage 1C).

---

## 1. Environment & Inputs

- **PostgreSQL**: Local disposable PostgreSQL **18.3** (`18.3 (Debian 18.3-1.pgdg13+1)`) on `127.0.0.1:55483` (never touched `vega_v2_pannadata_e2e`)
- **Python**: Python 3.14 (`/Library/Frameworks/Python.framework/Versions/3.14/bin/python3`) with `psycopg`, `boto3`, `urllib3`, `cfnlint` (`test_live_pitchapi_e2e.py` has ZERO hard dependency on `cfnlint` so Python CI shards stay green)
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
  PYTHONPATH=backend:backend/tests python3 -m unittest \
    backend/tests/test_live_pitchapi_e2e.py backend/tests/test_live.py

# 2. All non-PG Python suites: alerts, capacity, cost caps, account deploy, vague3 infra,
#    deploy state/grants/ci_guard, CI zones, and deploy.sh shell daemon tests (ZERO skips)
PYTHONPATH=backend:backend/tests python3 -m unittest \
  backend/tests/test_alerts.py \
  backend/tests/test_api_capacity.py \
  backend/tests/test_account_capacity.py \
  backend/tests/test_cost_caps.py \
  backend/tests/test_account_deploy.py \
  backend/tests/test_vague3_infra_optimisations.py \
  backend/tests/test_deploy_state.py \
  backend/tests/test_deploy_grants.py \
  backend/tests/test_deploy_ci_guard.py \
  backend/tests/test_ci_zones.py \
  test_deploy_flow.DeployFakesDaemonTest

# 3. PG-backed Worker & Vague 2 worker optimisations suites (includes #349 DailyTask + GH348 deferrals, ZERO skips)
VEGA_V2_WORKER_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_worker_test" \
  VEGA_V2_AGG_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_agg_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest \
    backend/tests/test_worker.py backend/tests/test_vague2_worker_optimisations.py

# 4. Colima Docker + PG 18.3 deploy-flow suites (GH348 RUNNING+STOPPING+MISSING drain for live & daily +
#    integer overflow preflight + partial deploy live-digest guard + alerts fail-closed +
#    #351 Wave 2 prebuilt packages + WAF_PROBES + VI-135 i/j/k + DeployFakesDaemonTest, ZERO skips)
DOCKER_HOST="unix:///Users/lemonnierhugo/.colima/default/docker.sock" \
  VEGA_V2_DEPLOY_FLOW_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_deploy_flow_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest \
    test_deploy_flow.DeployFlowTest.test_GH348_live_blocking_migration_disables_drains_and_bidirectional_auto_routing \
    test_deploy_flow.DeployFlowTest.test_GH203_C7_wave2_prebuilt_packages_fallback_and_waf_probes \
    test_deploy_flow.DeployFlowTest.test_VI135_i_api_only_deploy_and_guards \
    test_deploy_flow.DeployFlowTest.test_VI135_j_alerts_only_deploy_preserves_stack_state_and_guards \
    test_deploy_flow.DeployFlowTest.test_VI135_k_auto_component_selection_and_safe_fallback \
    test_deploy_flow.Wave2DeployPackageAndSsmTest \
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
bash -n infra/aws/deploy.sh
python3 -c 'import sys, cfnlint.runner; sys.argv = ["cfn-lint", "--regions", "us-east-2", "--", "infra/aws/live.yaml", "infra/aws/alerts.yaml", "infra/aws/deploy-roles.yaml"]; sys.exit(cfnlint.runner.main())'
python3 -c 'import sys, cfnlint.runner; sys.argv = ["cfn-lint", "--regions", "us-east-1", "--", "infra/aws/alerts-edge.yaml"]; sys.exit(cfnlint.runner.main())'
```

---

## 3. Observed Pass/Fail Results (Round 4 — Post-Rebase on `origin/main@cdd8a051`)

| Suite / Check | Result | Skipped | Duration | Coverage |
|---|---:|---:|---:|---|
| `test_live_pitchapi_e2e` + `test_live` (PG 18.3) | **25 / 25 PASS** | 0 | 11.59s | `PL-01..PL-30` + Round 2, 3, and 4 pure + real-PG E2E reproducers (`P1-01..P1-10`, `Claude P2-1..P2-5`, `Astra P2-01..P2-08`, real Node `live.mjs` + `live-client.js` rotation handoff) |
| Non-PG Python (`test_alerts`, `test_api_capacity`, `test_account_capacity`, `test_cost_caps`, `test_account_deploy`, `test_vague3_infra_optimisations`, `test_deploy_state`, `test_deploy_grants`, `test_deploy_ci_guard`, `test_ci_zones`, `DeployFakesDaemonTest`) | **156 / 156 PASS** (plus 99/99 post-edit re-run) | 0 | 131.91s | Capacity sum `104`, `#353` compatibility, `W11` unified daily + live JSON ECS drain (`STOPPING` + `MISSING`), alerts fail-closed `WatchLive` read, `deploy-grants` 14/14 |
| `test_worker` + `test_vague2_worker_optimisations` (PG 18.3) | **77 / 77 PASS** | 0 | 23.97s | `#349` `DailyTask` + `PL-19` deferrals + `PitchClient` delayed-waiter pacing recheck |
| `test_deploy_flow` (Colima Docker + PG 18.3: `GH348`, `GH203_C7`, `VI135_i/j/k`, `Wave2DeployPackageAndSsmTest`, `DeployFakesDaemonTest`) | **11 / 11 PASS** | 0 | 158.99s | Blocking migration disables live schedule & drains both `vega-v2-live` and `vega-v2-daily` across `RUNNING` + `STOPPING` + `MISSING` via `deploy_components.py check-ecs-stopped`, 20-digit integer overflow preflight, explicit partial `worker`/`api`/`alerts` live-digest refusal, workstation unset-env `VI135_j` preservation, alerts-only fail-closed describe |
| Node (`live.test.mjs`, `edge-ttl.test.mjs`, `optimisations.test.mjs`, `live-client.test.mjs`, `match-live-render.test.mjs`, `forecasts.test.mjs` with PG DSN) | **40 / 40 PASS** | 0 | 7.97s | `replaced_by` 3-hop cycle/expiry/staging-guarded alias resolution preserving caller `match` ID, generation-switch race retry & parent confirmation re-read, fail-closed exposure, `503 no-store Retry-After: 1` |
| `cfn-lint` (`live.yaml`, `alerts.yaml`, `deploy-roles.yaml`, `alerts-edge.yaml`) + `bash -n infra/aws/deploy.sh` | **PASS (0 warnings/errors)** | 0 | ~5s | Regional CFN lint + bash syntax |

---

## 4. Round 4 Red-to-Green Remediations Verified (All 10 Astra R3 P1 + All 5 Claude R3 P2 + All 8 Astra R3 P2)

Every Round 3 finding from **Astra** (`0 P0, 10 P1, 8 P2`) and **Claude Opus `max`** (`CLEAR FOR PROD: 0 P0, 0 P1, 5 P2`) was reproduced red-first in committed tests before fixing:

1. **Astra P1-01 + Claude P2-1 (Immutable Staging Backup & Provisional-Finish Staging Recovery)**: Before chunk 0 of a multi-chunk staged write overwrites any `(match, seq)` or `(match, team_id)` key, `store.backup_committed_children()` persists an immutable copy of committed-generation children under `backup#<match>#<gen>` (recorded as `staging_backup_key` on intermediate staging parents); `_committed_children()` reads that immutable backup during recovery (`_reconcile_durable`, `_apply_snapshot`, `_migrate_rotated_partition`), so interrupting tx 2 of a 105-item write and recovering with `events=[]` preserves the previously committed 1-0 goal. `PitchApiLiveAdapter.next_poll_at()` checks `staging=True` ahead of `finished`/`abandoned`/`live_finalized` gates so interrupted provisional-finish rows always recover.
2. **Astra P1-02 (Staged-Source Key Rotation)**: `_refresh_tracked()` now invokes `_migrate_rotated_partition()` even when the source row is `staging=True`, reading committed children from the immutable backup copy (never leaking staged orphans), committing `m_new`, and retiring `m_old` with `allow_clear_staging=True`.
3. **Astra P1-03 (Shutdown Quota Embargo Drain & Retry)**: `PitchApiLiveAdapter` maintains monotonic `_pending_embargo` with bounded retries (`_flush_pending_embargo`); `close(drain_timeout=3.0)` stops new admissions, cancels unstarted futures, boundedly drains already-started futures for late `DAILY_QUOTA_EXCEEDED`/auth responses, records a short reservation if started requests remained unfinished at deadline, and flushes `_pending_embargo` before `main()` releases `lease#ingestor` (holding the lease if an embargo remains unpersisted).
4. **Astra P1-04 / Claude P2-3 (Dispatch Fence Veto With Zero Quota Charge)**: `_persist_watermarks()` writes `store.touch_watermarks()` FIRST, evicting the match and returning `False` on fence rejection without mutating cache; `poll()` and `poll_batch()` run read-only `_can_admit_call()` and `on_dispatch()` BEFORE `_admit_call()` so vetoed dispatches send 0 HTTP requests, consume 0 RPM slots, and charge 0 durable `live_calls`.
5. **Astra P1-05 (Mid-Chunk 30 s Kill-Switch Guard)**: Added `before_chunk` callback to `write_round()`, `backup_committed_children()`, and `set_expiry()` on both `MemoryStore` and `DynamoStore`; `Ingestor._guard_chunk()` checks `ScheduleGuard`/SIGTERM and renews `lease#ingestor` on a fresh clock before EVERY chunk (including the final parent commit), raising `_StopWriteError` so a disabled schedule leaves the parent `staging=True` with 0 readable commits and 0 broadcasts.
6. **Astra P1-06 (Unified JSON ECS Writer Drain for `vega-v2-live` & `vega-v2-daily`)**: Extracted shared `wait_ecs_family_stopped()` in `infra/aws/deploy.sh` backed by `deploy_components.py check-ecs-stopped` (with inline fallback when extracted standalone) and used it for BOTH `quiesce_daily_tasks` and `wait_live_ingestor_stopped`. Retains all observed ARNs across BOTH `--desired-status RUNNING` and `--desired-status STOPPED` scans, inspects `aws ecs describe-tasks --output json`, and aborts offline migrations if ANY observed ARN has `lastStatus != STOPPED`, is omitted, or appears in `failures[]` (`MISSING`).
7. **Astra P1-07 (Delayed Goal Reinstatement Across Frames)**: Tier 1b of `_reconcile_durable()` reinstates a matching cancelled goal on a genuine score increase OR when `goal_deficit[side] > reinstated_side_count[side]` AND the frame carries complete goal evidence (`inc_side_goal_count[side] == ns`), while keeping zero-deficit alternating partial suppression at `1-0` intact.
8. **Astra P1-08 (Stale Terminal-Looking `postponed`/`cancelled`/`abandoned` Guard)**: Extended the stale/undated terminal guard in `_apply_snapshot()` to BOTH `finished` and `abandoned`, required `snap.fetched_at is not None` for non-explicit-cancellation `abandoned` finalization, and kept unconfirmed `status == "abandoned"` (`live_finalized=False`) pollable in `_needs_polling()` and `next_poll_at()`.
9. **Astra P1-09 & Astra P2-04 (Fair Tiered Scheduling & Missed-Kickoff Freshness EMF)**: `DISCOVERY_SQL` and `track()` capture `core_status` (kept fresh via `REFRESH_TRACKED_SQL`); `PitchApiLiveAdapter` persists `_match_first_due` across rounds and ranks due matches via `poll_priority()` (Tier 0 unpolled core-`in_play`/past-kickoff -> Tier 1 active non-503 -> Tier 2 normal non-503 -> Tier 3 `503` probes, rotating fairly by oldest `last_poll` within every tier). Eligible `core_status in ('in_play', 'suspended')` fixtures stuck in `scheduled` past kickoff emit `MaxFreshnessAgeSeconds` EMF while idle schedules stay quiet.
10. **Astra P1-10 (Serialized Ownership-Fenced SQL Discrepancy Reconciliation)**: `hand_over()` acquires the DynamoDB match lease and reloads fresh live state/events FIRST, then calls `handoff.reconcile_locked()`, which acquires `pg_advisory_xact_lock(92011, match_id)` on PostgreSQL, verifies live ownership BEFORE reading core AND AGAIN immediately before mutating `ops.live_discrepancies` (rejecting superseded owners even when `found == []`).
11. **Remaining P2 Closures**:
    - **Claude P2-2**: `DynamoStore.lease()` returns `False` on `TransactionConflictException` (duplicate task exits `0`); `_transact_write_with_retry()` retries conflict-only cancellations boundedly; `main()` catches transient `ClientError`/`BotoCoreError`, clears caches, backs off, and continues.
    - **Claude P2-4 / Astra P2-03**: `deploy.sh` caps numeric preflight digits to `^(0|[1-9][0-9]{0,5})$` rejecting 64-bit overflows before shell arithmetic.
    - **Claude P2-5 & Astra P2-07**: Explicit partial deploys (`worker`/`api`/`alerts`) refuse when provided `LIVE_*` env vars differ from `STATE_DEPLOYED_LIVE_SHA` (while workstation runs with all `LIVE_*` unset preserve deployed stack flags per `VI-135-j`); alerts-only `describe-stacks vega-v2-alerts` fails closed on non-`does not exist` errors instead of silently flipping `WatchLive=false`.
    - **Astra P2-01**: `poll_batch()` holds new wave admissions once 3+ distinct current-season 403s accumulate until the current wave resolves (stopping 40 refusals at 4 calls while keeping mixed 3×403+200 waves closed); `_process_fetch_result()` always validates full `normalize_live_snapshot()` before clearing `_plan_breaker_until`.
    - **Astra P2-02**: `PitchClient.fetch()` rechecks `_last_actual` under `_lock` in a loop after waking so delayed waiters never collapse two physical starts onto one timestamp.
    - **Astra P2-05**: Persisted per-match `next_seq` high-water mark on `StateTable` (carried through recovery & rotation) prevents public `seq` recycling after DynamoDB TTL deletions.
    - **Astra P2-06**: Revision is stamped on logical delta events/stats BEFORE broadcasting (ensuring 100% AppSync vs REST child revision parity), and unchanged committed children preserve their original `revision` during generation rebuilds and rotation.
    - **Astra P2-08**: Retired `m_old` stays unexpired as a non-polled resolvable alias (`replaced_by=m_new`, `key_retired=True`, `live_finalized=True`, `core_complete_at` set); `live.mjs` follows `replaced_by` up to 3 hops (cycle/expiry/staging-guarded) preserving caller `match` ID; `m_new` carries `rotation_aliases` and mirrors subsequent AppSync broadcasts onto old alias channel(s) so already-subscribed `live-client.js` readers receive the next score seamlessly.

---

## 5. Remaining Pre-Rollout Gates & Explicit Scope Boundaries

- **Not Verified Locally**: Real AWS (DynamoDB engine, EventBridge Scheduler, ECS Fargate, CloudWatch alarms/metric filters), real PitchAPI `/v1/matches/{id}/live` endpoint responses, and real browser sessions. All DynamoDB and ECS interactions were verified via request-capturing unit/contract harnesses, `deploy_fakes.py` + Colima Docker, and regional `cfn-lint`.
- **Phase 1 Zero-SQL-Migration Tradeoff (`Astra P2-10` 8-Digit Fallback IDs)**: `link.py` formats fallback IDs as `f"{prefix}_v{int(ident):07d}"` (identical to `012_api_views.sql` `api.public_id` for all IDs `< 10^7`; current database IDs are `< 500k`). Because Phase 1 explicitly avoids adding a SQL migration, aligning `api.public_id` for `>= 10^7` IDs requires a coordinated SQL migration only if entity IDs ever approach `10^7`.
- **Spec-Level Quota Budget Tradeoff (`Fable P2-7`)**: Per `PL-20`, a fixture returning `503 LIVE_UNAVAILABLE` backs off to 30 s over its 3 h match window (~360 calls); operator budget awareness applies when `LiveDailyBudget=4000`.
- **Stage 1A Scope Boundary (`PL-30` / Browser Evidence)**: This PR delivers **Stage 1A Shadow Mode** (`LiveProvider: ''`, `LiveExposure: 'off'`, zero frontend edits). Handler-level, live-client, match-render, and forecast Node contracts (`40/40`) plus end-to-end Python->Node rotation subscriber replay are verified here; real-browser Playwright network traces and screenshots remain an explicit certification gate before Stage 1B public activation (`LiveExposure=public`) and Stage 1C frontend hardening.
- **Gates 1–3 Before Activation**: (1) Single authenticated probe with `/vega/v2/pitchapi-key` confirming plan tier & KMS encryption; (2) Stage 1A Shadow Mode real payload capture across regular, ET/PEN, VAR reversal, own goal, and scored/missed penalty matches before flipping `LiveExposure=public`; (3) `EXPLAIN (ANALYZE, BUFFERS)` on `DISCOVERY_SQL` against a production-scale snapshot.
