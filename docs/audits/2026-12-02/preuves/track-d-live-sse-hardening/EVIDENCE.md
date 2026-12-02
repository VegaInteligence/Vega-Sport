# Track D — PitchAPI Live SSE Hardening & Speed — E2E Validation Evidence

- **Branch**: `feat/pitchapi-live-sse-hardening-and-speed` (branched from `origin/main@ff8d886c`)
- **Date**: 2026-12-02 (Round 12 Final Hardening after Round 11 Adversarial Audit `#309`)
- **Scope**:
  - Round 1 (`fcaf50fc`): All 8 P1 bugfixes (`P1-1..P1-8`), all 7 Backend P2 fixes (`P2-1..P2-7`), and all 5 Backend Latency & Resilience Upgrades (`Upgrades #1–#5`), documented as failure modes `PL-37..PL-51` in `backend/vega/live/FAILURE_MODES.md`.
  - Round 2 (`232926df`): All **7 P1 + 8 P2** findings from Round 1 audit `#265` (`R1-P1-1..R1-P1-7`, `R1-P2-1..R1-P2-8`).
  - Round 3 (`fa41ac95`): All **3 P1 + 7 P2** findings from Round 2 audit `#271` (`R2-P1-1..R2-P1-3`, `R2-P2-1..R2-P2-7`).
  - Round 4 (`fcbe8881`): All **2 P1 + 5 P2** findings from Round 3 audit `#275` (`R3-P1-1..R3-P1-2`, `R3-P2-1..R3-P2-5`).
  - Round 5 (`53052883`): All **2 P1 + 5 P2** findings from Round 4 audit `#279` (`R4-P1-1..R4-P1-2`, `R4-P2-1..R4-P2-5`).
  - Round 6 (`a5d8dc9d`): All **6 P1 + 6 P2** findings from Round 5 audit `#283` (`R5-P1-1..R5-P1-6`, `R5-P2-1..R5-P2-6`).
  - Round 7 (`8b654d50`): All **4 P1 + 3 P2** findings from Round 6 audit `#287` (`R6-P1-1..R6-P1-4`, `R6-P2-1..R6-P2-3`) + legacy `"rollover#ready"` `_is_meta_key()` hygiene.
  - Round 8 (`f21fe943`): All **4 P1 + 1 P2** findings from Round 7 audit `#291` (`R7-P1-1..R7-P1-4`, `R7-P2-1`).
  - Round 9 (`a4c3adfe`): All **6 P1 + 1 P2** findings from Round 8 audit `#295` (`R8-P1-1..R8-P1-6`, `R8-P2-1`).
  - Round 10 (`acad2c6a`): All **5 P1 + 1 P2** findings from Round 9 audit `#300` (`R9-P1-1..R9-P1-5`, `R9-P2-1`).
  - Round 11 (`ddd4bd81`): All **6 P1 + 3 P2** findings from Round 10 audit `#306` (`R10-P1-1..R10-P1-6`, `R10-P2-1..R10-P2-3`).
  - Round 12 (Audit `#309` remediation): All **3 P1 groups (4 items) + 3 P2** findings (`R11-P1-1..R11-P1-3`, `R11-P2-1..R11-P2-3`).
- **Operational bootstrap note**: Because the pre-Track-D incumbent (`origin/main@ff8d886c`) does not yet carry Track D's `rollover_grace_seconds=120s`, run the one-time initial `ff8d886c -> Track D` deployment outside an active match window; all subsequent `Track D -> Track D+1` deploys execute zero-blackout handoff (`deploy-roles.yaml` stays untouched).
- **Exclusions**: Stage 1C frontend (`dashboard/frontend/*` / `P2-8`, requires separate design mockup approval per `AGENTS.md`), Track B files, `.github/workflows/ci.yml`, `infra/aws/deploy-roles.yaml`, `backend/tests/deploy_fakes.py`, `backend/tests/test_worker.py`, and `backend/sql/*` (0 SQL migrations).

---

## 1. Environment & Disposable Setup

