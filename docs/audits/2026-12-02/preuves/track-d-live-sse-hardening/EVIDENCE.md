# Track D — PitchAPI Live SSE Hardening & Speed — E2E Validation Evidence

- **Branch**: `feat/pitchapi-live-sse-hardening-and-speed` (branched from `origin/main@ff8d886c`)
- **Date**: 2026-12-02 (Round 7 Final Hardening after Round 6 Adversarial Audit `#287`)
- **Scope**:
  - Round 1 (`fcaf50fc`): All 8 P1 bugfixes (`P1-1..P1-8`), all 7 Backend P2 fixes (`P2-1..P2-7`), and all 5 Backend Latency & Resilience Upgrades (`Upgrades #1–#5`), documented as failure modes `PL-37..PL-51` in `backend/vega/live/FAILURE_MODES.md`.
  - Round 2 (`232926df`): All **7 P1 + 8 P2** findings from Round 1 audit `#265` (`R1-P1-1..R1-P1-7`, `R1-P2-1..R1-P2-8`).
  - Round 3 (`fa41ac95`): All **3 P1 + 7 P2** findings from Round 2 audit `#271` (`R2-P1-1..R2-P1-3`, `R2-P2-1..R2-P2-7`).
  - Round 4 (`fcbe8881`): All **2 P1 + 5 P2** findings from Round 3 audit `#275` (`R3-P1-1..R3-P1-2`, `R3-P2-1..R3-P2-5`).
  - Round 5 (`53052883`): All **2 P1 + 5 P2** findings from Round 4 audit `#279` (`R4-P1-1..R4-P1-2`, `R4-P2-1..R4-P2-5`).
  - Round 6 (`a5d8dc9d`): All **6 P1 + 6 P2** findings from Round 5 audit `#283` (`R5-P1-1..R5-P1-6`, `R5-P2-1..R5-P2-6`).
  - Round 7 (Audit `#287` remediation): All **4 P1 + 3 P2** findings (`R6-P1-1..R6-P1-4`, `R6-P2-1..R6-P2-3`) + legacy `"rollover#ready"` `_is_meta_key()` hygiene.
- **Exclusions**: Stage 1C frontend (`dashboard/frontend/*` / `P2-8`, requires separate design mockup approval per `AGENTS.md`), Track B files, `.github/workflows/ci.yml`, `infra/aws/deploy-roles.yaml`, `backend/tests/deploy_fakes.py`, `backend/tests/test_worker.py`, and `backend/sql/*` (0 SQL migrations).

---

## 1. Environment & Disposable Setup

- **PostgreSQL**: Local PostgreSQL 18.3 at `postgresql://postgres@127.0.0.1:55483/postgres`.
- **Disposable DB isolation**: Every database-backed suite ran against a freshly created disposable DB (`vega_v2_td_*`, and `vega_v2_ta_td_*` for unedited `test_worker.py`), dropped cleanly in `finally:`. Zero prod AWS/RDS access.
- **Docker**: Colima (`macOS Virtualization.Framework`, aarch64, Docker Server `29.2.1`, socket `unix:///Users/lemonnierhugo/.colima/default/docker.sock`) used for `test_deploy_flow.py`.
- **Python**: Python 3.14 (`psycopg`, `urllib3 2.7.0`, `boto3`, `botocore`).
- **CloudFormation Linter**: `uvx cfn-lint`.
- **Node.js**: `node --test backend/api/test/live.test.mjs` (temporary read-only symlink `backend/api/node_modules` -> main workspace `node_modules` used solely during `test_alerts.py` and unlinked in `finally:`).

---

## 2. Strict Failure-Mode-First & RED-Before-GREEN Verification

