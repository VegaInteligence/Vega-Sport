# E2E Verification Evidence — Track A Prod Hotfix: Daily Outage, Infra Hygiene & PitchAPI Live (`OP-01`, `P1-12`, `P1-1`, `P1-2`, `P1-4`, Live P2s)

- **Date**: 2026-12-02
- **Branch**: `fix/prod-hotfix-daily-infra-live` (branched from `origin/main@f857d539`)
- **Worktree**: `/Users/lemonnierhugo/.gemini/antigravity/worktrees/d2e33795-d488-4492-b106-74247c758b94/swarm-infra-live-builder-33bfe06e`
- **Source Audit**: `/Users/lemonnierhugo/.gemini/antigravity/brain/f7b5a376-9506-4621-90bd-8fbd1725f5d3/vega-data-stack-joint-audit-2026-12-02.md`
- **Failure Modes Documented First**: [`backend/vega/live/FAILURE_MODES.md`](../../../../backend/vega/live/FAILURE_MODES.md) (`PL-31..PL-36`, documented BEFORE production code edits per `AGENTS.md`)

---

## 1. Environment & Inputs

- **PostgreSQL**: `PostgreSQL 18.3 (Debian 18.3-1.pgdg13+1) on aarch64-unknown-linux-gnu` listening on `127.0.0.1:55483`
- **Disposable Databases Policy**: ONLY disposable databases prefixed `vega_v2_ta_*` (`vega_v2_ta_live`, `vega_v2_ta_worker`, `vega_v2_ta_worker_opt`, `vega_v2_ta_deploy*`), dropped cleanly in `finally:` blocks. Zero touches to prod RDS, AWS, or other local DBs.
- **Python**: `Python 3.14.6` (`/Library/Frameworks/Python.framework/Versions/3.14/bin/python3`) with `psycopg 3.3.4`, `PyYAML 6.0.3`, `boto3`, `urllib3`
- **Node.js**: `v26.4.0`
- **CloudFormation Linter**: `cfn-lint==1.43.0` (exact CI version via `uvx cfn-lint==1.43.0`)
- **Docker**: Colima (`DOCKER_CONTEXT=colima`)
- **Strict File Ownership Boundary Verification**:
  - Zero edits under `backend/vega/panna/`, `backend/vega/store.py`, `backend/vega/xg.py`, `backend/vega/transfermarkt.py`, `backend/sql/`, `dashboard/frontend/`, or `infra/aws/deploy-roles.yaml`.
  - Zero SQL migrations introduced (`042_live.sql` untouched).

---

## 2. Scope Summary & RED -> GREEN Verification

All new tests were authored **before** modifying production code and verified RED first:

