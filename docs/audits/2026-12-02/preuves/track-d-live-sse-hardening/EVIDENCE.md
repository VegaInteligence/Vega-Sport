# Track D — PitchAPI Live SSE Hardening & Speed — E2E Validation Evidence

- **Branch**: `feat/pitchapi-live-sse-hardening-and-speed` (branched from `origin/main@ff8d886c`)
- **Date**: 2026-12-02 (Round 2 Hardening after Round 1 Adversarial Audit `#265`)
- **Scope**:
  - Round 1: All 8 P1 bugfixes (`P1-1..P1-8`), all 7 Backend P2 fixes (`P2-1..P2-7`), and all 5 Backend Latency & Resilience Upgrades (`Upgrades #1–#5`), documented as failure modes `PL-37..PL-51` in `backend/vega/live/FAILURE_MODES.md`.
  - Round 2: All **7 P1 + 8 P2** findings from `live-sse-verifier` + Astra 6.2 Max Round 1 audit (`R1-P1-1..R1-P1-7`, `R1-P2-1..R1-P2-8`).
- **Exclusions**: Stage 1C frontend (`dashboard/frontend/*` / `P2-8`, requires separate design mockup approval per `AGENTS.md`), Track B files, `.github/workflows/ci.yml`, `infra/aws/deploy-roles.yaml`, and `backend/sql/*` (0 SQL migrations).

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

### Round 2 (Audit `#265` Remediation)
1. Updated `PL-37..PL-51` in `backend/vega/live/FAILURE_MODES.md` FIRST with Round 2 edge cases (`R1-P1-1..R1-P1-7`, `R1-P2-1..R1-P2-8`).
2. Added 8 failing-first PG 18.3 / HTTP / shell E2E tests (`test_R2_P1_1_...` through `test_R2_P2_1_to_P2_8_...`) covering all 15 audit findings.
3. Executed all 8 against unmodified `fcaf50fc` on disposable `vega_v2_td_r2_red` (dropped in `finally:`):
   - **Result**: **`8/8 RED`** (`Ran 8 tests ... FAILED (failures=6, errors=2)`), confirming every audit finding reproduced before implementing fixes.

---

## 3. Summary of Round 2 Audit Fixes (`R1-P1-1..R1-P1-7` & `R1-P2-1..R1-P2-8`)

### P1 Fixes (7)
- **R1-P1-1 (`pitchapi_adapter.py`, `ingestor.py`)**: Added `sync_slot_generation(key, match, prev_gen, new_gen)` (strictly matching `slot.match == match and slot.generation == prev_gen`) and invoked it after same-partition staged generation bumps in `_on_stream_snapshot()`, `_on_rest_result()`, and `_self_heal_staging()`.
- **R1-P1-2 (`pitchapi_adapter.py`)**: Guarded `heartbeat_lost` in `_check_stream_health()` with `self._mailbox.stop_if_no_frame_since(slot, slot.frames)` under `StreamMailbox._space` (calling `self._wake.set()` and deferring close whenever unread frames remain).
- **R1-P1-3 (`broadcast.py`, `ingestor.py`)**: Added `should_stop` + `_aborted` + `_in_flight_posts` fence checked under `self._cond` immediately before every HTTP POST (after credential signing), retained worker handles until exit, and deferred `self._pool.clear()` until `_in_flight_posts == 0`; queue-full eviction prefers queues with `len(q) >= 2` so every match keeps its newest revision; isolated `_on_published` callback exceptions from `_publish_sync`.
- **R1-P1-4 (`ingestor.py`)**: Tracked `_last_contact_persisted_at` and `_last_live_contact_persisted_at` separately (both cleared on evict/clear and advanced on durable `write_round`/`touch_watermarks`), never throttling when `last_live_contact_at` is missing or `>= 15 s` stale, and always merging observed contact timestamps into in-memory `state`/`_states_cache` when throttling durable writes.
- **R1-P1-5 (`pitchapi_adapter.py`, `ingestor.py`)**: Kept established pre-warmed streams eligible across `[kickoff - 45 s, kickoff + 180 s]` (no kill at `T=0`); allowed 1 post-503 kickoff retry (`_prewarm_kickoff_retry`) without error-breaker noise; kept `_after_stream()` from blocking `kickoff_probe_reset` when an unstarted `scheduled` pre-warm closes; admitted `scheduled` pre-warms (`act == 2`) with `priority=False` under `non_priority_cap` (`reserved_rpm`); allowed active `in_play`/`core_in_play` to preempt `scheduled` pre-warms with `0 s` hold hysteresis (bypassing swap cooldown).
- **R1-P1-6 (`store.py`, `ingestor.py`)**: Replaced lexicographical watermark comparisons in `MemoryStore.touch_watermarks` with parsed UTC datetimes (`_parse_iso_ts`), replaced `#w0 <= :w0` in `DynamoStore.touch_watermarks` with CAS equality (`prev_last_fetched_at` + `prev_revision`), and handled failed `_persist_watermarks()` in `_apply_snapshot()` by setting `meta["fresh_accepted"] = False` and `meta["match_fence_deferred"] = True`.
- **R1-P1-7 (`deploy.sh`, `ingestor.py`)**: Scheduled `LiveRolloverAt` (`now + 90 s`) directly in **Pass 1** of `deploy_live_stack()` whenever a live task is `RUNNING` and task-def params/image changed (keeping Pass 2 at `now + 90 s` only for template-only rotations), warned visibly on stderr if `ecs list-tasks` errors, and bumped default `V2_LIVE_ROLLOVER_WAIT_SECONDS` to `90`.