- **Round 1 (`fcaf50fc`)**: Documented `PL-37..PL-51` in `FAILURE_MODES.md`, wrote 15 E2E tests (`test_PL37..test_PL51`), verified **`15/15 RED`** against `origin/main@ff8d886c` on `vega_v2_td_red`.
- **Round 2 (`232926df`)**: Updated `PL-37..PL-51`, added 8 failing-first E2E tests covering all 15 `#265` findings, verified **`8/8 RED`** against `fcaf50fc` on `vega_v2_td_r2_red`.
- **Round 3 (`fa41ac95`)**: Split bundled Round 2 P2 test into 6 focused tests, added 10 failing-first E2E tests covering all 10 `#271` findings, verified **`10/10 RED`** against `232926df` on `vega_v2_td_r3_red`.
- **Round 4 (`fcbe8881`)**: Added 7 failing-first E2E tests covering all 7 `#275` findings, verified **`7/7 RED`** against `fa41ac95` on `vega_v2_td_r4_red`.
- **Round 5 (`53052883`)**: Added 7 failing-first E2E tests covering all 7 `#279` findings, verified **`7/7 RED`** against `fcbe8881` on `vega_v2_td_r5_red`.
- **Round 6 (`a5d8dc9d`)**: Added 12 failing-first E2E tests covering all 12 `#283` findings, verified **`12/12 RED`** against `53052883` on `vega_v2_td_r6_red`.
- **Round 7 (Audit `#287` Remediation)**: Updated `PL-42/PL-45/PL-48/PL-49` in `FAILURE_MODES.md` first, added **7 failing-first E2E tests** (`test_R7_P1_1_...` through `test_R7_P2_3_...`) covering all 7 `#287` findings + legacy `"rollover#ready"` hygiene, and verified **`7/7 RED`** (6 assertion failures + 1 unhandled `ClientError: ProvisionedThroughputExceededException` in PG reconnect) against unmodified `a5d8dc9d` on disposable `vega_v2_td_r7_red` before editing production code.

---

## 3. Summary of Round 7 Audit Fixes (`R6-P1-1..R6-P1-4` & `R6-P2-1..R6-P2-3`)

### P1 Fixes (4)
- **R6-P1-1 (`stream.py`, `pitchapi_adapter.py`)**: Captured `error_received_at = _clk()` when SSE `event: error` arrives and propagated `received_at=error_received_at` on `"closed"` notices across both current and retired slots in `_stream_control()`; sampled post-fetch `done_now = self.clock()` in `poll()` for BOTH `now` and `received_at`; anchored `RATE_LIMIT_EXCEEDED` `new_embargo = receipt + timedelta(seconds=embargo)` and skipped setting `_embargo_until` / persisting embargo (and guarded `_stream_account_refusal`) when `new_embargo <= now`.
- **R6-P1-2 (`pitchapi_adapter.py`)**: Passed `persist_embargo=False` (carrying `Retry-After` as `reset_seconds` when header omits `X-Quota-Reset`) into `_sync_quota_headers()` for `DAILY_QUOTA_EXCEEDED`; suppressed superseded 429s with zero embargo when durable store already holds a strictly newer healthy window (`rec_rst > target + 60` and `rec_rem > quota_reserve`); returned cleanly with zero embargo whenever computed `target <= now` (zero 60 s spillover on expired `X-Quota-Reset: 0` or pre-midnight 429 drained after `00:00:00Z`).
- **R6-P1-3 (`infra/aws/deploy.sh`)**: Captured `deploy_live_started_epoch=$(date +%s)` before pre-stack ECS listing; unconditionally validated non-empty post-stack `IngestorTaskDefinition` whenever `LIVE_PROVIDER` & `prev_live_provider` are non-empty (fail-closed across both Pass 1 and Pass 2 paths, incl. `ff8d886c` first upgrade); when `pass1_rollover_at` is empty, `new_live_td != prev_live_td`, and post-stack `RUNNING` is empty, also checked `ecs list-tasks --desired-status STOPPED` + `ecs describe-tasks` (up to 100 ARNs, fail-closed on errors) for any old-revision task with `stoppedAt >= deploy_live_started_epoch` to schedule Pass 2 `RolloverSchedule`.
- **R6-P1-4 (`store.py`, `ingestor.py`)**: Implemented 2-phase handoff mutual exclusion on `backup#rollover#ready` via `claim_rollover_handoff(ready_owner, incumbent, now=...)` (preserved across successor heartbeats in both `MemoryStore` and `DynamoStore` via conditional `UpdateItem` before `PutItem`), stopping the incumbent ONLY when `claim_rollover_handoff()` succeeds; on successor wait timeout, executed conditional `clear_rollover_ready(owner, force=False)` (`attribute_not_exists(claimed_by)`) and extended `lease_deadline` by `+35 s` (`ROLLOVER_CLAIM_EXTENSION_SECONDS`) when `claimed_by` is already set, clearing with `force=True` in `finally:`; also kept legacy `"rollover#ready"` excluded in `_is_meta_key()`.

