# Track D — PitchAPI Live SSE Hardening & Speed — E2E Validation Evidence

- **Branch**: `feat/pitchapi-live-sse-hardening-and-speed` (branched from `origin/main@ff8d886c`)
- **Date**: 2026-12-02
- **Scope**: All 8 P1 bugfixes (`P1-1..P1-8`), all 7 Backend P2 fixes (`P2-1..P2-7`), and all 5 Backend Latency & Resilience Upgrades (`Upgrades #1–#5`), documented as failure modes `PL-37..PL-51` in `backend/vega/live/FAILURE_MODES.md`.
- **Exclusions**: Stage 1C frontend (`dashboard/frontend/*` / `P2-8`, requires separate design mockup approval per `AGENTS.md`), Track B files, `.github/workflows/ci.yml`, `infra/aws/deploy-roles.yaml`, and `backend/sql/*` (0 SQL migrations).

---

## 1. Environment & Disposable Setup

- **PostgreSQL**: Local PostgreSQL 18.3 at `postgresql://postgres@127.0.0.1:55483/postgres`.
- **Disposable DB isolation**: Every database-backed suite ran against a freshly created disposable DB (`vega_v2_td_*`, and `vega_v2_ta_td_worker` for unedited `test_worker.py`), dropped cleanly in `finally:`. Zero prod AWS/RDS access.
- **Docker**: Colima (`macOS Virtualization.Framework`, aarch64, Docker Server `29.2.1`, socket `unix:///Users/lemonnierhugo/.colima/default/docker.sock`) used for full `test_deploy_flow.py`.
- **Python**: Python 3.14 (`psycopg`, `urllib3 2.7.0`, `boto3`, `botocore`).
- **CloudFormation Linter**: `uvx cfn-lint`.
- **Node.js**: `node --test backend/api/test/live.test.mjs` (and temporary read-only symlink `backend/api/node_modules` -> main workspace `node_modules` only during `test_alerts.py`, removed in `finally:`).

---

## 2. Strict Failure-Mode-First & RED-Before-GREEN Verification

1. **Failure modes documented FIRST**: Added `PL-37..PL-51` to `backend/vega/live/FAILURE_MODES.md` prior to writing code.
2. **Failing E2E tests written & verified RED BEFORE production edits**:
   - Added 15 PG 18.3 / real HTTP / raw TCP E2E tests (`test_PL37_P1_1_...` through `test_PL51_upgrades_1_5_...`) to `backend/tests/test_live_pitchapi_stream_e2e.py`.
   - Executed against unmodified `origin/main@ff8d886c` on disposable `vega_v2_td_red`:
     - **Result**: **`15/15 RED`** (`Ran 15 tests ... FAILED (failures=12, errors=3)`), proving every test reproduces its target failure mode before implementation.
   - Disposable DB `vega_v2_td_red` dropped cleanly in `finally:`.

---

## 3. Summary of Implemented Fixes & Upgrades

