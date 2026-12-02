# Track D — PitchAPI Live SSE Hardening & Speed — E2E Validation Evidence

- **Branch**: `feat/pitchapi-live-sse-hardening-and-speed` (branched from `origin/main@ff8d886c`)
- **Date**: 2026-12-02 (Round 11 Final Hardening after Round 10 Adversarial Audit `#306`)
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
  - Round 11 (Audit `#306` remediation): All **6 P1 + 3 P2** findings (`R10-P1-1..R10-P1-6`, `R10-P2-1..R10-P2-3`) + 1-line operational bootstrap note.
- **Operational bootstrap note**: Because the pre-Track-D incumbent (`origin/main@ff8d886c`) does not yet carry Track D's `rollover_grace_seconds=120s`, run the one-time initial `ff8d886c -> Track D` deployment outside an active match window; all subsequent `Track D -> Track D+1` deploys execute zero-blackout handoff (`deploy-roles.yaml` stays untouched).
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
- **Round 7 (`8b654d50`)**: Added 7 failing-first E2E tests covering all 7 `#287` findings, verified **`7/7 RED`** against `a5d8dc9d` on `vega_v2_td_r7_red`.
- **Round 8 (`f21fe943`)**: Added 5 failing-first E2E tests covering all 5 `#291` findings, verified **`5/5 RED`** against `8b654d50` on `vega_v2_td_r8_red`.
- **Round 9 (`a4c3adfe`)**: Added 6 failing-first E2E tests covering all 7 `#295` findings, verified **`6/6 RED`** against `f21fe943` on `vega_v2_td_r9_red`.
- **Round 10 (`acad2c6a`)**: Added 6 failing-first E2E tests covering all 6 `#300` findings, verified **`6/6 RED`** against `a4c3adfe` on `vega_v2_td_r10_red`.
- **Round 11 (Audit `#306` Remediation)**: Updated `PL-45/PL-49` in `FAILURE_MODES.md` first, added **9 failing-first E2E tests** (`test_R11_P1_1_...` through `test_R11_P2_3_...`) covering all 9 `#306` findings, and verified **`9/9 RED`** (`FAILED (failures=8, errors=1)`) against unmodified `acad2c6a` on disposable `vega_v2_td_r11_red` before editing production code.

---

## 3. Summary of Round 11 Audit Fixes (`R10-P1-1..R10-P1-6` & `R10-P2-1..R10-P2-3`)

### P1 Fixes (6)
- **R10-P1-1 (`store.py`, `pitchapi_adapter.py`)**: Checked `if target <= now:` BEFORE `_sync_quota_headers()` so expired delayed 429s never clobber a newer same-day healthy rolling window; added optional `remaining_until` (`provider_remaining_until`) to `record_provider_quota()` in both `MemoryStore` and `DynamoStore`, capped `can_consume_daily_quota()` / `_can_admit_call()` / `_apply_quota_refusal()` with `min(reset_at, provider_remaining_until)`, treated `provider_remaining_until <= now` as expired so fresh post-expiry `remaining` cleanly replaces `0` while clearing (`REMOVE`) `provider_remaining_until`.
- **R10-P1-2 (`store.py`, `pitchapi_adapter.py`)**: Recorded monotonic `provider_observed_at` whenever `record_provider_quota()` writes `remaining` (preserving exact 3-attempt DynamoDB WCU budget); kept explicit `X-Quota-Reset` comparison when present and stopped guessing `cand_rst_ts` from `Retry-After` or midnight when absent — superseding reset-less 429s iff a healthy durable row has `day_key > receipt_day` OR `provider_observed_at > receipt.timestamp()`.
- **R10-P1-3 (`pitchapi.py`, `pitchapi_adapter.py`)**: Added `received_at: datetime | None = None` on `PitchResult` and optional `wall_clock=None` on `PitchClient.fetch()`; captured `headers_received_at` in `_request_with_receipt()` immediately after `self._pool.request(..., preload_content=False)` BEFORE `resp.read()`, carried onto every returned `PitchResult` and raised `PitchError`, and consumed it in `poll()` and `poll_batch()` (passing `wall_clock=self.clock` via `inspect.signature`).
- **R10-P1-4 (`pitchapi.py`, `pitchapi_adapter.py`)**: Added `_parse_retry_after(..., now=headers_received_at)` and `retry_after_at` on `PitchError` in both `_stream_refusal()` and `fetch()`; used exact `error.retry_after_at` in `DAILY_QUOTA_EXCEEDED`, `RATE_LIMIT_EXCEEDED`, and `_apply_stream_capacity_refusal()` so elapsed HTTP-dates expire cleanly instead of falling through to UTC midnight and future HTTP-dates wake at the exact target while numeric `retry_after=0` keeps fallback.
- **R10-P1-5 (`ingestor.py`)**: Removed `last_lease_err = None` after wait-loop `store.lease()` returns `False` so an ordinary `TransactionConflictException` retry never erases a prior lost-ACK error (cleared ONLY on acquisition, confirmed release, or consistent `get_state(INGESTOR)` confirming non-ownership).
- **R10-P1-6 (`ingestor.py`)**: In final `finally:` (when not holding lease for `has_unpersisted_embargo`), checked consistent `store.get_state(INGESTOR)` whenever `store.release_lease()` raises; if non-ownership cannot be confirmed, logged `outcome=lease_release_unresolved` and escalated `exit_code = 1` (if `0`).