### P2 Fixes (3)
- **R6-P2-1 (`pitchapi_adapter.py`)**: Classified due quiet REST confirmations on open streams as Tier 1 in `poll_priority()` (matching `_is_priority_state()` so quiet confirmations rotate fairly with REST-only `in_play` matches at low RPM).
- **R6-P2-2 (`ingestor.py`)**: Bumped `ROLLOVER_GRACE_DEFAULT` from `120.0` to `210.0` so fallback Pass 2 `RolloverSchedule` (`now + 90 s` after Pass 1 + EventBridge/Fargate jitter) lands well inside grace.
- **R6-P2-3 (`ingestor.py`)**: Wrapped `store.lease(...)` inside the PostgreSQL reconnect handler with `except _BOTO_ERRORS:` using bounded `store_err_since >= DB_RECONNECT_MAX_SECONDS` recovery, clearing caches and resetting `_last_lease_at = None` (`lease_needs_reconfirm = True`) so lease ownership re-confirms cleanly on recovery.

---

## 4. Round 7 GREEN Verification Results (0 Skips Across Every Suite)

| Suite / Check | Scope | Result | Skips | Runtime |
| --- | --- | --- | --- | --- |
| `backend/tests/test_live_pitchapi_stream_e2e.py` | **100 E2E tests** (29 `#360` + 15 R1 + 13 R2 [7 P1 + 6 split P2] + 10 R3 + 7 R4 + 7 R5 + 12 R6 + 7 R7) on PG 18.3 (`vega_v2_td_r7_stream`) | **100/100 OK** | **0** | 30.88 s |
| `backend/tests/test_live_pitchapi_e2e.py` | 23 PitchAPI live E2E & contract tests on PG 18.3 (`vega_v2_td_r7_live`) | **23/23 OK** | **0** | combined 5.30 s |
| `backend/tests/test_live.py` | 6 core live ingestor/store/AppSync tests on PG 18.3 (`vega_v2_td_r7_live`) | **6/6 OK** | **0** | combined 5.30 s |
| `backend/tests/test_alerts.py` | 30 alarm/filter/CloudFormation tests (incl. `stream_breaker_opened`) | **30/30 OK** | **0** | 0.47 s |
| `backend/tests/test_deploy_state.py` | 9 deploy state / maintenance tests | **9/9 OK** | **0** | combined 16.32 s |
| `backend/tests/test_deploy_grants.py` | 14 IAM / CloudFormationRole / DeployRole parity tests | **14/14 OK** | **0** | combined 16.32 s |
| `backend/tests/test_vague3_infra_optimisations.py` | 13 infra optimisation tests (incl. `VAGUE3_9` live stack) | **13/13 OK** | **0** | combined 16.32 s |
| `backend/tests/test_ci_zones.py` | 31 CI zone routing tests | **31/31 OK** | **0** | combined 16.32 s |
| `backend/tests/test_worker.py` | 61 worker tests on PG 18.3 (`vega_v2_ta_td_r7_worker`) | **61/61 OK** | **0** | 35.70 s |
| `backend/tests/test_deploy_flow.py` (Round 1 full + Round 7 live/daemon/Wave2 re-run) | Full **58/58 OK** (Round 1, 1372.63 s) + Round 7 targeted **7/7 OK** (`DeployFakesDaemonTest`, `test_GH348_live_blocking_migration_*`, `Wave2DeployPackageAndSsmTest`) on Colima 29.2.1 + PG 18.3 (`vega_v2_td_r7_deploy_flow`) | **58/58 + 7/7 OK** | **0** | 70.82 s (R7) |
| `node --test backend/api/test/live.test.mjs` | 6 Node Live Read API tests | **6/6 pass** | **0** | 0.08 s |
| `uvx cfn-lint` (`us-east-2` 8 templates + `us-east-1` 3 templates) | All 11 CloudFormation templates | **PASS (0 errors, 0 warnings)** | — | ~4 s |
| `bash -n infra/aws/deploy.sh` | Shell syntax validation | **PASS** | — | <0.1 s |
| `python3 -m py_compile` (all modified `.py` files) | Bytecode syntax verification | **PASS** | — | <0.5 s |

