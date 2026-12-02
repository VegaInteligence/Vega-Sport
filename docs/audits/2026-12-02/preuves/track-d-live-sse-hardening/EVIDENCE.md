# Track D — PitchAPI Live SSE Hardening & Speed — E2E Validation Evidence

- **Branch**: `feat/pitchapi-live-sse-hardening-and-speed` (branched from `origin/main@ff8d886c`)
- **Date**: 2026-12-02 (Round 6 Final Hardening after Round 5 Adversarial Audit `#283`)
- **Scope**:
  - Round 1 (`fcaf50fc`): All 8 P1 bugfixes (`P1-1..P1-8`), all 7 Backend P2 fixes (`P2-1..P2-7`), and all 5 Backend Latency & Resilience Upgrades (`Upgrades #1–#5`), documented as failure modes `PL-37..PL-51` in `backend/vega/live/FAILURE_MODES.md`.
  - Round 2 (`232926df`): All **7 P1 + 8 P2** findings from Round 1 audit `#265` (`R1-P1-1..R1-P1-7`, `R1-P2-1..R1-P2-8`).
  - Round 3 (`fa41ac95`): All **3 P1 + 7 P2** findings from Round 2 audit `#271` (`R2-P1-1..R2-P1-3`, `R2-P2-1..R2-P2-7`).
  - Round 4 (`fcbe8881`): All **2 P1 + 5 P2** findings from Round 3 audit `#275` (`R3-P1-1..R3-P1-2`, `R3-P2-1..R3-P2-5`).
  - Round 5 (`53052883`): All **2 P1 + 5 P2** findings from Round 4 audit `#279` (`R4-P1-1..R4-P1-2`, `R4-P2-1..R4-P2-5`).
  - Round 6 (Audit `#283` remediation): All **6 P1 + 6 P2** findings (`R5-P1-1..R5-P1-6`, `R5-P2-1..R5-P2-6`).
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
- **Round 6 (Audit `#283` Remediation)**: Updated `PL-42..PL-49` in `FAILURE_MODES.md` first, added **12 failing-first E2E tests** (`test_R6_P1_1_...` through `test_R6_P2_6_...`) covering all 12 `#283` findings, and verified **`12/12 RED`** (`FAILED (failures=11, errors=1)`) against unmodified `53052883` on disposable `vega_v2_td_r6_red` before editing production code.

---

## 3. Summary of Round 6 Audit Fixes (`R5-P1-1..R5-P1-6` & `R5-P2-1..R5-P2-6`)

### P1 Fixes (6)
- **R5-P1-1 (`store.py`)**: Changed `ROLLOVER_READY_KEY` to `f"{BACKUP_PREFIX}rollover#ready"` (`"backup#rollover#ready"`) so running `origin/main@ff8d886c` incumbents already exclude it via `_is_meta_key()` during the very first rolling upgrade (preventing `int(item["match_id"])` crashes in `list_watermarks()`).
- **R5-P1-2 (`store.py`)**: Added Attempt 3 in `DynamoStore.record_provider_quota()` (`if remaining is not None and reset_at is not None:`) setting ONLY `provider_reset_at = :rst` under `attribute_not_exists(provider_reset_at) OR (provider_reset_at >= :rst_cutoff AND provider_reset_at < :rst)` so out-of-order higher/equal remaining responses still populate/advance same-window `provider_reset_at` (matching `MemoryStore`).
- **R5-P1-3 (`stream.py`, `pitchapi_adapter.py`)**: Captured response-receipt `self.clock()` (`meta["quota_received_at"]` in `poll_batch()`, receipt `self.clock()` in `poll()`, and `received_at=_clk()` on `"opened"`/`"failed"` notices in `run_stream(..., clock=self.clock)`) and anchored `_sync_quota_headers()` & `_handle_fetch_error()` to `received_at` instead of late processing time.
- **R5-P1-4 (`pitchapi_adapter.py`)**: Added `_clamp_nonneg_seconds()` accepting `reset_seconds >= 0` so explicit `X-Quota-Reset: 0` records `reset_at = receipt.timestamp()` (explicit expired deadline) rather than falling through to UTC midnight.
- **R5-P1-5 (`pitchapi_adapter.py`)**: In `DAILY_QUOTA_EXCEEDED`, clamped integer `retry_after` before `float()` (avoiding `OverflowError`) and honored accepted `error.quota["reset_seconds"]` when `retry_after` is absent/non-positive before falling back to `_next_utc_midnight(receipt)`.
- **R5-P1-6 (`infra/aws/deploy.sh`)**: After Pass 1 `stack vega-v2-live`, when `LIVE_PROVIDER` & `prev_live_provider` are non-empty and `pass1_rollover_at` is empty, always reads `new_live_td=$(live_output IngestorTaskDefinition)` (failing closed if empty when `live_running` or `prev_live_td` is non-empty); when `new_live_td != prev_live_td` and `live_running` was empty pre-stack, re-checks `ecs list-tasks --desired-status RUNNING` (failing closed on error) and schedules Pass 2 `RolloverSchedule` if an ingestor launched mid-deploy.