### P2 Fixes (3)
- **R10-P2-1 (`store.py`, `ingestor.py`)**: Capped precise float `valid_until = start_now.timestamp() + min(ROLLOVER_READY_TTL_SECONDS, rem_wait)` in BOTH initial and extended heartbeat phases alongside integer DynamoDB TTL `expires_at = int(math.ceil(valid_until))`, and validated `valid_until > now` (fallback `expires_at`) in `_successor_ready()`, `claim_rollover_handoff()`, and `signal_rollover_ready()` replacement checks.
- **R10-P2-2 (`ingestor.py`)**: Resampled `post_read = max(cur, self.clock())` after `get_rollover_ready()` and `post_claim = max(post_read, self.clock())` after `claim_rollover_handoff()`, validating `_successor_ready()` against both before setting `stop_reason = "task_def_changed"`.
- **R10-P2-3 (`infra/aws/deploy.sh`)**: Widened same-revision retry `stopped_window_floor` to `deploy_live_started_epoch - 900` (full 15-min `IngestorSchedule` interval), suppressing Pass 2 ONLY when zero old tasks are `STOPPING` and a current-revision `RUNNING` task started strictly after the latest old task's `stoppedAt` or has uptime `>= 120 s`.

---

## 4. Round 11 GREEN Verification Results (0 Skips Across Every Suite)

