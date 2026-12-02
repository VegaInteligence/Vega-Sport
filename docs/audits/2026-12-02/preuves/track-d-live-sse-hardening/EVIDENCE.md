# Track D — PitchAPI Live SSE Hardening & Speed — E2E Validation Evidence

- **Branch**: `feat/pitchapi-live-sse-hardening-and-speed` (branched from `origin/main@ff8d886c`)
- **Date**: 2026-12-02 (Round 3 Final Hardening after Round 2 Adversarial Audit `#271`)
- **Scope**:
  - Round 1 (`fcaf50fc`): All 8 P1 bugfixes (`P1-1..P1-8`), all 7 Backend P2 fixes (`P2-1..P2-7`), and all 5 Backend Latency & Resilience Upgrades (`Upgrades #1–#5`), documented as failure modes `PL-37..PL-51` in `backend/vega/live/FAILURE_MODES.md`.
  - Round 2 (`232926df`): All **7 P1 + 8 P2** findings from Round 1 audit `#265` (`R1-P1-1..R1-P1-7`, `R1-P2-1..R1-P2-8`).
  - Round 3 (Audit `#271` remediation): All **3 P1 + 7 P2** findings (`R2-P1-1..R2-P1-3`, `R2-P2-1..R2-P2-7`).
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

### Round 1 (`fcaf50fc`)
1. Documented `PL-37..PL-51` FIRST in `backend/vega/live/FAILURE_MODES.md`.
2. Wrote 15 PG 18.3 / HTTP / raw TCP E2E tests (`test_PL37..test_PL51`) and verified **`15/15 RED`** (`FAILED (failures=12, errors=3)`) against unmodified `origin/main@ff8d886c` on disposable `vega_v2_td_red` before editing production code.

### Round 2 (`232926df` — Audit `#265` Remediation)
1. Updated `PL-37..PL-51` in `backend/vega/live/FAILURE_MODES.md` FIRST with Round 2 edge cases (`R1-P1-1..R1-P1-7`, `R1-P2-1..R1-P2-8`).
2. Added 8 failing-first PG 18.3 / HTTP / shell E2E tests (`test_R2_P1_1_...` through `test_R2_P2_1_to_P2_8_...`) and verified **`8/8 RED`** (`FAILED (failures=6, errors=2)`) against unmodified `fcaf50fc` on disposable `vega_v2_td_r2_red`.

### Round 3 (Audit `#271` Remediation)
1. Split bundled `test_R2_P2_1_to_P2_8_...` into 6 independent test methods (`R2-P2-7c`) and added **10 new failing-first PG 18.3 / HTTP / shell E2E tests** (`test_R3_P1_1_...` through `test_R3_P2_7_...`) covering all 10 findings (`R2-P1-1..R2-P1-3`, `R2-P2-1..R2-P2-7`).
2. Executed all 10 against unmodified `232926df` on disposable `vega_v2_td_r3_red` (dropped cleanly in `finally:`):
   - **Result**: **`10/10 RED`** (`Ran 10 tests ... FAILED (failures=10)`), confirming every audit finding reproduced before editing production code.
3. Updated `PL-37..PL-51` in `backend/vega/live/FAILURE_MODES.md` with Round 3 invariants.

---

## 3. Summary of Round 3 Audit Fixes (`R2-P1-1..R2-P1-3` & `R2-P2-1..R2-P2-7`)

### P1 Fixes (3)
- **R2-P1-1 (`pitchapi_adapter.py`)**: Arbitrated tier preemption inside `sync_streams()` under `StreamMailbox._space` via `self._mailbox.stop_if_no_frame_since(victim, victim.frames)` before retiring/joining the victim — waking the main loop and deferring eviction whenever unread frames remain so queued victim goals are never discarded.
- **R2-P1-2 (`broadcast.py`, `ingestor.py`)**: Enforced the `should_stop`/`_pool_closed` fence in BOTH sync and async modes of `_publish_sync()`, skipped `flush()` and aborted immediately in `AppSyncPublisher.close()` whenever `self._stopped()` is `True`, latched `self.stop_reason = "lease_lost"` inside `_renew_ingestor_lease()`, and set `stop_requested[0] = True` + `stop_reason` on every lease-loss/schedule-guard exit path in `main()` before `publisher.close()`.
- **R2-P1-3 (`deploy.sh`)**: Added `live_output()` alongside `live_param()` (using `call cloudformation describe-stacks` with explicit `ValidationError: does not exist` handling, preserving exact `ApiKeyExpires`/`ImageTag` JMESPath strings for `test_VAGUE3_9` & `deploy_fakes.py`) and replaced all swallowed `2>/dev/null || true` `describe-stacks` reads inside `deploy_live_stack()` so real AWS errors fail loudly before changing anything.