| Audit ID | Failure Mode / Fix | Files Changed | Verification |
| --- | --- | --- | --- |
| **OP-01** | Quote YAML 1.1 `'off'` scalars on `DailyTask` (`--calc-work`, `--transfermarkt`) & `BackfillTask` (`--calc-work`); replace broken substring test with YAML 1.1 parsed + `worker.main()` argv checks; ensure `run_daily_once()` emits `outcome=partial_error` (never `ok`) when any daily step or forced publish fails. | `infra/aws/worker.yaml`, `backend/vega/worker.py`, `backend/tests/test_vague3_infra_optimisations.py`, `backend/tests/test_worker.py` | RED reproduced YAML 1.1 `False` & `daily_once` `outcome=ok` masking step failure; GREEN verified parsed `str('off')`, `worker.main()` argv parsing, and `outcome=partial_error` + `failed_steps=elo`. |
| **P1-12 / F11** | Remove `V2_CALC_DATABASE_URL` from `BackfillTask`; guard `worker.py` so `calc_conn` is never opened when `--calc-work off` on backfill or `--side-work off` (while unlocked `DailyTask` `--side-work once` still opens `calc_conn` for `agg.*`). | `infra/aws/worker.yaml`, `backend/vega/worker.py`, `backend/tests/test_vague3_infra_optimisations.py`, `backend/tests/test_worker.py` | RED confirmed `V2_CALC_DATABASE_URL` in `BackfillTask` and `calc_conn` opened with `--calc-work off`; GREEN verified only `V2_DATABASE_URL` opened on backfill/side-off and both opened on unlocked daily-once. |
| **P1-12 / Alarms** | Add standalone EventBridge launch-stop (`TaskFailedToStart`) + crash-stop (`EssentialContainerExited`, `exitCode anything-but [0]`, `Threshold: 1`, NOT filtered by `group=service:vega-v2-worker`) + 24h missing-success alarms for `vega-v2-daily` (`Condition: Worker`) and `vega-v2-panna-sync` (`WatchPannaSync`/`PannaSync`); add `quota_embargo_unpersisted`, `db_reconnect_exhausted`, `broadcast_oversized` to `LiveCriticalErrorsFilter`; add alarms to Dashboard. | `infra/aws/alerts.yaml`, `infra/aws/deploy.sh`, `backend/tests/test_alerts.py` | RED confirmed missing alarms & filter tokens; GREEN verified `test_alerts.py` 30/30 (including JS CloudWatch filter pattern evaluation with 0 skips) + `cfn-lint==1.43.0` clean. |
| **P1-12 / F12** | Add `PANNA_SCHEDULE_STATE` validation/override in `deploy.sh`, save `CUR_PANNA_SCHEDULE`, pass `PannaScheduleState=DISABLED` during Step 3 / Step 4 `STOP=true`, drain running `vega-v2-panna-sync` tasks via `quiesce_panna_sync_tasks` (`wait_ecs_family_stopped vega-v2-panna-sync`) before `set_state unsafe=true`/`migrate_task`, restore `PANNA_SCHEDULE` in Step 5 & `on_exit()`, wire `WatchPannaSync`. | `infra/aws/deploy.sh`, `backend/tests/test_deploy_flow.py` | RED failed on missing `PANNA_SCHEDULE_STATE` guard & drain; GREEN verified end-to-end with Colima Docker + PG 18.3 in `test_TrackA_F12_native_panna_schedule_disable_drain_restore_and_override` + `test_deploy_grants.py` clean. |
| **P1-12 / Hygiene** | Sync `database.yaml` storage defaults (`AllocatedStorage: 120`, `MaxAllocatedStorage: 300`); add `StopTimeout: 60` and zero-permission least-privilege `PannaTaskRole` (`iam:PassRole` on `PannaScheduleRole`) on `PannaSyncTask`. | `infra/aws/database.yaml`, `infra/aws/worker.yaml`, `backend/tests/test_vague3_infra_optimisations.py` | RED failed on old defaults (`20`/`100`) & missing `StopTimeout`/role; GREEN verified via `test_vague3_infra_optimisations.py`, `test_panna_fargate_infra.py`, `test_cost_caps.py`, and `cfn-lint==1.43.0`. |
| **P1-1 (PL-31)** | Handle `HTTP 401 SUBSCRIPTION_SUSPENDED` identically to `403` in `pitchapi.py` (`status in (401, 403)`, `"SUBSCRIPTION_SUSPENDED"` in `known` & fallback tuple) and `pitchapi_adapter.py` (`AuthFailedError` on 401 or `SUBSCRIPTION_SUSPENDED`). | `backend/vega/pitchapi.py`, `backend/vega/live/pitchapi_adapter.py`, `backend/tests/test_live_pitchapi_e2e.py` | RED reproduced `401 SUBSCRIPTION_SUSPENDED` misclassified as `PROVIDER_ERROR`; GREEN verified both 401 and 403 raise `PitchError("SUBSCRIPTION_SUSPENDED")` & `AuthFailedError("SUBSCRIPTION_SUSPENDED")`. |
| **P1-2 (PL-32)** | Check `_MISS_PENALTY_RE.search(detail)` BEFORE score-field presence in `pitchapi_adapter.py` so `type="penalty", detail="Penalty missed", score="0-0"` classifies as `penalty_miss`, NEVER `penalty_goal`. | `backend/vega/live/pitchapi_adapter.py`, `backend/tests/test_live_pitchapi_e2e.py` | RED reproduced `penalty_goal` misclassification; GREEN verified `penalty_miss` and preserved real `penalty_goal`. |
| **P1-4 / F10 (PL-33)** | Emit/persist structured discovery->comparison funnel (`eligible`, `compared`, `matched`, `mismatched`, `skipped_reasons`) on match `handoff_audit` + idempotent daily `audit#handoff#<provider>#<YYYY-MM-DD>` records (30d TTL, excluded from `_is_meta_key`), and preserve append-only per-field `mismatch_history` (`detected` + `resolved` via `DELETE ... RETURNING`) with zero SQL migrations. | `backend/vega/live/handoff.py`, `backend/vega/live/store.py`, `backend/vega/live/ingestor.py`, `backend/tests/test_live_pitchapi_e2e.py` | RED confirmed missing `handoff_audit` & funnel persistence; GREEN verified PG 18.3 E2E (`ops.live_discrepancies` 042_live.sql contract preserved, `detected`+`resolved` history preserved, `forced_finish` skip tracked, idempotent daily funnel). |
| **Live P2s (PL-34..PL-36)** | `LiveStat.format_type` field alignment; defensive `status="in_play"`; late VAR score-drop tracking & goal cancellation on fresh dated `status="finished", live=False` final frame; broadcast `"state"` on `core_settled_status` (both `_refresh_tracked` terminal transition & `hand_over` settled completion, zero revision gap for `live-client.js`); non-mutating copy-before-`write_round` in `_force_finish` and `_finalize_provisional`. | `backend/vega/live/pitchapi_adapter.py`, `backend/vega/live/ingestor.py`, `backend/tests/test_live_pitchapi_e2e.py` | RED caught all 5 failure modes (and E2E caught `_refresh_tracked` missing broadcast / revision gap before `hand_over`); GREEN verified 90/90 PG live+worker tests and 13/13 Node live/live-client tests. |