- **PostgreSQL**: Local PostgreSQL 18.3 at `postgresql://postgres@127.0.0.1:55483/postgres`.
- **Disposable DB isolation**: Every database-backed suite ran against a freshly created disposable DB (`vega_v2_td_*`, and `vega_v2_ta_td_*` for unedited `test_worker.py` / `test_vague2_worker_optimisations.py`), dropped cleanly in `finally:`. Zero prod AWS/RDS access.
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
- **Round 7 (`8b654d50`)**: Added 7 failing-first E2E tests covering all 7 `#287` findings, verified **`7/7 RED`** against `a5d8dc9d` on `vega_v2_td_r7_red`.
- **Round 8 (`f21fe943`)**: Added 5 failing-first E2E tests covering all 5 `#291` findings, verified **`5/5 RED`** against `8b654d50` on `vega_v2_td_r8_red`.
- **Round 9 (`a4c3adfe`)**: Added 6 failing-first E2E tests covering all 7 `#295` findings, verified **`6/6 RED`** against `f21fe943` on `vega_v2_td_r9_red`.
- **Round 10 (`acad2c6a`)**: Added 6 failing-first E2E tests covering all 6 `#300` findings, verified **`6/6 RED`** against `a4c3adfe` on `vega_v2_td_r10_red`.
- **Round 11 (`ddd4bd81`)**: Added 9 failing-first E2E tests covering all 9 `#306` findings, verified **`9/9 RED`** against `acad2c6a` on `vega_v2_td_r11_red`.
- **Round 12 (Audit `#309` Remediation)**: Updated `PL-45/PL-49` in `FAILURE_MODES.md` first, added **6 failing-first E2E tests** (`test_R12_P1_1_...` through `test_R12_P2_3_...`) covering all 6 `#309` groups, and verified **`6/6 RED`** against unmodified `ddd4bd81` on disposable `vega_v2_td_r12_red` / `vega_v2_td_r12_red3` before editing production code.

---

## 3. Summary of Round 12 Audit Fixes (`R11-P1-1..R11-P1-3` & `R11-P2-1..R11-P2-3`)

### P1 Fixes (3 groups / 4 items)
- **R11-P1-1 (`pitchapi_adapter.py`)**: In BOTH `_sync_quota_headers()` and `_check_row()` `"exhausted"`, derived the stored row's effective deadline as `min(provider_reset_at, provider_remaining_until)` when `provider_remaining_until` is present (skipping embargo if `<= now.timestamp()`), so a late 200 OK or delayed explicit-reset 429 never widens a 1-hour noon pause into a midnight embargo.
- **R11-P1-2 (`store.py`)**: Separated monotonic `provider_observed_at` from `provider_remaining` / `provider_reset_at` precedence in `DynamoStore.record_provider_quota()` — removed `obs_guard` from Attempts 1 & 2 (both branches) so strictly newer explicit reset windows and out-of-order concurrent lower `remaining` ALWAYS apply, added conditional `_advance_observed_at()` after Attempt 1/2 (and equal-remaining Attempt 3, preserving the 3-call `Attempt3Ddb` test when `cur_rem != rem_i`), and added conditional equal-remaining `provider_observed_at` advance when Attempt 3 fails (strictly rejecting older windows `> 60 s` behind).
- **R11-P1-3 (`pitchapi.py`)**: Merged header receipt stamping directly into `_request(request, timeout, *, wall_clock=None)` (preserving `mock.patch.object(PitchClient, "_request")`); caught `(HTTPError, OSError, TimeoutError)` around `resp.read()` so `status >= 400` preserves `(status, headers, b"", headers_received_at)` while closing the unread socket (`fully_read = False`); classified HTTP `401` (`UNAUTHORIZED`/`SUBSCRIPTION_SUSPENDED`) and HTTP `429` (`RATE_LIMIT_EXCEEDED`, after retries, non-daily) BEFORE `if value is None:` (`INVALID_JSON`), carrying `status`, `retry_after`, `retry_after_at`, `quota`, and `received_at`.