### P1 Bugfixes (`P1-1..P1-8`)
- **P1-1 (`PL-37`)**: `_mark_dispatched` and `_persist_watermarks` in `backend/vega/live/ingestor.py` resolve latest `_states_cache` state before mutating/persisting; `MemoryStore.touch_watermarks` and `DynamoStore.touch_watermarks` in `backend/vega/live/store.py` enforce monotonic watermarks so queued REST dispatches never rewind `_states_cache` over a newer SSE goal.
- **P1-2 (`PL-38`)**: `service_streams()` in `backend/vega/live/pitchapi_adapter.py` syncs `slot.generation` from `meta["new_generation"]` after staged writes (`needs_staging`) and increments `slot.applied` only after non-deferred/non-canceled application.
- **P1-3 (`PL-39`)**: `StreamMailbox.stop_if_not_opened()` and `stop_if_no_frame_received()` in `backend/vega/live/stream.py` arbitrate `open_timeout` and `no_first_frame` under `_space` lock, preventing discard of a queued `opened` notice or Frame #1 goal.
- **P1-4 (`PL-40`)**: `slot.last_snapshot_at` and `slot.last_document` advance only on fresh, non-stale newer observations (`meta["fresh_accepted"]` / `last_fresh_fetched_at`), preventing stale/duplicate frames from suppressing quiet-stream REST confirmation.
- **P1-5 (`PL-41`)**: `_check_stream_health()` renews match leases for open streams even when `slot.applied == 0`, and `_quiet_confirmation_at()` anchors to `slot.last_snapshot_at or slot.opened_at` when Frame #1 hits `QueryCanceled`.
- **P1-6 (`PL-42`)**: `workload_profile()` preserves non-zero Tier-1 RPM reservation while matches are streamed so Tier-2 T-5m bursts cannot starve SSE reconnects or quiet confirmations (`PL-20`).
- **P1-7 (`PL-43`)**: `PitchClient.open_stream()` in `backend/vega/pitchapi.py` enforces bounded `stream_handshake_timeout=10.0` on headers and bounded slow-loris error body reads (`min(stream_handshake_timeout, 2.0)`), enables `TCP_NODELAY`/`SO_KEEPALIVE`, and raises the read timeout to `stream_read_timeout=120.0` only after `200 text/event-stream` headers arrive; `_stop_streams()` joins reader threads before counting unresolved pending opens (zero spurious 10 s `quota#account` embargo on clean shutdown).
- **P1-8 (`PL-44`)**: `sync_streams()` reads fresh `self.clock()` (and `ingestor.step()` refreshes `now = self.clock()` before `_sync_streams`), preventing stale round timestamps from bypassing rolling RPM or debiting the wrong UTC day across midnight.

### Backend P2 Fixes (`P2-1..P2-7`)
- **P2-1 (`PL-45`)**: Global stream-capacity embargo applied for retired `STREAM_CAPACITY_EXCEEDED` handshakes and in-band `STREAM_LIMIT_EXCEEDED` errors; `_stream_refusal()` capacity regex matches `"8 active streams"`, `"too many live streams"`, `"stream limit"`, `"eight streams"` without misclassifying generic RPM 429s.
- **P2-2 (`PL-46`)**: `can_consume_daily_quota(..., inflight=...)` accounts for connecting/in-flight opens so 8 parallel opens never burst past `V2_LIVE_QUOTA_RESERVE`, without triggering a false midnight pause.
- **P2-3 (`PL-47`)**: Instant REST->SSE promotion (`_stream_round_requested = True` -> `idle()` returns immediately) and immediate `not_eligible` thread join & slot handoff in the same `sync_streams()` round.
- **P2-4 (`PL-48`)**: `adapter.pause_streams()` aborts/joins open SSE streams during DB and DynamoDB reconnect loops (exiting immediately with code 3 if `auth_failed` is observed); `_evict_match()` and `_clear_caches()` clear `_stream_lease_at` and `_last_contact_persisted_at`; shutdown 401 discovered during `adapter.close()` propagates exit code `3`.
- **P2-5 & P2-6 (`PL-49`)**: `LIVE_STREAM` (`V2_LIVE_STREAM`) wired end-to-end across `.github/workflows/deploy.yml`, `infra/aws/deploy_components.py`, `infra/aws/deploy.sh`, `infra/aws/live.yaml`, `backend/vega/live/ingestor.py`, and `backend/README.md`, preserving `test_deploy_state`/`test_deploy_grants`/`test_deploy_flow` compatibility; Pro/Free quota & `LivePollInterval` guidance updated.
- **P2-7 (`PL-50`)**: `core_status == "suspended"` excluded from SSE; idle `half_time` streams evictable by active `in_play` overflow under hysteresis.

