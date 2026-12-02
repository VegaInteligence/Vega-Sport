# Track D — PitchAPI Live SSE Hardening & Speed — E2E Validation Evidence

- **Branch**: `feat/pitchapi-live-sse-hardening-and-speed` (branched from `origin/main@ff8d886c`)
- **Date**: 2026-12-02 (Round 10 Final Hardening after Round 9 Adversarial Audit `#300`)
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
  - Round 10 (Audit `#300` remediation): All **5 P1 + 1 P2** findings (`R9-P1-1..R9-P1-5`, `R9-P2-1`).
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
- **Round 10 (Audit `#300` Remediation)**: Updated `PL-45/PL-49` in `FAILURE_MODES.md` first, added **6 failing-first E2E tests** (`test_R10_P1_1_...` through `test_R10_P2_1_...`) covering all 6 `#300` findings, and verified **`6/6 RED`** against unmodified `a4c3adfe` on disposable `vega_v2_td_r10_red` before editing production code.

---

## 3. Summary of Round 10 Audit Fixes (`R9-P1-1..R9-P1-5` & `R9-P2-1`)

### P1 Fixes (5)
- **R9-P1-1 (`pitchapi_adapter.py`)**: In `DAILY_QUOTA_EXCEEDED`, kept explicit `q_reset_s` precedence (`cand_rst_ts = receipt + q_reset_s`); when `q_reset_s is None` and `retry_s > 0`, computed `cand_rst_ts = max(_next_utc_midnight(receipt).timestamp(), receipt.timestamp() + retry_s)` so 23:59 rolling-window 429s aren't misclassified as stale; synthesized `reset_seconds=retry_s` in `sync_quota` ONLY when `q_rem <= self.quota_reserve` AND no pre-existing candidate row already holds `provider_reset_at > receipt + retry_s + 60` (so mid-day 12:00 short `Retry-After` still writes `remaining=0` cleanly).
- **R9-P1-2 (`infra/aws/deploy.sh`)**: Read `prev_rollover_at=$(live_param LiveRolloverAt)` before Pass 1; tracked `pass1_fresh_rollover=false` (`true` when `td_changed=true`); preserved strictly-future `prev_rollover_at` (`> now_utc`) into `pass1_rollover_at` on unchanged Pass 1 instead of wiping it; after Pass 1, when `pass1_fresh_rollover != true`, `prev_live_td == new_live_td`, and `[ -z "$pass1_rollover_at" ]`, ALWAYS ran the 120 s `STOPPING`/`STOPPED` check even when `live_running` contains current-revision duplicate tasks.
- **R9-P1-3 (`store.py`, `ingestor.py`)**: Added targeted `refresh_rollover_claim(owner, incumbent, *, now, expires_at)` on both `MemoryStore` and `DynamoStore` (`UpdateItem` conditioned on `ready_owner = :o AND claimed_by = :inc`, preserving `claimed_by`/`claimed_at`, with NO `PutItem` fallback); tracked `confirmed_claimant` on confirmed claim extension (`not ambiguous_claim`) in `main()` and refreshed on every extended-wait tick while `rem_ext = lease_deadline - monotonic > 0` with `expires_at = math.ceil(now + min(ROLLOVER_READY_TTL_SECONDS, rem_ext))` (never refreshing during `ambiguous_claim`).
- **R9-P1-4 (`ingestor.py`)**: Passed `retry_conflict=True` (with `TypeError` fallback) on confirmation `store.lease()`; on BOTH `False` and exception, verified ownership via consistent `store.get_state(INGESTOR)` (setting `leased = True` if owned & active, clearing `last_lease_err` ONLY when non-ownership is confirmed); on `stop_requested[0]` with `last_lease_err is not None`, cleared `last_lease_err` ONLY when `release_lease()` returns cleanly OR `get_state(INGESTOR)` confirms non-ownership, else logged `outcome=rollover_lease_unresolved` and returned exit code `1` (even on `SIGTERM`).
- **R9-P1-5 (`pitchapi.py`, `stream.py`, `pitchapi_adapter.py`)**: Added optional `received_at=None` on `PitchError` and `PitchStream`, optional `wall_clock=None` kwarg on `PitchClient.open_stream(endpoint, *, wall_clock=None)`, captured `headers_received_at = _wall()` immediately after `_stream_transport()` returns `resp` (BEFORE reading error bodies across UTC midnight), attached it to returned `PitchStream` and raised `PitchError`; passed `wall_clock=self.clock` via `inspect.signature` in `pitchapi_adapter.py`; used `getattr(..., "received_at", None) or _clk()` in `stream.py:run_stream()`.

### P2 Fix (1)
- **R9-P2-1 (`stream.py`)**: Captured `chunk_wall = datetime.now(timezone.utc)` ONCE right next to `got = time.monotonic()` immediately after `stream.read()` returns and passed `chunk_wall` to every `mailbox.frame(slot, value, chunk_wall, got)` decoded from that chunk so mailbox backpressure cannot inflate `ProviderToReceiptMs`.