### P2 Fixes (7)
- **R2-P2-1 (`pitchapi_adapter.py`)**: Enforced total `len(self._dispatch_times) >= non_priority_cap` for pre-warm admission; required `kickoff is None or now >= kickoff` for bucket `1` so pre-kickoff `core_status == "in_play"` stays bucket `2`; preserved `_prewarm_kickoff_retry` when `slot.dispatched_at < kickoff` on late-arriving `503`; tightened `_after_stream()` to require `slot.last_document is not None and slot.last_document.status != "scheduled"`.
- **R2-P2-2 (`ingestor.py`)**: Removed the in-memory `or _when(state.get("last_contact_at"))` fallback in `_persist_watermarks()` so cold-start / post-restart contact throttling requires an actual durable `_last_contact_persisted_at` write.
- **R2-P2-3 (`broadcast.py`)**: Appended the incoming broadcast item BEFORE queue-full victim selection in `AppSyncPublisher.publish()` so `[A9, B1] + B2` sees `len(B) == 2` and evicts `B1` rather than dropping `A9`.
- **R2-P2-4 (`pitchapi_adapter.py`, `store.py`)**: Kept dead-thread `_unacked_stream_opens` entries while `self._mailbox.has_input()` is `True`; re-checked `_can_admit_call(admit_now, check_durable=True)` if UTC day crosses midnight inside `on_dispatch()`; ignored older reset windows (`reset_at < cur_rst - 60`) in `MemoryStore.record_provider_quota()` and tightened `DynamoStore.record_provider_quota()` conditional update (`provider_reset_at <= :rst_plus_60` + `attribute_not_exists(provider_reset_at) AND provider_remaining >= :rem`); checked `_select_preemption_victim()` BEFORE `_can_admit_call(check_durable=True)` when already at stream cap.
- **R2-P2-5 (`pitchapi.py`, `stream.py`, `pitchapi_adapter.py`)**: Checked request-rate wording precedence (`requests?`, `per (minute|second|hour|day)`, `rpm`, `qps`, `rate limit`, `endpoint`) before capacity 429 regex in `_stream_refusal()`; raised `MAX_RETRY_AFTER = 86400.0` and clamped huge integer `retry_after` and `retry_ms` BEFORE `float()` / `/ 1000.0` conversion (eliminating `OverflowError`).
- **R2-P2-6 (`store.py`)**: Added parsed `_parse_iso_ts` non-regression AND read-via-`get_state` CAS fallback when a direct caller invokes `DynamoStore.touch_watermarks()` without `prev_last_fetched_at`.
- **R2-P2-7 (`store.py`, `ingestor.py`, `pitchapi_adapter.py`, `test_live_pitchapi_stream_e2e.py`, `EVIDENCE.md`)**: Cleared/`REMOVE released_at` inside `lease()` (`MemoryStore` & `DynamoStore`) and trusted `released_at` for `RolloverGapSeconds` ONLY when `lease_until == 0`; reported `ActiveSseStreams = len(open_stream_keys())` and `OverflowRestMatches = sum(1 for k in in_play_keys if k not in adapter._streams)` so connecting sockets are never double-counted; split bundled `test_R2_P2_1_to_P2_8` into 6 focused test methods and documented `VEGA_LIVE_LATENCY_EVIDENCE` below.

---

## 4. Round 3 GREEN Verification Results (0 Skips Across Every Suite)