### Backend Latency & Resilience Upgrades (`Upgrades #1–#5`)
1. **Upgrade #1 (`backend/vega/live/broadcast.py`)**: Persistent `urllib3.PoolManager` (`TCP_NODELAY` + `SO_KEEPALIVE`) + bounded per-match FIFO async worker threads (`async_mode=True` in `ingestor.main()`, default sync `False` preserved for existing sync callers), eliminating cross-match HoL blocking while guaranteeing strict per-match revision ordering (`_scheduled_matches` dedupe + bounded `flush()` / `close(timeout=1.5)` + thread-safe credential locking).
2. **Upgrade #2 (`backend/vega/live/pitchapi_adapter.py`, `ingestor.py`)**: T-45 s kickoff SSE pre-warming (single probe, pre-kickoff 503 retries strictly at kickoff without incrementing global error breaker), fast 15 s kickoff REST window `[T+0..T+180 s]`, instant REST->SSE promotion, and same-round `not_eligible` slot handoff.
3. **Upgrade #3 (`backend/vega/live/pitchapi_adapter.py`, `model.py`, `ingestor.py`)**: Zero-migration competition-tier slot allocator (`DISCOVERY_SQL` and `REFRESH_TRACKED_SQL` join `core.competitions` for `tier, kind, country_code, pc.provider_key`): UCL/UEL/International > Big-5 top flights > Tier-1 > lower tiers > evictable `half_time`, with 120 s hold hysteresis and max 1 swap per 60 s cooldown.
4. **Upgrade #4 (`infra/aws/live.yaml`, `infra/aws/deploy.sh`, `backend/vega/live/ingestor.py`)**: Zero-blackout rolling deploy handoff using `RolloverSchedule` (`vega-v2-live-rollover`, `at(${LiveRolloverAt})`, passing `V2_LIVE_WAIT_ROLLOVER=1`, zero IAM changes to `deploy-roles.yaml`) — replacement ECS task waits boundedly for `lease#ingestor` release with 0 RDS connections while waiting and emits `RolloverGapSeconds` EMF; second `stack` call in `deploy.sh` uses T+45 s headroom and is non-fatal fallback if CFN lags.
5. **Upgrade #5 (`backend/vega/live/pitchapi_adapter.py`, `ingestor.py`, `infra/aws/alerts.yaml`)**: Global 5-min SSE disconnect-storm circuit breaker (`outcome=stream_breaker_opened`, wired into `LiveCriticalErrorsFilter` in `alerts.yaml` + `test_alerts.py`); CloudWatch EMF metrics (`ProviderToReceiptMs`, `ReceiptToCommitMs`, `CommitToBroadcastMs`, `ActiveSseStreams`, `OverflowRestMatches`, `SseReconnectCount`, `SseFallbackActive`, `RolloverGapSeconds`, gated on `VEGA_EMF_METRICS=1`, silent when idle); 15 s contact-only `touch_watermarks` throttling on duplicate SSE frames without weakening `last_fetched_at`/`last_fresh_at`.

---

## 4. GREEN Verification Results (0 Skips Across Every Suite)