### P2 Fixes (6)
- **R5-P2-1 (`ingestor.py`)**: Routed both DynamoDB (`_BOTO_ERRORS`) and PostgreSQL (`OperationalError`/`InterfaceError`) reconnect stop checks through `ingestor._should_stop()` when `ingestor is not None` so rollover-grace/rollback/exposure logic applies consistently during DB/Dynamo reconnect loops.
- **R5-P2-2 (`ingestor.py`)**: Added `ROLLOVER_READY_TTL_SECONDS = 20.0`, refreshed `signal_rollover_ready(owner, now=..., expires_at=now + 20s)` on every lease-wait tick in `main()` (with `rollover_ready_signal_error` & `rollover_wait_timeout` logs), and required both `(cur - ready_at) <= 20s` and `expires_at > cur` in `_successor_ready()` so crashed/SIGKILL'd successors cannot trigger premature incumbent teardown.
- **R5-P2-3 (`ingestor.py`)**: Tracked `_last_check_fresh` and `last_observed_td_id` on `ScheduleGuard`; cancelled `_rollover_detected_at = None` in `Ingestor._should_stop()` whenever a fresh `get_schedule()` observes CloudFormation rolled back to `_initial_td_id`.
- **R5-P2-4 (`pitchapi_adapter.py`)**: Added `_next_utc_midnight(now)` and removed `max(60.0, ...)` from `_seconds_until_utc_midnight(now)`, `_apply_quota_refusal()`, and `_sync_quota_headers()` so remaining-only quota refusals pause strictly until `00:00:00Z` without spilling up to 59 s into the new UTC day.
- **R5-P2-5 (`pitchapi_adapter.py`)**: Updated `_is_priority_state(state, key, now=None)` to return `True` for due quiet REST confirmations on open streams (passed `wave_now` in `poll_batch()`), and set `reserved_cap = 0` at `max_rpm == 1` when `has_tier2_due and eff_in_play == 0`.
- **R5-P2-6 (`infra/aws/live.yaml`, `backend/vega/live/ingestor.py`)**: Encoded `exposure=${LiveExposure}` in `IngestorSchedule.Description`, passed `exposed=exposed` into `ScheduleGuard`, and returned `"exposure_disabled"` immediately (`0 s` grace) when an exposed incumbent observes `exposure=off`.

---

## 4. Round 6 GREEN Verification Results (0 Skips Across Every Suite)