| Suite / Check | Scope | Result | Skips | Runtime |
| --- | --- | --- | --- | --- |
| `backend/tests/test_live_pitchapi_stream_e2e.py` | **126 E2E tests** (29 `#360` + 15 R1 + 13 R2 [7 P1 + 6 split P2] + 10 R3 + 7 R4 + 7 R5 + 12 R6 + 7 R7 + 5 R8 + 6 R9 + 6 R10 + 9 R11) on PG 18.3 (`vega_v2_td_r11_stream`) | **126/126 OK** | **0** | 31.19 s |
| `backend/tests/test_live_pitchapi_e2e.py` | 23 PitchAPI live E2E & contract tests on PG 18.3 (`vega_v2_td_r11_live`) | **23/23 OK** | **0** | combined 8.00 s |
| `backend/tests/test_live.py` | 6 core live ingestor/store/AppSync tests on PG 18.3 (`vega_v2_td_r11_live`) | **6/6 OK** | **0** | combined 8.00 s |
| `backend/tests/test_alerts.py` | 30 alarm/filter/CloudFormation tests (incl. `stream_breaker_opened`) | **30/30 OK** | **0** | combined 13.75 s |
| `backend/tests/test_deploy_state.py` | 9 deploy state / maintenance tests | **9/9 OK** | **0** | combined 13.75 s |
| `backend/tests/test_deploy_grants.py` | 14 IAM / CloudFormationRole / DeployRole parity tests | **14/14 OK** | **0** | combined 13.75 s |
| `backend/tests/test_vague3_infra_optimisations.py` | 13 infra optimisation tests (incl. `VAGUE3_9` live stack) | **13/13 OK** | **0** | combined 13.75 s |
| `backend/tests/test_ci_zones.py` | 31 CI zone routing tests | **31/31 OK** | **0** | combined 13.75 s |
| `backend/tests/test_worker.py` | 61 worker tests on PG 18.3 (`vega_v2_ta_td_r11_worker`) | **61/61 OK** | **0** | 22.48 s |
| `backend/tests/test_deploy_flow.py` (Round 1 full + Round 11 live/daemon/Wave2 re-run) | Full **58/58 OK** (Round 1, 1372.63 s) + Round 11 targeted **7/7 OK** (`DeployFakesDaemonTest`, `test_GH348_live_blocking_migration_*`, `Wave2DeployPackageAndSsmTest`) on Colima 29.2.1 + PG 18.3 (`vega_v2_td_r11_deploy_flow`) | **58/58 + 7/7 OK** | **0** | 60.66 s (R11) |
| `node --test backend/api/test/live.test.mjs` | 6 Node Live Read API tests | **6/6 pass** | **0** | 0.07 s |
| `uvx cfn-lint` (`us-east-2` 8 templates + `us-east-1` 3 templates) | All 11 CloudFormation templates | **PASS (0 errors, 0 warnings)** | — | ~4 s |
| `bash -n infra/aws/deploy.sh` | Shell syntax validation | **PASS** | — | <0.1 s |
| `python3 -m py_compile` (all modified `.py` files) | Bytecode syntax verification | **PASS** | — | <0.5 s |

**Total distinct automated checks**: **377/377 tests PASS (`0` failed, `0` skipped)** (`326` executed fresh in Round 11 + full `58/58` deploy_flow in Round 1 with `7/7` live/daemon/Wave2 re-run in Round 11) + `cfn-lint` (11/11 templates) + `bash -n` + `py_compile`.

---

## 5. Measured Local SSE & REST Latency Snapshot (Round 11 Run)

Captured by setting `VEGA_LIVE_LATENCY_EVIDENCE=<output-path.json>` during `test_live_pitchapi_stream_e2e.py` (synthetic local HTTP/1.1 wire + PG 18.3; the optional temporary output file is deleted after embedding its values below so the git working tree remains clean):

```json
{
  "rest_fast_goal_with_slow_sibling": {
    "description": "local synthetic REST round: fast match answers at once with a goal, sibling answers after 3.0 s",
    "fast_goal_committed_after_round_start_ms": 11.9,
    "slow_sibling_committed_after_round_start_ms": 3017.2,
    "slow_sibling_returned_after_round_start_ms": 3016.2
  },
  "stream_change_to_commit": {
    "description": "local SSE server write -> DynamoDB-compatible commit + broadcast, via main()",
    "max_ms": 14.78,
    "median_ms": 0.64,
    "min_ms": 0.41,
    "n": 21,
    "p95_ms": 1.22
  }
}
```

---

## 6. Exact Rerun Commands

```bash
# 1. PitchAPI Live SSE E2E (126 tests, disposable PG 18.3 DB; set VEGA_LIVE_LATENCY_EVIDENCE=/tmp/live-latency.json to capture latency JSON)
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
- **Strict Track D file ownership boundary**: Verified exact 20-file Track D diff vs `ff8d886c` (`origin/main...HEAD` == 20 files, 0 overlap with Track B `#366`); 0 edits outside owned paths.
- **SQL migrations**: 0 (`backend/sql/*` untouched).
- **Frontend**: 0 (`dashboard/frontend/*` untouched; Stage 1C `P2-8` deferred pending mockup approval).