| Suite / Check | Scope | Result | Skips | Runtime |
| --- | --- | --- | --- | --- |
| `backend/tests/test_live_pitchapi_stream_e2e.py` | 44 E2E tests (29 existing `#360` + 15 new `PL-37..PL-51`) on PG 18.3 (`vega_v2_td_stream_final`) | **44/44 OK** | **0** | 22.99 s |
| `backend/tests/test_live_pitchapi_e2e.py` | 23 PitchAPI live E2E & contract tests on PG 18.3 (`vega_v2_td_live_final`) | **23/23 OK** | **0** | ~4.8 s |
| `backend/tests/test_live.py` | 6 core live ingestor/store/AppSync tests on PG 18.3 (`vega_v2_td_live_final`) | **6/6 OK** | **0** | ~0.5 s |
| `backend/tests/test_alerts.py` | 30 alarm/filter/CloudFormation tests (incl. `stream_breaker_opened`) | **30/30 OK** | **0** | ~0.4 s |
| `backend/tests/test_deploy_state.py` | 9 deploy state / maintenance tests | **9/9 OK** | **0** | included below |
| `backend/tests/test_deploy_grants.py` | 14 IAM / CloudFormationRole / DeployRole parity tests | **14/14 OK** | **0** | included below |
| `backend/tests/test_vague3_infra_optimisations.py` | 13 infra optimisation tests (incl. `VAGUE3_9` live stack) | **13/13 OK** | **0** | included below |
| `backend/tests/test_ci_zones.py` | 31 CI zone routing tests | **31/31 OK** | **0** | 15.42 s (97 combined) |
| `backend/tests/test_worker.py` | 61 worker tests on PG 18.3 (`vega_v2_ta_td_worker`) | **61/61 OK** | **0** | 33.80 s |
| `backend/tests/test_deploy_flow.py` (full suite) | 58 real Docker (Colima 29.2.1) + PG 18.3 (`vega_v2_td_deploy_flow`) full deploy flow scenarios | **58/58 OK** | **0** | 1372.63 s |
| `backend/tests/test_deploy_flow.py` (post-polish live/daemon/Wave2 re-run) | 7 targeted scenarios (`DeployFakesDaemonTest`, `test_GH348_live_blocking_migration_...`, `Wave2DeployPackageAndSsmTest`) on PG 18.3 (`vega_v2_td_deploy_flow_live`) | **7/7 OK** | **0** | 61.02 s |
| `node --test backend/api/test/live.test.mjs` | 6 Node Live Read API tests | **6/6 pass** | **0** | 0.08 s |
| `uvx cfn-lint` (`us-east-2` 8 templates + `us-east-1` 3 templates) | All 11 CloudFormation templates | **PASS (0 errors, 0 warnings)** | — | ~4 s |
| `bash -n infra/aws/deploy.sh` | Shell syntax validation | **PASS** | — | <0.1 s |
| `python3 -m py_compile` (all 13 modified `.py` files) | Bytecode syntax verification | **13/13 PASS** | — | <0.5 s |

**Total distinct automated checks executed**: **295/295 tests PASS (`0` failed, `0` skipped)** + `cfn-lint` (11/11 templates) + `bash -n` + `py_compile` (13/13).

---

## 5. Measured Local SSE & REST Latency Evidence

Artifact file: `docs/audits/2026-12-02/preuves/track-d-live-sse-hardening/latency.json` (synthetic local HTTP/1.1 wire + PG 18.3):

```json
{
  "rest_fast_goal_with_slow_sibling": {
    "description": "local synthetic REST round: fast match answers at once with a goal, sibling answers after 3.0 s",
    "fast_goal_committed_after_round_start_ms": 14.7,
    "slow_sibling_committed_after_round_start_ms": 3013.6,
    "slow_sibling_returned_after_round_start_ms": 3012.9
  },
  "stream_change_to_commit": {
    "description": "local SSE server write -> DynamoDB-compatible commit + broadcast, via main()",
    "max_ms": 3.41,
    "median_ms": 0.48,
    "min_ms": 0.41,
    "n": 21,
    "p95_ms": 1.15
  }
}
```

---

## 6. Exact Rerun Commands

```bash
# 1. PitchAPI Live SSE E2E (44 tests, disposable PG 18.3 DB)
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

# 5. Full Deploy Flow (58 tests, Colima Docker + disposable PG 18.3 DB)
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
    sys.exit(subprocess.run([sys.executable, "-m", "unittest", "-v", "backend/tests/test_deploy_flow.py"], env=env).returncode)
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
- **Strict Track D file ownership boundary**: Verified 0 edits outside `backend/vega/live/*`, `backend/vega/pitchapi.py`, `infra/aws/{live,alerts}.yaml`, `infra/aws/deploy{.sh,_components.py}`, `.github/workflows/deploy.yml`, `backend/README.md`, `backend/tests/test_{live*,alerts,deploy_flow}.py`, and `docs/audits/2026-12-02/preuves/track-d-live-sse-hardening/*`.
- **SQL migrations**: 0 (`backend/sql/*` untouched).
- **Frontend**: 0 (`dashboard/frontend/*` untouched; Stage 1C `P2-8` deferred pending mockup approval).
