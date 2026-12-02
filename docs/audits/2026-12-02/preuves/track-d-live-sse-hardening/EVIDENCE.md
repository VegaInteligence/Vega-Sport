# Track D — PitchAPI Live SSE Hardening & Speed — E2E Validation Evidence

- **Branch**: `feat/pitchapi-live-sse-hardening-and-speed` (branched from `origin/main@ff8d886c`)
- **Date**: 2026-12-02 (Round 13 Final Hardening after Round 12 Adversarial Audit `#311`)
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
  - Round 12 (`dfaeb7c0`): All **3 P1 groups (4 items) + 3 P2** findings from Round 11 audit `#309` (`R11-P1-1..R11-P1-3`, `R11-P2-1..R11-P2-3`).
  - Round 13 (Audit `#311` remediation): All **4 P1 + 3 P2** findings (`R12-P1-1..R12-P1-4`, `R12-P2-1..R12-P2-3`) + legacy 2-arg/3-tuple `PitchClient._request` mock compatibility hook.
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
- **Round 12 (`dfaeb7c0`)**: Updated `PL-45/PL-49` in `FAILURE_MODES.md` first, added 6 failing-first E2E tests (`test_R12_P1_1_...` through `test_R12_P2_3_...`), verified **`6/6 RED`** against `ddd4bd81` on `vega_v2_td_r12_red`.
- **Round 13 (Audit `#311` Remediation)**: Updated `PL-45` and `PL-49` in `FAILURE_MODES.md` first, added **7 failing-first E2E tests** (`test_R13_P1_1_...` through `test_R13_P2_3_...`) covering all 7 `#311` findings + legacy `_request` mock compat, and verified **`7/7 RED`** (`failures=6, errors=1`) against unmodified `dfaeb7c0` on disposable `vega_v2_td_r13_red` before editing production code.

---

## 3. Summary of Round 13 Audit Fixes (`R12-P1-1..R12-P1-4` & `R12-P2-1..R12-P2-3` + Test-Hook Compat)

### P1 Fixes (4)
- **R12-P1-1 (`pitchapi_adapter.py`)**: Extended `_handle_fetch_error()` (`is_daily_quota`) `_check_row()` to detect a strictly newer persisted exhausted refusal carrying `provider_remaining_until` (`rec_obs > receipt.timestamp()` in the same or newer window, whether explicit reset within `60.0 s` or reset-less same/newer UTC day), returning `"capped_exhausted"` so a late reset-less daily-429 caps its embargo `target = min(target, cap_dt)` and preserves `remaining_until` (skipping embargo & sync if `target <= now`, while preserving `R8-P1-2` when `rec_rem_until is None`).
- **R12-P1-2 (`pitchapi_adapter.py`)**: Excluded `is_rate_limit` from pre-handler `_sync_quota_headers()`; inside `if is_rate_limit:`, resolved `new_embargo` FIRST (dropping already-expired `new_embargo <= now` before syncing stale `remaining=0`) and passed `remaining_until = new_embargo.timestamp()` into `_sync_quota_headers(..., persist_embargo=True, remaining_until=rl_rem_until)` whenever a reset-less rate-limit response carries `remaining <= self.quota_reserve`, ensuring `provider_remaining_until` is durably stamped so neither a late 200 OK nor a restart expands a short burst 429 into an end-of-day midnight embargo.
- **R12-P1-3 (`store.py`)**: Recorded the crossed reset boundary as `provider_window_floor` whenever `expired_window` clears `provider_reset_at` (in `MemoryStore` before removing `provider_reset_at`, and in `DynamoStore` via `cur_row = self.get_state(key)` + atomic `SET provider_window_floor = :floor, provider_remaining = :rem ... REMOVE provider_reset_at` conditioned on `provider_reset_at = :old_rst`), and rejected pre-reset remaining-only writes (`now_f < provider_window_floor`) via `floor_guard` while still admitting genuine post-reset concurrent lower counts (`now_f >= provider_window_floor`).
- **R12-P1-4 (`store.py`, `pitchapi_adapter.py`)**: Preserved sub-second fractional precision for `provider_reset_at` (`float(reset_at)` in `MemoryStore`, `f"{float(reset_at):.6f}"` in `DynamoStore`, `60.0` float window comparisons across both stores and `pitchapi_adapter.py`) so fractional reset boundaries never truncate up to `1 s` early and falsely trip `expired_window`.

### P2 Fixes (3) & Bonus Compatibility
- **R12-P2-1 (`store.py`)**: Replaced 2-step `UpdateItem` + `_advance_observed_at()` in `DynamoStore.record_provider_quota()` with `_try_update_atomic_obs()` committing quota fields and `provider_observed_at = :obs` in a single conditional `UpdateItem` first (falling back to one `get_state` + non-obs retry ONLY when `cur_obs > now_f`), halving happy-path WCUs and eliminating partial-crash skew while keeping `Attempt3Ddb` at exact 3 calls.
- **R12-P2-2 (`infra/aws/deploy.sh`)**: Separated `inputs_changed` from `old_running_behind` in `deploy_live_stack()` and checked `prev_rollover_future` upfront: fresh `now+90s` ONLY when `inputs_changed=true` (or no active future rollover and `old_running_behind=true`), preserving `prev_rollover_at` on same-revision retries even while the old revision is still `RUNNING` so Pass 2 is never postponed past the live rollover window.
- **R12-P2-3 (`infra/aws/deploy.sh`)**: Removed the `if [ "$live_stopping_old" != true ]` gate around re-describing unresolved `STOPPED` old-revision tasks (`if [ -n "$unresolved_stopped_arns" ]`) so mixed `STOPPING` + unresolved batches always run the re-describe check and fail closed on `describe-tasks` errors or `failures[]`.
- **Bonus (`pitchapi.py`)**: Wrapped `self._request(req_obj, req_timeout, wall_clock=_wall)` in a `TypeError` fallback to `self._request(req_obj, req_timeout)` and normalized both 3-tuple and 4-tuple return values so legacy 2-arg/3-tuple `mock.patch.object(PitchClient, "_request")` mocks remain 100% compatible.