### P2 Fixes (8)
- **R1-P2-1 (`stream.py`, `pitchapi_adapter.py`)**: Tracked `slot.fresh_frames` (incremented only on `fresh_accepted`) and checked caught-up freshness in `record_rest_change()` so duplicate/stale/canceled SSE frames cannot cancel REST demotion.
- **R1-P2-2 (`pitchapi_adapter.py`)**: Refreshed `admit_now = self.clock()` right after `prepare()` / `on_dispatch()` and right before `_admit_call()` in both `sync_streams()` and `poll_batch()`.
- **R1-P2-3 (`pitchapi_adapter.py`, `store.py`)**: Tracked `_unacked_stream_opens` by `sid` until `"opened"`/`"failed"` or thread exit (surviving slot retirement), and merged `provider_remaining = min(existing, new)` monotonically downward within the same `provider_reset_at` window in both `MemoryStore` and `DynamoStore`.
- **R1-P2-4 (`pitchapi_adapter.py`)**: Aborted and joined preemption victims (`<= 0.25 s`) BEFORE `prepare`/`on_dispatch`/`_admit_call` and opened a replacement ONLY if `len(_streams) + retiring < cap`; required `comp_tier == 1` for Big-5 tier-1 rank.
- **R1-P2-5 (`stream.py`)**: Set `slot.handshake_done = True` under `StreamMailbox._space` on BOTH `"opened"` and `"failed"` so `stop_if_not_opened()` never discards queued refusal notices.
- **R1-P2-6 (`pitchapi.py`, `stream.py`, `pitchapi_adapter.py`)**: Tightened `_stream_refusal()` 429 capacity regex so generic RPM diagnostics mentioning `"stream requests"`/`"stream endpoint"` remain `RATE_LIMIT_EXCEEDED`; validated `math.isfinite()` and clamped `retry_after <= 3600.0`.
- **R1-P2-7 (`pitchapi_adapter.py`)**: Windowed `_stream_consec_errors` timestamps inside 5-min `STREAM_BREAKER_WINDOW` and fed `no_first_frame` into `_record_stream_storm_event()`.
- **R1-P2-8 (`ingestor.py`, `store.py`, `pitchapi_adapter.py`, `EVIDENCE.md`)**: Counted `OverflowRestMatches` strictly over `in_play` matches not in `open_stream_keys()`; suppressed `CommitToBroadcastMs` EMF for `NoopPublisher`; recorded `released_at` in `release_lease()` (`MemoryStore` + `DynamoStore`) so `RolloverGapSeconds` measures true incumbent-to-successor outage gap; embedded measured latency snapshot inline below without referencing uncommitted files.

---

## 4. Round 2 GREEN Verification Results (0 Skips Across Every Suite)