| Suite / Check | Scope | Result | Skips | Runtime |
| --- | --- | --- | --- | --- |
| `backend/tests/test_live_pitchapi_stream_e2e.py` | **93 E2E tests** (29 `#360` + 15 R1 + 13 R2 [7 P1 + 6 split P2] + 10 R3 + 7 R4 + 7 R5 + 12 R6) on PG 18.3 (`vega_v2_td_r6_stream`) | **93/93 OK** | **0** | 36.14 s |
| `backend/tests/test_live_pitchapi_e2e.py` | 23 PitchAPI live E2E & contract tests on PG 18.3 (`vega_v2_td_r6_live`) | **23/23 OK** | **0** | combined 10.21 s |
| `backend/tests/test_live.py` | 6 core live ingestor/store/AppSync tests on PG 18.3 (`vega_v2_td_r6_live`) | **6/6 OK** | **0** | combined 10.21 s |
| `backend/tests/test_alerts.py` | 30 alarm/filter/CloudFormation tests (incl. `stream_breaker_opened`) | **30/30 OK** | **0** | 0.50 s |
| `backend/tests/test_deploy_state.py` | 9 deploy state / maintenance tests | **9/9 OK** | **0** | combined 17.10 s |
| `backend/tests/test_deploy_grants.py` | 14 IAM / CloudFormationRole / DeployRole parity tests | **14/14 OK** | **0** | combined 17.10 s |
| `backend/tests/test_vague3_infra_optimisations.py` | 13 infra optimisation tests (incl. `VAGUE3_9` live stack) | **13/13 OK** | **0** | combined 17.10 s |
| `backend/tests/test_ci_zones.py` | 31 CI zone routing tests | **31/31 OK** | **0** | combined 17.10 s |
| `backend/tests/test_worker.py` | 61 worker tests on PG 18.3 (`vega_v2_ta_td_r6_worker`) | **61/61 OK** | **0** | 64.57 s |
| `backend/tests/test_deploy_flow.py` (Round 1 full + Round 6 live/daemon/Wave2 re-run) | Full **58/58 OK** (Round 1, 1372.63 s) + Round 6 targeted **7/7 OK** (`DeployFakesDaemonTest`, `test_GH348_live_blocking_migration_*`, `Wave2DeployPackageAndSsmTest`) on Colima 29.2.1 + PG 18.3 (`vega_v2_td_r6_deploy_flow`) | **58/58 + 7/7 OK** | **0** | 81.83 s (R6) |
| `node --test backend/api/test/live.test.mjs` | 6 Node Live Read API tests | **6/6 pass** | **0** | 0.12 s |
| `uvx cfn-lint` (`us-east-2` 8 templates + `us-east-1` 3 templates) | All 11 CloudFormation templates | **PASS (0 errors, 0 warnings)** | — | ~4 s |
| `bash -n infra/aws/deploy.sh` | Shell syntax validation | **PASS** | — | <0.1 s |
| `python3 -m py_compile` (all modified `.py` files) | Bytecode syntax verification | **PASS** | — | <0.5 s |

**Total distinct automated checks**: **344/344 tests PASS (`0` failed, `0` skipped)** (`293` executed fresh in Round 6 + full `58/58` deploy_flow in Round 1 with `7/7` live/daemon/Wave2 re-run in Round 6) + `cfn-lint` (11/11 templates) + `bash -n` + `py_compile`.

---

## 5. Measured Local SSE & REST Latency Snapshot (Round 6 Run)

Captured by setting `VEGA_LIVE_LATENCY_EVIDENCE=<output-path.json>` during `test_live_pitchapi_stream_e2e.py` (synthetic local HTTP/1.1 wire + PG 18.3; the optional temporary output file is deleted after embedding its values below so the git working tree remains clean):

```json
{
  "rest_fast_goal_with_slow_sibling": {
    "description": "local synthetic REST round: fast match answers at once with a goal, sibling answers after 3.0 s",
    "fast_goal_committed_after_round_start_ms": 17.2,
    "slow_sibling_committed_after_round_start_ms": 3018.7,
    "slow_sibling_returned_after_round_start_ms": 3017.6
  },
  "stream_change_to_commit": {
    "description": "local SSE server write -> DynamoDB-compatible commit + broadcast, via main()",
    "max_ms": 27.67,
    "median_ms": 0.72,
    "min_ms": 0.41,
    "n": 21,
    "p95_ms": 3.72
  }
}
```

---

## 6. Exact Rerun Commands

```bash
# 1. PitchAPI Live SSE E2E (93 tests, disposable PG 18.3 DB; set VEGA_LIVE_LATENCY_EVIDENCE=/tmp/live-latency.json to capture latency JSON)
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
