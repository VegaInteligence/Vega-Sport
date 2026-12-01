# E2E Verification Evidence — PitchAPI Live Data Integration (GH #348 / VI-191)

- **Date**: 2026-12-01 (Round 3 remediation after Fable + Astra `gpt-6.2-astra` `max` Round 2 review, rebased cleanly onto `origin/main@a8ba439d`)
- **Branch**: `feat/pitchapi-live` (rebased onto `origin/main@a8ba439d`, integrating `#349`..`#352`)
- **Workspace**: `/Users/lemonnierhugo/.gemini/antigravity/worktrees/d2e33795-d488-4492-b106-74247c758b94/swarm-live-builder-6a188ad3`
- **Failure Modes Documented First**: `backend/vega/live/FAILURE_MODES.md` (`PL-01..PL-30`)
- **Architecture Blueprint**: `/tmp/pitchapi_live_architecture.md` (Fable + Astra `gpt-6.2-astra` `max` reviewed)
- **Phase 1 Operational Selections**:
  - **Option A DB Connections**: `CONNECTION_LIMITS["collect"] = 10` (`backend/vega/migrate.py`) + `+4` on `DatabaseConnectionsAlarm` (`114/110/96/92`), synced in `test_account_capacity.py` and `backend/account/DEPLOYMENT.md`. Verified post-`#349` (`DailyTask` + `media` child): simultaneous worst-case peak `collect` = `1 (collector) + 1 (media) + 1 (tm) + 1 (backfill) + 1 (daily) + 2 (live rollover) = 7 <= 10` (+3 reconnect headroom). Zero SQL migration and zero new SSM secret.
  - **Layer 1 Kill Switch / Rollout Self-Stop**: `scheduler:GetSchedule` every 30 s (`IngestorRole` grant + `ScheduleGuard` reading ECS Task Metadata V4 `family:revision`, retrying & failing closed `schedule_metadata_failed` in ECS instead of adopting schedule target, fail-safe stop after 3 errors / 90 s, latched `_should_stop()`) + `disable_live_stack` & fail-closed `wait_live_ingestor_stopped` (inspecting both `RUNNING` and `STOPPED` desired states via `ecs:DescribeTasks` until every task reaches `lastStatus=STOPPED`, up to 45 s) in `infra/aws/deploy.sh` (zero `deploy-roles.yaml` `DeployGrants` bump required; stays `3`).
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
#    deploy state/grants/ci_guard, CI zones, and wait_live_ingestor_stopped shell daemon tests (ZERO skips)
PYTHONPATH=backend:backend/tests python3 -m unittest \
  backend.tests.test_alerts \
  backend.tests.test_api_capacity \
  backend.tests.test_account_capacity \
  backend.tests.test_cost_caps \
  backend.tests.test_account_deploy \
  backend.tests.test_vague3_infra_optimisations \
  backend.tests.test_deploy_state \
  backend.tests.test_deploy_grants \
  backend.tests.test_deploy_ci_guard \
  backend.tests.test_ci_zones \
  backend.tests.test_deploy_flow.DeployFakesDaemonTest

# 3. PG-backed Worker & Vague 2 worker optimisations suites (includes #349 DailyTask + GH348 deferrals, ZERO skips)
VEGA_V2_WORKER_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_worker_test" \
  VEGA_V2_AGG_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_agg_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest \
    backend/tests/test_worker.py backend/tests/test_vague2_worker_optimisations.py

# 4. Colima Docker + PG 18.3 deploy-flow suites (GH348 RUNNING+STOPPING drain + range preflight +
#    #351 Wave 2 prebuilt packages + WAF_PROBES + C7-5 + VI-135 i/j/k + DeployFakesDaemonTest, ZERO skips)
DOCKER_HOST="unix:///Users/lemonnierhugo/.colima/default/docker.sock" \
  VEGA_V2_DEPLOY_FLOW_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_deploy_flow_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest \
    backend.tests.test_deploy_flow.DeployFlowTest.test_GH348_live_blocking_migration_disables_drains_and_bidirectional_auto_routing \
    backend.tests.test_deploy_flow.DeployFlowTest.test_GH203_C7_wave2_prebuilt_packages_fallback_and_waf_probes \
    backend.tests.test_deploy_flow.DeployFlowTest.test_VI135_i_api_only_deploy_and_guards \
    backend.tests.test_deploy_flow.DeployFlowTest.test_VI135_j_alerts_only_deploy_preserves_stack_state_and_guards \
    backend.tests.test_deploy_flow.DeployFlowTest.test_VI135_k_auto_component_selection_and_safe_fallback \
    backend.tests.test_deploy_flow.Wave2DeployPackageAndSsmTest \
    backend.tests.test_deploy_flow.DeployFakesDaemonTest