| Suite / Check | Scope | Result | Skips | Runtime |
| --- | --- | --- | --- | --- |
| `backend/tests/test_live_pitchapi_stream_e2e.py` | 52 E2E tests (29 existing `#360` + 15 Round 1 `PL-37..PL-51` + 8 Round 2 `R2_P1_1..R2_P2_8`) on PG 18.3 (`vega_v2_td_r2_stream2`) | **52/52 OK** | **0** | 30.10 s |
| `backend/tests/test_live_pitchapi_e2e.py` | 23 PitchAPI live E2E & contract tests on PG 18.3 (`vega_v2_td_r2_live`) | **23/23 OK** | **0** | combined 8.54 s |
| `backend/tests/test_live.py` | 6 core live ingestor/store/AppSync tests on PG 18.3 (`vega_v2_td_r2_live`) | **6/6 OK** | **0** | combined 8.54 s |
| `backend/tests/test_alerts.py` | 30 alarm/filter/CloudFormation tests (incl. `stream_breaker_opened`) | **30/30 OK** | **0** | combined 15.73 s |
| `backend/tests/test_deploy_state.py` | 9 deploy state / maintenance tests | **9/9 OK** | **0** | combined 15.73 s |
| `backend/tests/test_deploy_grants.py` | 14 IAM / CloudFormationRole / DeployRole parity tests | **14/14 OK** | **0** | combined 15.73 s |
| `backend/tests/test_vague3_infra_optimisations.py` | 13 infra optimisation tests (incl. `VAGUE3_9` live stack) | **13/13 OK** | **0** | combined 15.73 s |
| `backend/tests/test_ci_zones.py` | 31 CI zone routing tests | **31/31 OK** | **0** | combined 15.73 s |
| `backend/tests/test_worker.py` | 61 worker tests on PG 18.3 (`vega_v2_ta_td_r2_worker`) | **61/61 OK** | **0** | 64.69 s |
| `backend/tests/test_deploy_flow.py` (Round 1 full + Round 2 live/daemon/Wave2 re-run) | Full **58/58 OK** (Round 1, 1372.63 s) + Round 2 targeted **7/7 OK** (`DeployFakesDaemonTest`, `test_GH348_live_blocking_migration_*`, `Wave2DeployPackageAndSsmTest`) on Colima 29.2.1 + PG 18.3 (`vega_v2_td_r2_deploy_flow`) | **58/58 + 7/7 OK** | **0** | 76.71 s (R2) |
| `node --test backend/api/test/live.test.mjs` | 6 Node Live Read API tests | **6/6 pass** | **0** | 0.09 s |
| `uvx cfn-lint` (`us-east-2` 8 templates + `us-east-1` 3 templates) | All 11 CloudFormation templates | **PASS (0 errors, 0 warnings)** | — | ~4 s |
| `bash -n infra/aws/deploy.sh` | Shell syntax validation | **PASS** | — | <0.1 s |
| `python3 -m py_compile` (all 13 modified `.py` files) | Bytecode syntax verification | **13/13 PASS** | — | <0.5 s |

**Total distinct automated checks executed**: **303/303 tests PASS (`0` failed, `0` skipped)** + `cfn-lint` (11/11 templates) + `bash -n` + `py_compile` (13/13).

---

## 5. Measured Local SSE & REST Latency Snapshot (Round 2 Run)

Captured via `VEGA_LIVE_LATENCY_EVIDENCE` during `test_live_pitchapi_stream_e2e.py` (synthetic local HTTP/1.1 wire + PG 18.3):

```json
{
  "rest_fast_goal_with_slow_sibling": {
    "description": "local synthetic REST round: fast match answers at once with a goal, sibling answers after 3.0 s",
    "fast_goal_committed_after_round_start_ms": 19.9,
    "slow_sibling_committed_after_round_start_ms": 3026.5,
    "slow_sibling_returned_after_round_start_ms": 3025.7
  },
  "stream_change_to_commit": {
    "description": "local SSE server write -> DynamoDB-compatible commit + broadcast, via main()",
    "max_ms": 3.23,
    "median_ms": 0.5,
    "min_ms": 0.38,
    "n": 21,
    "p95_ms": 1.76
  }
}
```

---

## 6. Exact Rerun Commands

```bash
# 1. PitchAPI Live SSE E2E (52 tests, disposable PG 18.3 DB)
python3 - <<'PY'
import os, subprocess, sys, psycopg
admin = "postgresql://postgres@127.0.0.1:55483/postgres"
db = "vega_v2_td_stream_repro"
with psycopg.connect(admin, autocommit=True) as c:
    c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
    c.execute(f"CREATE DATABASE {db}")
try:
    env = dict(os.environ, PYTHONPATH="backend:backend/tests", VEGA_V2_LIVE_TEST_DSN=f"postgresql://postgres@127.0.0.1:55483/{db}")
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
