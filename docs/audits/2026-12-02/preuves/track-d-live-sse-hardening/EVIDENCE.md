# Track D — PitchAPI Live SSE Hardening & Speed — E2E Validation Evidence

- **Branch**: `feat/pitchapi-live-sse-hardening-and-speed` (branched from `origin/main@ff8d886c`)
- **Date**: 2026-12-02 (Round 5 Final Hardening after Round 4 Adversarial Audit `#279`)
- **Scope**:
  - Round 1 (`fcaf50fc`): All 8 P1 bugfixes (`P1-1..P1-8`), all 7 Backend P2 fixes (`P2-1..P2-7`), and all 5 Backend Latency & Resilience Upgrades (`Upgrades #1–#5`), documented as failure modes `PL-37..PL-51` in `backend/vega/live/FAILURE_MODES.md`.
  - Round 2 (`232926df`): All **7 P1 + 8 P2** findings from Round 1 audit `#265` (`R1-P1-1..R1-P1-7`, `R1-P2-1..R1-P2-8`).
  - Round 3 (`fa41ac95`): All **3 P1 + 7 P2** findings from Round 2 audit `#271` (`R2-P1-1..R2-P1-3`, `R2-P2-1..R2-P2-7`).
  - Round 4 (`fcbe8881`): All **2 P1 + 5 P2** findings from Round 3 audit `#275` (`R3-P1-1..R3-P1-2`, `R3-P2-1..R3-P2-5`).
  - Round 5 (Audit `#279` remediation): All **2 P1 + 5 P2** findings (`R4-P1-1..R4-P1-2`, `R4-P2-1..R4-P2-5`).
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
- **Round 5 (Audit `#279` Remediation)**: Added **7 failing-first E2E tests** (`test_R5_P1_1_...` through `test_R5_P2_5_...`) covering all 7 `#279` findings, verified **`7/7 RED`** against unmodified `fcbe8881` on disposable `vega_v2_td_r5_red` before editing production code, and updated `PL-37..PL-51` in `FAILURE_MODES.md`.

---

## 3. Summary of Round 5 Audit Fixes (`R4-P1-1..R4-P1-2` & `R4-P2-1..R4-P2-5`)

### P1 Fixes (2)
- **R4-P1-1 (`store.py`, `pitchapi_adapter.py`)**:
  - In both `MemoryStore` and `DynamoStore` `record_provider_quota()`: cleared stale `provider_remaining` (`pop` / `REMOVE provider_remaining`) whenever a reset-only update advances into a strictly newer window (`cur_rst < reset_at - 60`), enforced monotonic max `provider_reset_at` (never rewinding, even within 60 s jitter), and cleared expired `provider_reset_at` on remaining-only updates once `cur_rst <= now`.
  - In `_sync_quota_headers()`: returned immediately on reset-only (`remaining is None`) responses and on rejected older-window responses (`int(recorded["provider_reset_at"]) > int(reset_at) + 60`); trusted strictly `recorded.get("provider_remaining")` when `recorded` is a dict (never falling back to incoming `remaining` on a reset-only durable row); derived pause/embargo deadline from durable `recorded["provider_reset_at"]` (when `> now`) before falling back to `clamped_reset` / UTC midnight.
- **R4-P1-2 (`infra/aws/deploy.sh`)**: Aborted (`exit 1`) BEFORE mutating `vega-v2-live` when pre-stack `ecs list-tasks` fails while `prev_live_provider` is non-empty, AND failed closed (`exit 1`) if post-stack `new_live_td=$(live_output IngestorTaskDefinition)` is empty while `live_running` is non-empty and `pass1_rollover_at` is empty.

### P2 Fixes (5)
- **R4-P2-1 (`store.py`, `ingestor.py`)**: Added `ROLLOVER_READY_KEY = "rollover#ready"` to `_is_meta_key()` and `signal_rollover_ready` / `get_rollover_ready` / `clear_rollover_ready` on `MemoryStore` & `DynamoStore` (zero IAM/CFN changes). Successor (`wait_rollover=True`) signals `rollover#ready` before entering its lease-wait loop and clears it in `finally:`. Incumbent keeps `ScheduleGuard.check()` and `schedule_disabled`/errors/`SIGTERM` immediate (0 s grace), while on `task_def_changed` ONLY keeps streaming up to `V2_LIVE_ROLLOVER_GRACE_SECONDS` (default 120 s, clamping `next_sleep_seconds() <= 2 s` and polling `get_rollover_ready() <= 2 s`) until successor signals ready or grace expires — closing the ~75–90 s deploy handoff blackout.
- **R4-P2-2 (`pitchapi_adapter.py`)**: Added `_is_expiring_prewarm()` to narrow unread-mailbox close deferral in `sync_streams()` strictly to expiring `scheduled` pre-warms (never `core_status == "suspended"`, `finished`, `abandoned`, `live_finalized`, `core_complete_at`, `key_retired`, `out_of_scope`, `replaced_by`, `staging`, `_stream_ended`, `_match_503_backoff`, ban, or skip).
- **R4-P2-3 (`store.py`, `pitchapi_adapter.py`)**: Defaulted absent `provider_reset_at` (`None`, distinct from explicit expired `reset_at <= now`) on `quota#utc#YYYY-MM-DD` to `YYYY-MM-DD 24:00:00Z` in `MemoryStore`/`DynamoStore.can_consume_daily_quota()` and `PitchApiLiveAdapter._can_admit_call()` so remaining-only headers enforce in-flight reserve protection.
- **R4-P2-4 (`pitchapi_adapter.py`)**: Tracked `has_tier2_due` in `workload_profile()` for any due non-`half_time`, non-`core_in_play` probe (e.g. newly kicked-off `scheduled` match) and capped `reserved_cap = max_rpm - 1` when `has_tier2_due` is True (keeping `n_probes` strictly for 503 pacing) so 8 streams + 7 overflow REST fixtures never starve a newly kicked-off fixture.
- **R4-P2-5 (`ingestor.py`, `store.py`)**: Sampled `acquired_now = _now()` AFTER `store.lease(...)` succeeds; required explicit `prior.get("lease_until") == 0` (no default `0`); stored subsecond `released_at` (`f"{float(...):.3f}"`) in `DynamoStore.release_lease()`.