# 5. All Node API, edge-TTL, optimisations, live client, match render, and forecast suites (ZERO skips)
VEGA_V2_API_NODE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_api_node_test" \
  node --test --test-concurrency=1 \
    backend/api/test/live.test.mjs \
    backend/api/test/edge-ttl.test.mjs \
    backend/api/test/optimisations.test.mjs \
    tests/live-client.test.mjs \
    tests/match-live-render.test.mjs \
    tests/forecasts.test.mjs

# 6. CloudFormation lint (us-east-2 and us-east-1) + deploy.sh syntax check + live.yaml exhaustive 0..20000 regex check
bash -n infra/aws/deploy.sh
python3 -c 'import sys, cfnlint.runner; sys.argv = ["cfn-lint", "--regions", "us-east-2", "--", "infra/aws/live.yaml", "infra/aws/alerts.yaml", "infra/aws/deploy-roles.yaml"]; sys.exit(cfnlint.runner.main())'
python3 -c 'import sys, cfnlint.runner; sys.argv = ["cfn-lint", "--regions", "us-east-1", "--", "infra/aws/alerts-edge.yaml"]; sys.exit(cfnlint.runner.main())'
```

---

## 3. Observed Pass/Fail Results (Round 3 — Post-Rebase on `origin/main@a8ba439d`)

| Suite / Check | Result | Skipped | Duration | Coverage |
|---|---:|---:|---:|---|
| `test_live_pitchapi_e2e` + `test_live` (PG 18.3) | **24 / 24 PASS** | 0 | 6.18s | `PL-01..PL-30` + Round 2 & Round 3 pure + real-PG E2E reproducers (`P1-01..P1-15`, `Fable P1-1`, `P2-01..P2-11`) |
| Non-PG Python (`test_alerts`, `test_api_capacity`, `test_account_capacity`, `test_cost_caps`, `test_account_deploy`, `test_vague3_infra_optimisations`, `test_deploy_state`, `test_deploy_grants`, `test_deploy_ci_guard`, `test_ci_zones`, `DeployFakesDaemonTest`) | **155 / 155 PASS** | 0 | 124.55s | Capacity sum `104`, `provider_paused=true`, `LiveSchedulerDroppedAlarm`, expanded `LiveCriticalErrorsFilter`, bounded whole-integer `live.yaml` patterns, `STOPPING` drain shell tests |
| `test_worker` + `test_vague2_worker_optimisations` (PG 18.3) | **77 / 77 PASS** | 0 | 24.48s | `#349` `DailyTask` + `PL-19` deferrals emitting exactly 1 `provider_paused=true` across `ok`/`lease_lost`/`failed` |
| `test_deploy_flow` (Colima Docker + PG 18.3: `GH348`, `GH203_C7`, `VI135_i/j/k`, `Wave2DeployPackageAndSsmTest`, `DeployFakesDaemonTest`) | **10 / 10 PASS** | 0 | 134.04s | Blocking migration (`197_gh348_blocking.sql`) disables schedule, drains both `RUNNING` & `STOPPING` tasks, range preflight (`5`, `301`, `0`, `551`, `15001`, `499`, `12001`), missing `deployed.live_sha` reconciliation, `#351` compatibility |
| Node (`live.test.mjs`, `edge-ttl.test.mjs`, `optimisations.test.mjs`, `live-client.test.mjs`, `match-live-render.test.mjs`, `forecasts.test.mjs` with PG DSN) | **39 / 39 PASS** | 0 | 7.38s | Generation-switch race retry & parent confirmation re-read (`P1-02`), fail-closed exposure, `removed` tombstones, `503 no-store Retry-After: 1`, client/render/forecasts |
| `cfn-lint` (`live.yaml`, `alerts.yaml`, `deploy-roles.yaml`, `alerts-edge.yaml`) + `bash -n infra/aws/deploy.sh` + exhaustive `live.yaml` regex check (`0..20000`) | **PASS (0 warnings/errors)** | 0 | ~5s | Regional CFN lint + bash syntax + exact bounded whole-integer validation |

---

## 4. Round 3 Red-to-Green Remediations Verified (Post-Rebase)

All Round 2 blockers from **Fable** (`0 P0, 1 P1, 7 P2`) and **Astra** (`0 P0, 15 P1, 11 P2`) were reproduced red-first in committed tests before fixing:

1. **Astra P1-01 (Interrupted Staged Write)**: Multi-chunk `write_round()` stages children into a fresh integer `staging_generation` with a deterministic `staging_manifest` and `staging_completed_chunks` fence verified on every chunk; recovery on a later poll (even with `events=[]`) rebuilds cleanly in `target_gen > staging_generation` from the last committed generation only, so orphaned partial staged children can never leak into HTTP 200.
2. **Astra P1-02 (Reader Generation Switch Race)**: `backend/api/src/live.mjs` treats any child with `generation > stateGen` as racing, re-reads parent consistently AFTER reading children, and verifies `live && staging !== true && generation === stateGen && revision === revision` before serving HTTP 200 (failing closed with `503 Cache-Control: no-store Retry-After: 1` after 4 attempts).
3. **Astra P1-03 (Mid-Game Partition Rotation)**: `_migrate_rotated_partition()` creates `m_new` as `staging=True` with `rotation_source`/`rotation_source_gen`/`rotation_source_rev`, resumes interrupted copies cleanly, copies ONLY committed `source_gen` children (never hidden prior-generation children), retires `m_old` fenced with match lease only after `m_new` commits, broadcasts `replaced_by` on `m_old`, and never lets `_refresh_tracked` leave two active partitions pointing at `m_new`.
4. **Fable P1-1 / Astra P1-04 / Fable P2-2 / Fable P2-6 (Per-Match Lease Fencing & Expiry Repair)**: Introduced `MatchFenceError` distinct from global `LeaseLostError` (`lease#ingestor` only) with 100% parity between `MemoryStore` and `DynamoStore` (including unreachable branch removal in `DynamoStore.set_expiry` and `touch_watermarks` returning `False` on owner mismatch); `_propagate_expiry()`, `hand_over()`, and `_refresh_tracked()` acquire the per-match lease and reload fresh state before fenced writes, bail cleanly if held by another owner, and isolate `MatchFenceError` per match in `step()`.
5. **Astra P1-05 (Timed-Out `poll_batch` Future Tracking)**: `PitchApiLiveAdapter` tracks persistent `_inflight` futures across rounds, submits only into genuinely free slots (`max_workers - len(_inflight)`), charges quota only at actual dispatch, drains all completed control responses (`DAILY_QUOTA_EXCEEDED`, `429`, `401`, `X-Quota-*`) even after match snapshots expire (`drain_inflight()`), and cancels unstarted work in `close()`.
6. **Astra P1-06 (Restart-Safe 10s Floor on Failed Polls)**: `on_dispatch` persists fenced `last_polled_at` immediately before HTTP submission so even a `503 LIVE_UNAVAILABLE` or timeout enforces the 10 s floor across immediate restarts.
7. **Astra P1-07 (Durable Cross-Midnight Embargo Ordering)**: `record_provider_quota()` writes monotonic `quota#account` embargo FIRST before UTC-day telemetry in both `DynamoStore` and `MemoryStore`.
8. **Astra P1-08 (Wave-Order-Independent Plan Breaker)**: Deferred wave-level `PLAN_UPGRADE_REQUIRED` evaluation to the end of `poll_batch()` and cleared `_plan_breaker_until = None` on any successfully normalized current-season 200 (preserving independent quota/auth pauses, with zero spurious `scope=global` alarm noise).
9. **Astra P1-09 (`ScheduleGuard` ECS Metadata & Latched Stop)**: In ECS (`ECS_CONTAINER_METADATA_URI_V4`), `ScheduleGuard` retries metadata V4 reads and fails closed (`schedule_metadata_failed`) instead of adopting the schedule's target revision; `_should_stop()` latches `stop_reason` and gates dispatch, commit, and publish.
10. **Astra P1-10 / Fable P2-5 / Astra P2-09 (Blocking Migration `STOPPING` Drain & Bounded Whole-Integer Params)**: `wait_live_ingestor_stopped()` lists `vega-v2-live` tasks across both `RUNNING` and `STOPPED` desired states and verifies every task reports `lastStatus=STOPPED` via `ecs:DescribeTasks` (re-confirming `RUNNING` is empty); `deploy.sh` preflight validates exact numeric ranges before any AWS call; `live.yaml` enforces exact bounded whole-integer `AllowedPattern` regexes (`10..300`, `1..550`, `0..15000`, `500..12000`).
11. **Astra P1-11 & P1-12 (Goal Deficit, Elapsed Minute Enrichment & Cancellation Stability)**: `_reconcile_durable()` tracks unresolved scoreboard-vs-ledger goal deficit across frames (allocating distinct `seq` for close braces `10'/13'` and lagging `80'` goals), uses elapsed `(minute + added)` in Tier 2/3 (preserving `seq 1` on anonymous `48' -> 45+3'`), requires a genuine score increase (`ns > ps`) before reinstating cancelled goals (suppressing stale same-score reappearances without creating `seq+1`), and restricts Tier 5a-ii phantom removal to when stored active goals actually exceed `ns`.
12. **Astra P1-13 (Explicit Boolean `live` Flag)**: `normalize_live_snapshot()` requires `"live" in data and isinstance(data["live"], bool)` (rejecting missing/`null` `live` with `LiveError("INVALID_LIVE_FLAG")`).
13. **Astra P1-14 / Fable P2-1 (Resumable Core `suspended`)**: Removed `"suspended"` from `handoff.SETTLED_STATUSES` and included `'suspended'` in `DISCOVERY_SQL` so core `in_play -> suspended -> in_play` stays resumable and continues polling.
14. **Astra P1-15 / Fable P2-4 (`QueryCanceled` Isolation)**: Isolated per-fixture `psycopg.errors.QueryCanceled` in normalization, `apply`, and `hand_over` so healthy sibling fixtures commit normally; throttled `track()` `QueryCanceled` retries when active cached states exist while preserving retry-on-open-connection when idle.
15. **P2 Closures (`P2-01..P2-09`, `P2-11`, `Fable P2-3`)**: Missing `deployed.live_sha` forces one full reconciliation (`deploy_components.py`); shared `connect()` moved into full-deploy-routed `backend/vega/store.py` and merges DSN `options` before appending `-c statement_timeout=5000`; `DynamoStore.set_expiry()` packs child updates by BOTH item count and stored item bytes (`<= MAX_TX_BYTES`); `worker.py` emits exactly one `provider_paused=true` token per pause (`WorkerProviderDeferralsFilter`); added `LiveSchedulerDroppedAlarm` (`InvocationDroppedCount`) and expanded `LiveCriticalErrorsFilter` (`lease_lost`, `schedule_check_failed`, `schedule_metadata_failed`, `db_query_timeout`); excluded `key_retired`/`out_of_scope`/`live_finalized` from `active_in_play` and freshness EMF; reserved distinct concurrent local-interval slots under `_lock` in `PitchClient`; preserved `period=None` on ambiguous plain stoppage minutes (`46..55`, `91..105`).