---

## 3. Exact Reproducible Rerun Commands

```bash
# 1. Shell syntax & CloudFormation lint (exact CI cfn-lint==1.43.0)
bash -n infra/aws/deploy.sh \
  && uvx cfn-lint==1.43.0 --regions us-east-2 -- infra/aws/worker.yaml infra/aws/alerts.yaml infra/aws/database.yaml infra/aws/live.yaml \
  && uvx cfn-lint==1.43.0 --regions us-east-1 -- infra/aws/alerts-edge.yaml

# 2. Infra, alerts (with backend/api/node_modules for JS FilterPatternTest), capacity, cost caps, grants, CI zones & deploy daemon
PYTHONPATH=backend:backend/tests python3 -m unittest -v \
  backend/tests/test_vague3_infra_optimisations.py \
  backend/tests/test_alerts.py \
  backend/tests/test_api_capacity.py \
  backend/tests/test_deploy_state.py \
  backend/tests/test_panna_fargate_infra.py \
  backend/tests/test_cost_caps.py \
  backend/tests/test_deploy_grants.py \
  backend/tests/test_deploy_ci_guard.py \
  backend/tests/test_ci_zones.py \
  test_deploy_flow.DeployFakesDaemonTest

# 3. PG 18.3 Live E2E & Worker suites (disposable vega_v2_ta_live + vega_v2_ta_worker, dropped in finally)
python3 - <<'PY'
import os, subprocess, sys, psycopg
admin = "postgresql://postgres:postgres@127.0.0.1:55483/postgres"
dbs = ("vega_v2_ta_live", "vega_v2_ta_worker")
try:
    with psycopg.connect(admin, autocommit=True) as c:
        for db in dbs:
            c.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
            c.execute(f'CREATE DATABASE "{db}"')
    env = dict(os.environ, PYTHONPATH="backend:backend/tests",
               VEGA_V2_LIVE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_ta_live",
               VEGA_V2_WORKER_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_ta_worker")
    sys.exit(subprocess.run([sys.executable, "-m", "unittest",
        "backend/tests/test_live_pitchapi_e2e.py", "backend/tests/test_live.py", "backend/tests/test_worker.py"], env=env).returncode)
finally:
    with psycopg.connect(admin, autocommit=True) as c:
        for db in dbs:
            c.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
PY

# 4. PG 18.3 Vague 2 worker & perf BDD suites (disposable vega_v2_ta_worker_opt, dropped in finally)
python3 - <<'PY'
import os, subprocess, sys, psycopg
admin = "postgresql://postgres:postgres@127.0.0.1:55483/postgres"
db = "vega_v2_ta_worker_opt"
try:
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{db}"')
    env = dict(os.environ, PYTHONPATH="backend:backend/tests",
               VEGA_V2_TEST_DSN=f"postgresql://postgres:postgres@127.0.0.1:55483/{db}")
    sys.exit(subprocess.run([sys.executable, "-m", "unittest", "-v",
        "backend/tests/test_vague2_worker_optimisations.py", "backend/tests/test_perf_bdd_worker.py"], env=env).returncode)
finally:
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
PY

# 5. Colima Docker + PG 18.3 deploy_flow E2E scenarios (F12, GH348, GH340, VI-135j, Wave2)
DOCKER_CONTEXT=colima python3 - <<'PY'
import os, subprocess, sys, psycopg
admin = "postgresql://postgres:postgres@127.0.0.1:55483/postgres"
db = "vega_v2_ta_deploy"
try:
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{db}"')
    env = dict(os.environ, PYTHONPATH="backend:backend/tests", DOCKER_CONTEXT="colima",
               VEGA_V2_DEPLOY_FLOW_TEST_DSN=f"postgresql://postgres:postgres@127.0.0.1:55483/{db}")
    sys.exit(subprocess.run([sys.executable, "-m", "unittest", "-v",
        "test_deploy_flow.DeployFlowTest.test_TrackA_F12_native_panna_schedule_disable_drain_restore_and_override",
        "test_deploy_flow.DeployFlowTest.test_GH348_live_blocking_migration_disables_drains_and_bidirectional_auto_routing",
        "test_deploy_flow.DeployFlowTest.test_GH340_step4_skip_static_offline_merge_buildx_and_s3_head",
        "test_deploy_flow.DeployFlowTest.test_GH340_read_password_rotation_and_online_worker_template_update",
        "test_deploy_flow.DeployFlowTest.test_VI135_j_alerts_only_deploy_preserves_stack_state_and_guards",
        "test_deploy_flow.Wave2DeployPackageAndSsmTest"], env=env).returncode)
finally:
    with psycopg.connect(admin, autocommit=True) as c:
        for (name,) in c.execute("SELECT datname FROM pg_database WHERE datname LIKE 'vega\\_v2\\_ta\\_deploy%'").fetchall():
            c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
PY

# 6. Node live read-API & live-client contract tests
node --test backend/api/test/live.test.mjs tests/live-client.test.mjs
```