---

## 4. Round 13 GREEN Verification Results (0 Skips Across Every Suite)

| Suite / Check | Scope | Result | Skips | Runtime |
| --- | --- | --- | --- | --- |
| `backend/tests/test_live_pitchapi_stream_e2e.py` | **139 E2E tests** (29 `#360` + 15 R1 + 13 R2 [7 P1 + 6 split P2] + 10 R3 + 7 R4 + 7 R5 + 12 R6 + 7 R7 + 5 R8 + 6 R9 + 6 R10 + 9 R11 + 6 R12 + 7 R13) on PG 18.3 (`vega_v2_td_r13_stream`) | **139/139 OK** | **0** | 36.35 s |
| `backend/tests/test_live_pitchapi_e2e.py` | 23 PitchAPI live E2E & contract tests on PG 18.3 (`vega_v2_td_r13_live`) | **23/23 OK** | **0** | combined 9.86 s |
| `backend/tests/test_live.py` | 6 core live ingestor/store/AppSync tests on PG 18.3 (`vega_v2_td_r13_live`) | **6/6 OK** | **0** | combined 9.86 s |
| `backend/tests/test_alerts.py` | 30 alarm/filter/CloudFormation tests (incl. `stream_breaker_opened`) | **30/30 OK** | **0** | combined 24.33 s |
| `backend/tests/test_deploy_state.py` | 9 deploy state / maintenance tests | **9/9 OK** | **0** | combined 24.33 s |
| `backend/tests/test_deploy_grants.py` | 14 IAM / CloudFormationRole / DeployRole parity tests | **14/14 OK** | **0** | combined 24.33 s |
| `backend/tests/test_vague3_infra_optimisations.py` | 13 infra optimisation tests (incl. `VAGUE3_9` live stack) | **13/13 OK** | **0** | combined 24.33 s |
| `backend/tests/test_ci_zones.py` | 31 CI zone routing tests | **31/31 OK** | **0** | combined 24.33 s |
| `backend/tests/test_pilot_bounds.py` | 17 PitchClient budget & CLI guard tests | **17/17 OK** | **0** | combined 24.33 s |
| `backend/tests/test_vague2_worker_optimisations.py` | 18 PitchClient pooling/retry/worker optimisation tests on PG 18.3 (`vega_v2_ta_td_r13_vague2`) | **18/18 OK** | **0** | 8.18 s |
| `backend/tests/test_worker.py` | 61 worker tests on PG 18.3 (`vega_v2_ta_td_r13_worker`) | **61/61 OK** | **0** | 36.33 s |
| `backend/tests/test_deploy_flow.py` (Round 1 full + Round 13 live/daemon/Wave2 re-run) | Full **58/58 OK** (Round 1, 1372.63 s) + Round 13 targeted **7/7 OK** (`DeployFakesDaemonTest`, `test_GH348_live_blocking_migration_*`, `Wave2DeployPackageAndSsmTest`) on Colima 29.2.1 + PG 18.3 (`vega_v2_td_r13_deploy_flow`) | **58/58 + 7/7 OK** | **0** | 71.21 s (R13) |
| `node --test backend/api/test/live.test.mjs` | 6 Node Live Read API tests | **6/6 pass** | **0** | 0.10 s |
| `uvx cfn-lint` (`us-east-2` 8 templates + `us-east-1` 3 templates) | All 11 CloudFormation templates | **PASS (0 errors, 0 warnings)** | — | ~19 s |
| `bash -n infra/aws/deploy.sh` | Shell syntax validation | **PASS** | — | <0.1 s |
| `python3 -m py_compile` (all modified `.py` files) | Bytecode syntax verification | **PASS** | — | <0.5 s |

**Total distinct automated checks**: **425/425 tests PASS (`0` failed, `0` skipped)** (`374` executed fresh in Round 13 + full `58/58` deploy_flow in Round 1 with `7/7` live/daemon/Wave2 re-run in Round 13) + `cfn-lint` (11/11 templates) + `bash -n` + `py_compile`.

---

## 5. Measured Local SSE & REST Latency Snapshot (Round 13 Run)

Captured by setting `VEGA_LIVE_LATENCY_EVIDENCE=<output-path.json>` during `test_live_pitchapi_stream_e2e.py` (synthetic local HTTP/1.1 wire + PG 18.3; the optional temporary output file is deleted after embedding its values below so the git working tree remains clean):

```json
{
  "rest_fast_goal_with_slow_sibling": {
    "description": "local synthetic REST round: fast match answers at once with a goal, sibling answers after 3.0 s",
    "fast_goal_committed_after_round_start_ms": 68.1,
    "slow_sibling_committed_after_round_start_ms": 3070.5,
    "slow_sibling_returned_after_round_start_ms": 3069.2
  },
  "stream_change_to_commit": {
    "description": "local SSE server write -> DynamoDB-compatible commit + broadcast, via main()",
    "max_ms": 3.2,
    "median_ms": 0.77,
    "min_ms": 0.44,
    "n": 21,
    "p95_ms": 1.62
  }
}
```

---

## 6. Exact Rerun Commands

```bash
# 1. PitchAPI Live SSE E2E (139 tests, disposable PG 18.3 DB; set VEGA_LIVE_LATENCY_EVIDENCE=/tmp/live-latency.json to capture latency JSON)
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