---

## 5. Remaining Pre-Rollout Gates & Explicit Scope Boundaries

- **Not Verified Locally**: Real AWS (DynamoDB engine, EventBridge Scheduler, ECS Fargate, CloudWatch alarms/metric filters), real PitchAPI `/v1/matches/{id}/live` endpoint responses, and real browser sessions. All DynamoDB and ECS interactions were verified via request-capturing unit/contract harnesses, `deploy_fakes.py` + Colima Docker, and regional `cfn-lint`.
- **Phase 1 Zero-SQL-Migration Tradeoff (`Astra P2-10` 8-Digit Fallback IDs)**: `link.py` formats fallback IDs as `f"{prefix}_v{int(ident):07d}"` (identical to `012_api_views.sql` `api.public_id` for all IDs `< 10^7`; current database IDs are `< 500k`). Because Phase 1 explicitly avoids adding a SQL migration, aligning `api.public_id` for `>= 10^7` IDs requires a coordinated SQL migration only if entity IDs ever approach `10^7`.
- **Spec-Level Quota Budget Tradeoff (`Fable P2-7`)**: Per `PL-20`, a fixture returning `503 LIVE_UNAVAILABLE` backs off to 30 s over its 3 h match window (~360 calls); operator budget awareness applies when `LiveDailyBudget=4000`.
- **Stage 1A Scope Boundary (`PL-30` / `Astra P2-14` Browser Evidence)**: This PR delivers **Stage 1A Shadow Mode** (`LiveProvider: ''`, `LiveExposure: 'off'`, zero frontend edits). Handler-level, live-client, match-render, and forecast Node contracts (`39/39`) are verified here; real-browser Playwright network traces and screenshots remain an explicit certification gate before Stage 1B public activation (`LiveExposure=public`) and Stage 1C frontend hardening.
- **Gates 1–3 Before Activation**: (1) Single authenticated probe with `/vega/v2/pitchapi-key` confirming plan tier & KMS encryption; (2) Stage 1A Shadow Mode real payload capture across regular, ET/PEN, VAR reversal, own goal, and scored/missed penalty matches before flipping `LiveExposure=public`; (3) `EXPLAIN (ANALYZE, BUFFERS)` on `DISCOVERY_SQL` against a production-scale snapshot.