---

## 4. Actual Execution Results

| Suite / Check | Expected | Actual Result | Skips |
| --- | --- | --- | --- |
| `bash -n infra/aws/deploy.sh` | Exit 0 | **PASS** (exit 0) | 0 |
| `uvx cfn-lint==1.43.0` (`worker.yaml`, `alerts.yaml`, `database.yaml`, `live.yaml` in `us-east-2`; `alerts-edge.yaml` in `us-east-1`) | 0 errors, 0 warnings | **PASS** (0 errors, 0 warnings) | 0 |
| All `infra/aws/*.yaml` `Command` arrays YAML 1.1 boolean scan | 0 booleans | **PASS** (0 booleans) | 0 |
| `test_vague3_infra_optimisations.py` + `test_alerts.py` (30/30) + `test_api_capacity.py` + `test_deploy_state.py` + `test_panna_fargate_infra.py` + `test_cost_caps.py` + `test_deploy_grants.py` | 100% pass | **PASS** (94/94 OK) | 0 |
| `test_deploy_ci_guard.py` + `test_ci_zones.py` + `test_deploy_flow.DeployFakesDaemonTest` | 100% pass | **PASS** (43/43 OK in 15.9s) | 0 |
| PG 18.3 `test_live_pitchapi_e2e.py` + `test_live.py` + `test_worker.py` | 100% pass | **PASS** (90/90 OK in 30.1s) | 0 |
| PG 18.3 `test_vague2_worker_optimisations.py` + `test_perf_bdd_worker.py` | 100% pass | **PASS** (33/33 OK in 10.7s) | 0 |
| Colima Docker + PG 18.3 `test_deploy_flow.py` (`F12`, `GH348`, `GH340`, `VI-135j`, `Wave2`) | 100% pass | **PASS** (8/8 OK in 197.2s, clean `tearDownClass`) | 0 |
| Node `backend/api/test/live.test.mjs` + `tests/live-client.test.mjs` | 100% pass | **PASS** (13/13 OK in 90ms) | 0 |

## 5. Round 2 Verifier Bounce-Back Closure (`#216`: 1 P1 + 3 P2)

All 4 findings from `@infra-live-verifier` (`#216`; with `@coordinator` approval in `#220` for `infra/aws/deploy_state.py`) were addressed tests-first (RED -> GREEN):