**Total distinct automated checks**: **351/351 tests PASS (`0` failed, `0` skipped)** (`300` executed fresh in Round 7 + full `58/58` deploy_flow in Round 1 with `7/7` live/daemon/Wave2 re-run in Round 7) + `cfn-lint` (11/11 templates) + `bash -n` + `py_compile`.

---

## 5. Measured Local SSE & REST Latency Snapshot (Round 7 Run)

Captured by setting `VEGA_LIVE_LATENCY_EVIDENCE=<output-path.json>` during `test_live_pitchapi_stream_e2e.py` (synthetic local HTTP/1.1 wire + PG 18.3; the optional temporary output file is deleted after embedding its values below so the git working tree remains clean):

```json
{
  "rest_fast_goal_with_slow_sibling": {
    "description": "local synthetic REST round: fast match answers at once with a goal, sibling answers after 3.0 s",
    "fast_goal_committed_after_round_start_ms": 14.7,
    "slow_sibling_committed_after_round_start_ms": 3020.0,
    "slow_sibling_returned_after_round_start_ms": 3019.1
  },
  "stream_change_to_commit": {
    "description": "local SSE server write -> DynamoDB-compatible commit + broadcast, via main()",
    "max_ms": 2.5,
    "median_ms": 0.56,
    "min_ms": 0.43,
    "n": 21,
    "p95_ms": 0.92
  }
}
```

---

## 6. Exact Rerun Commands