| Suite / Check | Scope | Result | Skips | Runtime |
| --- | --- | --- | --- | --- |
| `backend/tests/test_live_pitchapi_stream_e2e.py` | **67 E2E tests** (29 existing `#360` + 15 Round 1 `PL-37..PL-51` + 13 Round 2 [7 P1 + 6 split P2] + 10 Round 3 `R3_P1_1..R3_P2_7`) on PG 18.3 (`vega_v2_td_r3_stream2`) | **67/67 OK** | **0** | 29.48 s |
| `backend/tests/test_live_pitchapi_e2e.py` | 23 PitchAPI live E2E & contract tests on PG 18.3 (`vega_v2_td_r3_live`) | **23/23 OK** | **0** | combined 10.32 s |
| `backend/tests/test_live.py` | 6 core live ingestor/store/AppSync tests on PG 18.3 (`vega_v2_td_r3_live`) | **6/6 OK** | **0** | combined 10.32 s |
| `backend/tests/test_alerts.py` | 30 alarm/filter/CloudFormation tests (incl. `stream_breaker_opened`) | **30/30 OK** | **0** | 0.36 s |
| `backend/tests/test_deploy_state.py` | 9 deploy state / maintenance tests | **9/9 OK** | **0** | combined 15.46 s |
| `backend/tests/test_deploy_grants.py` | 14 IAM / CloudFormationRole / DeployRole parity tests | **14/14 OK** | **0** | combined 15.46 s |
| `backend/tests/test_vague3_infra_optimisations.py` | 13 infra optimisation tests (incl. `VAGUE3_9` live stack) | **13/13 OK** | **0** | combined 15.46 s |
| `backend/tests/test_ci_zones.py` | 31 CI zone routing tests | **31/31 OK** | **0** | combined 15.46 s |
| `backend/tests/test_worker.py` | 61 worker tests on PG 18.3 (`vega_v2_ta_td_r3_worker`) | **61/61 OK** | **0** | 45.93 s |
| `backend/tests/test_deploy_flow.py` (Round 1 full + Round 3 live/daemon/Wave2 re-run) | Full **58/58 OK** (Round 1, 1372.63 s) + Round 3 targeted **7/7 OK** (`DeployFakesDaemonTest`, `test_GH348_live_blocking_migration_*`, `Wave2DeployPackageAndSsmTest`) on Colima 29.2.1 + PG 18.3 (`vega_v2_td_r3_deploy_flow`) | **58/58 + 7/7 OK** | **0** | 67.67 s (R3) |
| `node --test backend/api/test/live.test.mjs` | 6 Node Live Read API tests | **6/6 pass** | **0** | 0.08 s |
| `uvx cfn-lint` (`us-east-2` 8 templates + `us-east-1` 3 templates) | All 11 CloudFormation templates | **PASS (0 errors, 0 warnings)** | — | ~4 s |
| `bash -n infra/aws/deploy.sh` | Shell syntax validation | **PASS** | — | <0.1 s |
| `python3 -m py_compile` (all modified `.py` files) | Bytecode syntax verification | **PASS** | — | <0.5 s |

**Total distinct automated checks**: **318/318 tests PASS (`0` failed, `0` skipped)** (`267` executed fresh in Round 3 + full `58/58` deploy_flow in Round 1 with `7/7` live/daemon/Wave2 re-run in Round 3) + `cfn-lint` (11/11 templates) + `bash -n` + `py_compile`.

---

## 5. Measured Local SSE & REST Latency Snapshot (Round 3 Run)

Captured by setting `VEGA_LIVE_LATENCY_EVIDENCE=<output-path.json>` during `test_live_pitchapi_stream_e2e.py` (synthetic local HTTP/1.1 wire + PG 18.3; the optional temporary output file is deleted after embedding its values below so the git working tree remains clean):

```json
{
  "rest_fast_goal_with_slow_sibling": {
    "description": "local synthetic REST round: fast match answers at once with a goal, sibling answers after 3.0 s",
    "fast_goal_committed_after_round_start_ms": 18.3,
    "slow_sibling_committed_after_round_start_ms": 3026.2,
    "slow_sibling_returned_after_round_start_ms": 3025.6
  },
  "stream_change_to_commit": {
    "description": "local SSE server write -> DynamoDB-compatible commit + broadcast, via main()",
    "max_ms": 4.66,
    "median_ms": 0.48,
    "min_ms": 0.36,
    "n": 21,
    "p95_ms": 2.67
  }
}
```

---

## 6. Exact Rerun Commands

```bash
# 1. PitchAPI Live SSE E2E (67 tests, disposable PG 18.3 DB; set VEGA_LIVE_LATENCY_EVIDENCE=/tmp/live-latency.json to capture latency JSON)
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