### P2 Fixes (3)
- **R11-P2-1 (`store.py`)**: Preserved fractional `float(paused_until)` in `MemoryStore.record_provider_embargo()` and `f"{float(paused_until):.6f}"` in `DynamoStore.record_provider_embargo()` (keeping DynamoDB TTL `expires_at` integer) so cold restarts never admit early before fractional numeric embargoes expire.
- **R11-P2-2 (`infra/aws/deploy.sh`)**: Refreshed `ecs list-tasks --desired-status RUNNING` + `ecs describe-tasks` AFTER Pass 1 (failing closed on AWS errors or `failures[]`) before suppressing Pass 2 on same-revision retries, requiring zero old tasks `STOPPING` AND a post-Pass-1 current-revision `RUNNING` task with `startedAt > latest_old_stopped_at + 65.0` (safely past old 60 s lease TTL) OR uptime `>= 120.0`.
- **R11-P2-3 (`infra/aws/deploy.sh`)**: Collected old-revision `STOPPED` task ARNs with missing/empty/unparseable `stoppedAt`, re-described them once (failing closed on AWS errors or `failures[]`), and treated still-unresolved tasks as `live_stopping_old=true` so Pass 2 recovery triggers.

---

## 4. Round 12 GREEN Verification Results (0 Skips Across Every Suite)

| Suite / Check | Scope | Result | Skips | Runtime |
| --- | --- | --- | --- | --- |
| `backend/tests/test_live_pitchapi_stream_e2e.py` | **132 E2E tests** (29 `#360` + 15 R1 + 13 R2 [7 P1 + 6 split P2] + 10 R3 + 7 R4 + 7 R5 + 12 R6 + 7 R7 + 5 R8 + 6 R9 + 6 R10 + 9 R11 + 6 R12) on PG 18.3 (`vega_v2_td_r12_stream`) | **132/132 OK** | **0** | 31.92 s |
| `backend/tests/test_live_pitchapi_e2e.py` | 23 PitchAPI live E2E & contract tests on PG 18.3 (`vega_v2_td_r12_live`) | **23/23 OK** | **0** | combined 8.09 s |
| `backend/tests/test_live.py` | 6 core live ingestor/store/AppSync tests on PG 18.3 (`vega_v2_td_r12_live`) | **6/6 OK** | **0** | combined 8.09 s |
| `backend/tests/test_alerts.py` | 30 alarm/filter/CloudFormation tests (incl. `stream_breaker_opened`) | **30/30 OK** | **0** | combined 20.57 s |
| `backend/tests/test_deploy_state.py` | 9 deploy state / maintenance tests | **9/9 OK** | **0** | combined 20.57 s |
| `backend/tests/test_deploy_grants.py` | 14 IAM / CloudFormationRole / DeployRole parity tests | **14/14 OK** | **0** | combined 20.57 s |
| `backend/tests/test_vague3_infra_optimisations.py` | 13 infra optimisation tests (incl. `VAGUE3_9` live stack) | **13/13 OK** | **0** | combined 20.57 s |
| `backend/tests/test_ci_zones.py` | 31 CI zone routing tests | **31/31 OK** | **0** | combined 20.57 s |
| `backend/tests/test_pilot_bounds.py` | 17 PitchClient budget & CLI guard tests | **17/17 OK** | **0** | combined 20.57 s |
| `backend/tests/test_vague2_worker_optimisations.py` | 18 PitchClient pooling/retry/worker optimisation tests on PG 18.3 (`vega_v2_ta_td_r12_vague2`) | **18/18 OK** | **0** | 5.35 s |
| `backend/tests/test_worker.py` | 61 worker tests on PG 18.3 (`vega_v2_ta_td_r12_worker`) | **61/61 OK** | **0** | 22.59 s |
| `backend/tests/test_deploy_flow.py` (Round 1 full + Round 12 live/daemon/Wave2 re-run) | Full **58/58 OK** (Round 1, 1372.63 s) + Round 12 targeted **7/7 OK** (`DeployFakesDaemonTest`, `test_GH348_live_blocking_migration_*`, `Wave2DeployPackageAndSsmTest`) on Colima 29.2.1 + PG 18.3 (`vega_v2_td_r12_deploy_flow`) | **58/58 + 7/7 OK** | **0** | 61.97 s (R12) |
| `node --test backend/api/test/live.test.mjs` | 6 Node Live Read API tests | **6/6 pass** | **0** | 0.08 s |
| `uvx cfn-lint` (`us-east-2` 8 templates + `us-east-1` 3 templates) | All 11 CloudFormation templates | **PASS (0 errors, 0 warnings)** | — | ~4 s |
| `bash -n infra/aws/deploy.sh` | Shell syntax validation | **PASS** | — | <0.1 s |
| `python3 -m py_compile` (all modified `.py` files) | Bytecode syntax verification | **PASS** | — | <0.5 s |