---

## 4. Round 10 GREEN Verification Results (0 Skips Across Every Suite)

| Suite / Check | Scope | Result | Skips | Runtime |
| --- | --- | --- | --- | --- |
| `backend/tests/test_live_pitchapi_stream_e2e.py` | **117 E2E tests** (29 `#360` + 15 R1 + 13 R2 [7 P1 + 6 split P2] + 10 R3 + 7 R4 + 7 R5 + 12 R6 + 7 R7 + 5 R8 + 6 R9 + 6 R10) on PG 18.3 (`vega_v2_td_r10_stream`) | **117/117 OK** | **0** | 29.84 s |
| `backend/tests/test_live_pitchapi_e2e.py` | 23 PitchAPI live E2E & contract tests on PG 18.3 (`vega_v2_td_r10_live`) | **23/23 OK** | **0** | combined 5.42 s |
| `backend/tests/test_live.py` | 6 core live ingestor/store/AppSync tests on PG 18.3 (`vega_v2_td_r10_live`) | **6/6 OK** | **0** | combined 5.42 s |
| `backend/tests/test_alerts.py` | 30 alarm/filter/CloudFormation tests (incl. `stream_breaker_opened`) | **30/30 OK** | **0** | combined 16.05 s |
| `backend/tests/test_deploy_state.py` | 9 deploy state / maintenance tests | **9/9 OK** | **0** | combined 16.05 s |
| `backend/tests/test_deploy_grants.py` | 14 IAM / CloudFormationRole / DeployRole parity tests | **14/14 OK** | **0** | combined 16.05 s |
| `backend/tests/test_vague3_infra_optimisations.py` | 13 infra optimisation tests (incl. `VAGUE3_9` live stack) | **13/13 OK** | **0** | combined 16.05 s |
| `backend/tests/test_ci_zones.py` | 31 CI zone routing tests | **31/31 OK** | **0** | combined 16.05 s |
| `backend/tests/test_worker.py` | 61 worker tests on PG 18.3 (`vega_v2_ta_td_r10_worker`) | **61/61 OK** | **0** | 33.79 s |
| `backend/tests/test_deploy_flow.py` (Round 1 full + Round 10 live/daemon/Wave2 re-run) | Full **58/58 OK** (Round 1, 1372.63 s) + Round 10 targeted **7/7 OK** (`DeployFakesDaemonTest`, `test_GH348_live_blocking_migration_*`, `Wave2DeployPackageAndSsmTest`) on Colima 29.2.1 + PG 18.3 (`vega_v2_td_r10_deploy_flow`) | **58/58 + 7/7 OK** | **0** | 64.28 s (R10) |
| `node --test backend/api/test/live.test.mjs` | 6 Node Live Read API tests | **6/6 pass** | **0** | 0.08 s |
| `uvx cfn-lint` (`us-east-2` 8 templates + `us-east-1` 3 templates) | All 11 CloudFormation templates | **PASS (0 errors, 0 warnings)** | — | ~4 s |
| `bash -n infra/aws/deploy.sh` | Shell syntax validation | **PASS** | — | <0.1 s |
| `python3 -m py_compile` (all modified `.py` files) | Bytecode syntax verification | **PASS** | — | <0.5 s |

**Total distinct automated checks**: **368/368 tests PASS (`0` failed, `0` skipped)** (`317` executed fresh in Round 10 + full `58/58` deploy_flow in Round 1 with `7/7` live/daemon/Wave2 re-run in Round 10) + `cfn-lint` (11/11 templates) + `bash -n` + `py_compile`.

---

## 5. Measured Local SSE & REST Latency Snapshot (Round 10 Run)

Captured by setting `VEGA_LIVE_LATENCY_EVIDENCE=<output-path.json>` during `test_live_pitchapi_stream_e2e.py` (synthetic local HTTP/1.1 wire + PG 18.3; the optional temporary output file is deleted after embedding its values below so the git working tree remains clean):

```json
{
  "rest_fast_goal_with_slow_sibling": {
    "description": "local synthetic REST round: fast match answers at once with a goal, sibling answers after 3.0 s",
    "fast_goal_committed_after_round_start_ms": 20.1,
    "slow_sibling_committed_after_round_start_ms": 3020.4,
    "slow_sibling_returned_after_round_start_ms": 3019.2
  },
  "stream_change_to_commit": {
    "description": "local SSE server write -> DynamoDB-compatible commit + broadcast, via main()",
    "max_ms": 5.33,
    "median_ms": 0.48,
    "min_ms": 0.39,
    "n": 21,
    "p95_ms": 5.28
  }
}
```

---

## 6. Exact Rerun Commands

```bash
# 1. PitchAPI Live SSE E2E (117 tests, disposable PG 18.3 DB; set VEGA_LIVE_LATENCY_EVIDENCE=/tmp/live-latency.json to capture latency JSON)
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