---

## 4. Round 5 GREEN Verification Results (0 Skips Across Every Suite)

| Suite / Check | Scope | Result | Skips | Runtime |
| --- | --- | --- | --- | --- |
| `backend/tests/test_live_pitchapi_stream_e2e.py` | **81 E2E tests** (29 `#360` + 15 R1 + 13 R2 [7 P1 + 6 split P2] + 10 R3 + 7 R4 + 7 R5) on PG 18.3 (`vega_v2_td_r5_stream`) | **81/81 OK** | **0** | 28.66 s |
| `backend/tests/test_live_pitchapi_e2e.py` | 23 PitchAPI live E2E & contract tests on PG 18.3 (`vega_v2_td_r5_live`) | **23/23 OK** | **0** | combined 9.18 s |
| `backend/tests/test_live.py` | 6 core live ingestor/store/AppSync tests on PG 18.3 (`vega_v2_td_r5_live`) | **6/6 OK** | **0** | combined 9.18 s |
| `backend/tests/test_alerts.py` | 30 alarm/filter/CloudFormation tests (incl. `stream_breaker_opened`) | **30/30 OK** | **0** | 0.37 s |
| `backend/tests/test_deploy_state.py` | 9 deploy state / maintenance tests | **9/9 OK** | **0** | combined 14.73 s |
| `backend/tests/test_deploy_grants.py` | 14 IAM / CloudFormationRole / DeployRole parity tests | **14/14 OK** | **0** | combined 14.73 s |
| `backend/tests/test_vague3_infra_optimisations.py` | 13 infra optimisation tests (incl. `VAGUE3_9` live stack) | **13/13 OK** | **0** | combined 14.73 s |
| `backend/tests/test_ci_zones.py` | 31 CI zone routing tests | **31/31 OK** | **0** | combined 14.73 s |
| `backend/tests/test_worker.py` | 61 worker tests on PG 18.3 (`vega_v2_ta_td_r5_worker`) | **61/61 OK** | **0** | 28.20 s |
| `backend/tests/test_deploy_flow.py` (Round 1 full + Round 5 live/daemon/Wave2 re-run) | Full **58/58 OK** (Round 1, 1372.63 s) + Round 5 targeted **7/7 OK** (`DeployFakesDaemonTest`, `test_GH348_live_blocking_migration_*`, `Wave2DeployPackageAndSsmTest`) on Colima 29.2.1 + PG 18.3 (`vega_v2_td_r5_deploy_flow`) | **58/58 + 7/7 OK** | **0** | 63.17 s (R5) |
| `node --test backend/api/test/live.test.mjs` | 6 Node Live Read API tests | **6/6 pass** | **0** | 0.07 s |
| `uvx cfn-lint` (`us-east-2` 8 templates + `us-east-1` 3 templates) | All 11 CloudFormation templates | **PASS (0 errors, 0 warnings)** | — | ~4 s |
| `bash -n infra/aws/deploy.sh` | Shell syntax validation | **PASS** | — | <0.1 s |
| `python3 -m py_compile` (all modified `.py` files) | Bytecode syntax verification | **PASS** | — | <0.5 s |

**Total distinct automated checks**: **332/332 tests PASS (`0` failed, `0` skipped)** (`281` executed fresh in Round 5 + full `58/58` deploy_flow in Round 1 with `7/7` live/daemon/Wave2 re-run in Round 5) + `cfn-lint` (11/11 templates) + `bash -n` + `py_compile`.

---

## 5. Measured Local SSE & REST Latency Snapshot (Round 5 Run)

Captured by setting `VEGA_LIVE_LATENCY_EVIDENCE=<output-path.json>` during `test_live_pitchapi_stream_e2e.py` (synthetic local HTTP/1.1 wire + PG 18.3; the optional temporary output file is deleted after embedding its values below so the git working tree remains clean):

```json
{
  "rest_fast_goal_with_slow_sibling": {
    "description": "local synthetic REST round: fast match answers at once with a goal, sibling answers after 3.0 s",
    "fast_goal_committed_after_round_start_ms": 16.5,
    "slow_sibling_committed_after_round_start_ms": 3016.0,
    "slow_sibling_returned_after_round_start_ms": 3015.4
  },
  "stream_change_to_commit": {
    "description": "local SSE server write -> DynamoDB-compatible commit + broadcast, via main()",
    "max_ms": 5.35,
    "median_ms": 0.45,
    "min_ms": 0.35,
    "n": 21,
    "p95_ms": 3.01
  }
}
```

---

## 6. Exact Rerun Commands

```bash
# 1. PitchAPI Live SSE E2E (81 tests, disposable PG 18.3 DB; set VEGA_LIVE_LATENCY_EVIDENCE=/tmp/live-latency.json to capture latency JSON)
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