**Total distinct automated checks**: **418/418 tests PASS (`0` failed, `0` skipped)** (`367` executed fresh in Round 12 + full `58/58` deploy_flow in Round 1 with `7/7` live/daemon/Wave2 re-run in Round 12) + `cfn-lint` (11/11 templates) + `bash -n` + `py_compile`.

---

## 5. Measured Local SSE & REST Latency Snapshot (Round 12 Run)

Captured by setting `VEGA_LIVE_LATENCY_EVIDENCE=<output-path.json>` during `test_live_pitchapi_stream_e2e.py` (synthetic local HTTP/1.1 wire + PG 18.3; the optional temporary output file is deleted after embedding its values below so the git working tree remains clean):

```json
{
  "rest_fast_goal_with_slow_sibling": {
    "description": "local synthetic REST round: fast match answers at once with a goal, sibling answers after 3.0 s",
    "fast_goal_committed_after_round_start_ms": 13.7,
    "slow_sibling_committed_after_round_start_ms": 3023.2,
    "slow_sibling_returned_after_round_start_ms": 3022.2
  },
  "stream_change_to_commit": {
    "description": "local SSE server write -> DynamoDB-compatible commit + broadcast, via main()",
    "max_ms": 11.99,
    "median_ms": 0.44,
    "min_ms": 0.39,
    "n": 21,
    "p95_ms": 1.02
  }
}
```

---

## 6. Exact Rerun Commands

```bash
# 1. PitchAPI Live SSE E2E (132 tests, disposable PG 18.3 DB; set VEGA_LIVE_LATENCY_EVIDENCE=/tmp/live-latency.json to capture latency JSON)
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

# 3. Alerts, Deploy State/Grants, Vague3 Infra, CI Zones, Pilot Bounds (114 tests)
PYTHONPATH=backend:backend/tests python3 -m unittest -v \
  backend/tests/test_alerts.py \
  backend/tests/test_deploy_state.py \
  backend/tests/test_deploy_grants.py \
  backend/tests/test_vague3_infra_optimisations.py \
  backend/tests/test_ci_zones.py \
  backend/tests/test_pilot_bounds.py

# 4. Worker + Vague2 Worker/PitchClient Optimisations (61 + 18 tests, disposable PG 18.3 DBs)
python3 - <<'PY'
import os, subprocess, sys, psycopg
admin = "postgresql://postgres@127.0.0.1:55483/postgres"
db = "vega_v2_ta_td_worker_repro"
with psycopg.connect(admin, autocommit=True) as c:
    c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
    c.execute(f"CREATE DATABASE {db}")
try:
    dsn = f"postgresql://postgres@127.0.0.1:55483/{db}"
    env = dict(os.environ, PYTHONPATH="backend:backend/tests", VEGA_V2_WORKER_TEST_DSN=dsn, VEGA_V2_TEST_DSN=dsn, VEGA_V2_AGG_TEST_DSN=dsn)
    sys.exit(subprocess.run([sys.executable, "-m", "unittest", "-v", "backend/tests/test_worker.py", "backend/tests/test_vague2_worker_optimisations.py"], env=env).returncode)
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
- **Strict Track D file ownership boundary**: Verified exact 20-file Track D diff vs `ff8d886c` (`origin/main...HEAD` == 20 files, 0 overlap with Track B `#366`); 0 edits outside owned paths.
- **SQL migrations**: 0 (`backend/sql/*` untouched).
- **Frontend**: 0 (`dashboard/frontend/*` untouched; Stage 1C `P2-8` deferred pending mockup approval).