| Finding | Fix | Regression Tests Added / Updated |
| --- | --- | --- |
| **P1-1 (`deploy.sh:904-933`)** | In `if [ "$COMPONENTS" = auto ]`, when `PANNA_SCHEDULE_STATE` is non-empty, select `COMPONENTS=all` directly (`echo "deploy: auto: selected all (PANNA_SCHEDULE_STATE=$PANNA_SCHEDULE_STATE requires a full Deploy)"`) and run `load_pitchapi_key`, `account_preflight`, `panna_preflight`, `trap on_exit EXIT` so unchanged/API-only commits never silently exit `"nothing to deploy"`. | `test_deploy_flow.py::test_TrackA_F12_native_panna_schedule_disable_drain_restore_and_override` (step 6: unchanged commit `DEPLOY_COMPONENTS=auto` + `PANNA_SCHEDULE_STATE=DISABLED` then `ENABLED`) |
| **P2-2 (`alerts.yaml:592-594,684-686`)** | Changed `DailyMissingSuccessAlarm` & `PannaSyncMissingSuccessAlarm` from `Period: 86400, EvaluationPeriods: 1` to `Period: 3600, EvaluationPeriods: 28, DatapointsToAlarm: 28` (28h = 24h cadence + 4h jitter/runtime grace) and updated descriptions. | `test_alerts.py::test_TrackA_standalone_daily_and_panna_sync_alarms_bypass_service_group_blind_spot` |
| **P2-3 (`worker.py:736-755,1503-1527`)** | Added `_active_daily_backoffs(worker, now)` scanning unexpired `dt > now` entries across `worker._retry_at` and `worker._persisted_retry_at` (hydrated from `ops.daily_steps`); `run_daily_once()` emits `outcome=partial_error` (never `ok`) while any step/season remains in retry backoff, returning `ok` once backoff expires and succeeds. | `test_worker.py::test_TrackA_OP01_daily_once_reports_partial_error_when_any_step_fails` (steps 2-4: in-RAM backoff, fresh container persisted `ops.daily_steps` backoff, clean retry recovery) |
| **P2-4 (`deploy_state.py`, `deploy.sh:856,1193,1212,1643`)** | Added backwards-compatible optional `before.panna_schedule` -> `STATE_BEFORE_PANNA_SCHEDULE` in `infra/aws/deploy_state.py` (defaults to `""` on older `state.json`, validates `""|DISABLED|ENABLED`); saved `before.panna_schedule` on first install and Step 4 stop; restored `STATE_BEFORE_PANNA_SCHEDULE` in `deploy.sh` recovery and `on_exit()` rollback. | `test_deploy_state.py::test_TrackA_before_panna_schedule_persists_and_stays_backwards_compatible` + `test_deploy_flow.py::test_TrackA_F12_native_panna_schedule_disable_drain_restore_and_override` (step 5b: failing migration `STATE_UNSAFE=true` then recovery Deploy restoring `PannaScheduleState=ENABLED` + `WatchPannaSync=true`) |

### Round 2 Verification Matrix

| Suite / Check | Result | Skips |
| --- | --- | --- |
| `bash -n infra/aws/deploy.sh` + `uvx cfn-lint==1.43.0` (`us-east-2` + `us-east-1`) | **PASS** (0 errors, 0 warnings) | 0 |
| Non-PG infra/alerts/state/grants/CI (`test_vague3_infra_optimisations`, `test_alerts` 30/30 w/ JS `FilterPatternTest`, `test_api_capacity`, `test_deploy_state` 9/9, `test_panna_fargate_infra`, `test_cost_caps`, `test_deploy_grants`, `test_deploy_ci_guard`, `test_ci_zones`, `DeployFakesDaemonTest`) | **PASS** (133/133 OK in 22.3s) | 0 |
| PG 18.3 `test_worker.py` + `test_vague2_worker_optimisations.py` + `test_perf_bdd_worker.py` | **PASS** (94/94 OK in 36.0s) | 0 |
| Colima Docker + PG 18.3 `test_deploy_flow.py` (`F12`, `GH157_h_i`, `GH348`, `GH340` x2, `VI-135j`, `Wave2` x3) | **PASS** (9/9 OK in 232.6s) | 0 |

## 6. Limitations & Cleanup Proof

- `tests/match-live-render.test.mjs` was not executed in this isolated worktree because `dashboard/node_modules` (`next/dist/compiled/babel/core`) is not installed in the worktree (`dashboard/frontend/` was NOT modified in Track A).
- Disposable PG 18.3 database cleanup verification (`SELECT datname FROM pg_database WHERE datname LIKE 'vega\_v2\_ta\_%'`): **`[]` (0 leftover databases)**.
- Temporary `backend/api/node_modules` symlink (used only for JS CloudWatch `FilterPatternTest` and `live.test.mjs`) removed before commit (`git status` clean of untracked build artifacts).