```bash
# 1. PitchAPI Live SSE E2E (100 tests, disposable PG 18.3 DB; set VEGA_LIVE_LATENCY_EVIDENCE=/tmp/live-latency.json to capture latency JSON)
python3 - <<'PY'
import os, subprocess, sys, psycopg
admin = "postgresql://postgres@127.0.0.1:55483/postgres"
db = "vega_v2_td_stream_repro"
with psycopg.connect(admin, autocommit=True) as c:
    c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
    c.execute(f"CREATE DATABASE {db}")
try:
    env = dict(
        os.environ,
        PYTHONPATH="backend:backend/tests",
        VEGA_V2_LIVE_TEST_DSN=f"postgresql://postgres@127.0.0.1:55483/{db}",
        VEGA_LIVE_LATENCY_EVIDENCE="/tmp/vega-live-latency-repro.json",
    )
    sys.exit(subprocess.run([sys.executable, "-m", "unittest", "-v", "backend/tests/test_live_pitchapi_stream_e2e.py"], env=env).returncode)
finally:
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
PY

# 2. Live PitchAPI E2E + Core Live (29 tests, disposable PG 18.3 DB)
python3 - <<'PY'
import os, subprocess, sys, psycopg
admin = "postgresql://postgres@127.0.0.1:55483/postgres"
db = "vega_v2_td_live_repro"
with psycopg.connect(admin, autocommit=True) as c:
    c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
    c.execute(f"CREATE DATABASE {db}")
try:
    env = dict(os.environ, PYTHONPATH="backend:backend/tests", VEGA_V2_LIVE_TEST_DSN=f"postgresql://postgres@127.0.0.1:55483/{db}")
    sys.exit(subprocess.run([sys.executable, "-m", "unittest", "-v", "backend/tests/test_live_pitchapi_e2e.py", "backend/tests/test_live.py"], env=env).returncode)
finally:
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
PY

# 3. Alerts, Deploy State/Grants, Vague3 Infra, CI Zones (97 tests)
PYTHONPATH=backend:backend/tests python3 -m unittest -v \
  backend/tests/test_alerts.py \
  backend/tests/test_deploy_state.py \
  backend/tests/test_deploy_grants.py \
  backend/tests/test_vague3_infra_optimisations.py \
  backend/tests/test_ci_zones.py

# 4. Worker (61 tests, disposable PG 18.3 DB)
python3 - <<'PY'
import os, subprocess, sys, psycopg
admin = "postgresql://postgres@127.0.0.1:55483/postgres"
db = "vega_v2_ta_td_worker_repro"
with psycopg.connect(admin, autocommit=True) as c:
    c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
    c.execute(f"CREATE DATABASE {db}")
try:
    env = dict(os.environ, PYTHONPATH="backend:backend/tests", VEGA_V2_WORKER_TEST_DSN=f"postgresql://postgres@127.0.0.1:55483/{db}")
    sys.exit(subprocess.run([sys.executable, "-m", "unittest", "-v", "backend/tests/test_worker.py"], env=env).returncode)
finally:
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
PY

# 5. Deploy Flow Live & Daemon Subset (7 tests; or omit class args for all 58 scenarios)
python3 - <<'PY'
import os, subprocess, sys, psycopg
admin = "postgresql://postgres@127.0.0.1:55483/postgres"
db = "vega_v2_td_deploy_flow_repro"
with psycopg.connect(admin, autocommit=True) as c:
    for (name,) in c.execute("SELECT datname FROM pg_database WHERE datname LIKE 'vega\\_v2\\_td\\_deploy\\_flow\\_repro%'").fetchall():
        c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    c.execute(f"CREATE DATABASE {db}")
try:
    env = dict(os.environ, PATH="/Users/lemonnierhugo/.local/bin:" + os.environ.get("PATH", ""), DOCKER_HOST="unix:///Users/lemonnierhugo/.colima/default/docker.sock", PYTHONPATH="backend:backend/tests", VEGA_V2_DEPLOY_FLOW_TEST_DSN=f"postgresql://postgres@127.0.0.1:55483/{db}")
    sys.exit(subprocess.run([
        sys.executable, "-m", "unittest", "-v",
        "backend.tests.test_deploy_flow.DeployFakesDaemonTest",
        "backend.tests.test_deploy_flow.DeployFlowTest.test_GH348_live_blocking_migration_disables_drains_and_bidirectional_auto_routing",
        "backend.tests.test_deploy_flow.Wave2DeployPackageAndSsmTest",
    ], env=env).returncode)
finally:
    with psycopg.connect(admin, autocommit=True) as c:
        for (name,) in c.execute("SELECT datname FROM pg_database WHERE datname LIKE 'vega\\_v2\\_td\\_deploy\\_flow\\_repro%'").fetchall():
            c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
PY

# 6. CloudFormation lint, shell syntax, Node Read API live tests
uvx cfn-lint -r us-east-2 -- infra/aws/live.yaml infra/aws/alerts.yaml infra/aws/worker.yaml infra/aws/database.yaml infra/aws/api.yaml infra/aws/account.yaml infra/aws/budget.yaml infra/aws/deploy-roles.yaml
uvx cfn-lint -r us-east-1 -- infra/aws/alerts-edge.yaml infra/aws/edge-logs.yaml infra/aws/waf.yaml
bash -n infra/aws/deploy.sh
node --test backend/api/test/live.test.mjs
```

---

## 7. Post-Run Hygiene Checks

- **PG 18.3 disposable DB cleanup**: Verified `SELECT datname FROM pg_database WHERE datname LIKE 'vega_v2_td_%' OR datname LIKE 'vega_v2_ta_td_%'` -> `[]` (0 leftover DBs).
- **Strict Track D file ownership boundary**: Verified exact 20-file Track D diff vs `origin/main@ff8d886c`; 0 edits outside owned paths.
- **SQL migrations**: 0 (`backend/sql/*` untouched).
- **Frontend**: 0 (`dashboard/frontend/*` untouched; Stage 1C `P2-8` deferred pending mockup approval).
