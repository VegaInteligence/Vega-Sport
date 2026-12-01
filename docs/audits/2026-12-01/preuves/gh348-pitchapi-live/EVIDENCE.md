# E2E Verification Evidence — PitchAPI Live Data Integration (GH #348 / VI-191)

- **Date**: 2026-12-01
- **Branch**: `feat/pitchapi-live` (branched cleanly off `origin/main@d3ba9ea1`)
- **Workspace**: `/Users/lemonnierhugo/.gemini/antigravity/worktrees/d2e33795-d488-4492-b106-74247c758b94/swarm-live-builder-6a188ad3`
- **Failure Modes Documented First**: `backend/vega/live/FAILURE_MODES.md` (`PL-01..PL-30`)
- **Architecture Blueprint**: `/tmp/pitchapi_live_architecture.md` (Fable + Astra `gpt-6.2-astra` `max` reviewed)
- **Phase 1 Operational Selections**:
  - **Option A DB Connections**: `CONNECTION_LIMITS["collect"] = 10` (`backend/vega/migrate.py`) + `+4` on `DatabaseConnectionsAlarm` (`114/110/96/92`).
  - **Layer 1 Kill Switch / Rollout Self-Stop**: `scheduler:GetSchedule` every 30s (`IngestorRole` grant + `ScheduleGuard` in `ingestor.py`) + `wait_live_ingestor_stopped` (up to 45s) in `infra/aws/deploy.sh` (zero `deploy-roles.yaml` `DeployGrants` bump required).
  - **Stage 1A Shadow Mode Default**: `LiveProvider: ''`, `LiveExposure: 'off'`; zero edits under `dashboard/frontend/` (respecting `AGENTS.md` mockup gate for Stage 1C).

---

## 1. Environment & Inputs

- **PostgreSQL**: Local disposable PostgreSQL **18.3** (`18.3 (Debian 18.3-1.pgdg13+1)`) on `127.0.0.1:55483`
- **Python**: Python 3.14 (`/Library/Frameworks/Python.framework/Versions/3.14/bin/python3`) with `psycopg`, `boto3`, `urllib3`, `cfnlint`
- **Node.js**: `v26.4.0`
- **Docker**: Colima (`DOCKER_HOST=unix:///Users/lemonnierhugo/.colima/default/docker.sock`)
- **Frontend Diff Check**: `git diff --stat dashboard/frontend/` -> **empty (0 lines changed)**

---

## 2. Exact Reproducible Rerun Commands

```bash
# 1. Live E2E, legacy live, alerts, API capacity, cost caps, and infra optimisation suites (ZERO skips)
VEGA_V2_LIVE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_live_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest \
    backend/tests/test_live_pitchapi_e2e.py \
    backend/tests/test_live.py \
    backend/tests/test_alerts.py \
    backend/tests/test_api_capacity.py \
    backend/tests/test_cost_caps.py \
    backend/tests/test_vague3_infra_optimisations.py

# 2. Worker suite (including PL-19 DAILY_QUOTA_EXCEEDED & SUBSCRIPTION_SUSPENDED deferral, ZERO skips)
VEGA_V2_WORKER_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_worker_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest backend/tests/test_worker.py

# 3. Vague 2 worker optimisations suite (including VAGUE2-12 live settled/cache regression, ZERO skips)
VEGA_V2_AGG_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_agg_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest backend/tests/test_vague2_worker_optimisations.py

# 4. Account deploy contract suite (updated LIVE_BRANCH parameter overrides, ZERO skips)
PYTHONPATH=backend:backend/tests python3 -m unittest backend/tests/test_account_deploy.py

# 5. Deploy flow suite (VI-135 auto component selection, alerts-only flag preservation, GH #340, GH #157)
DOCKER_HOST="unix:///Users/lemonnierhugo/.colima/default/docker.sock" \
  VEGA_V2_DEPLOY_FLOW_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_deploy_flow_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest backend/tests/test_deploy_flow.py \
    -k VI135_j -k VI135_k -k GH340 -k GH157_a

# 6. Node API & live/forecast contract suites (ZERO skips)
node --test \
  backend/api/test/live.test.mjs \
  tests/live-client.test.mjs \
  tests/match-live-render.test.mjs \
  tests/forecasts.test.mjs

# 7. Additional Node API edge-TTL & optimisations suites (non-PG checks)
node --test backend/api/test/edge-ttl.test.mjs backend/api/test/optimisations.test.mjs

# 8. CloudFormation lint (both us-east-2 and us-east-1) + deploy.sh syntax check
python3 -c 'import sys, cfnlint.runner; sys.argv = ["cfn-lint", "--regions", "us-east-2", "--", "infra/aws/live.yaml", "infra/aws/alerts.yaml", "infra/aws/deploy-roles.yaml"]; sys.exit(cfnlint.runner.main())'
python3 -c 'import sys, cfnlint.runner; sys.argv = ["cfn-lint", "--regions", "us-east-1", "--", "infra/aws/alerts-edge.yaml"]; sys.exit(cfnlint.runner.main())'
bash -n infra/aws/deploy.sh
```

---

## 3. Observed Pass/Fail Results

| Suite / Check | Result | Skipped | Duration | Coverage |
|---|---:|---:|---:|---|
| `test_live_pitchapi_e2e.py` + `test_live.py` + `test_alerts.py` + `test_api_capacity.py` + `test_cost_caps.py` + `test_vague3_infra_optimisations.py` | **77 / 77 PASS** | 0 | 5.15s | `PL-01..PL-30`, CFN branches, alerts, dashboard, capacity |
| `test_worker.py` | **49 / 49 PASS** | 0 | 25.60s | `PL-19` worker quota/billing deferral + zero regressions |
| `test_vague2_worker_optimisations.py` | **18 / 18 PASS** | 0 | 6.50s | `VAGUE2-1..12` incl. live settled/cache duck-typing |
| `test_account_deploy.py` | **23 / 23 PASS** | 0 | 104.07s | `LIVE_BRANCH` 10-param deploy contract |
| `test_deploy_flow.py` (`VI135_j`, `VI135_k`, `GH340`, `GH157_a`) | **10 / 10 PASS** | 0 | 364.95s | `deploy_components.py` routing (`pitchapi.py`, `scope.py`), alerts-only preservation |
| Node (`live.test.mjs`, `live-client.test.mjs`, `match-live-render.test.mjs`, `forecasts.test.mjs`) | **28 / 28 PASS** | 0 | 0.24s | `PL-14`, `PL-16` 503 no-store, `PL-27` shadow gating, `PL-30` client/chart contract |
| Node (`edge-ttl.test.mjs`, `optimisations.test.mjs`) | **9 / 9 PASS** | 2* | 0.16s | Cache-Control headers & backward-compat `createLiveHandler` |
| `cfn-lint` (`live.yaml`, `alerts.yaml`, `deploy-roles.yaml`, `alerts-edge.yaml`) | **PASS (0 warnings/errors)** | 0 | ~4s | `us-east-2` & `us-east-1` CFN validation |
| `bash -n infra/aws/deploy.sh` + `wait_live_ingestor_stopped` harness | **PASS (`calls=3`)** | 0 | <1s | Shell syntax & polling until running `vega-v2-live` tasks clear |

*\*Two tests in `edge-ttl.test.mjs` / `optimisations.test.mjs` require `VEGA_V2_API_NODE_TEST_DSN` (unrelated to live.mjs).*

---

## 4. Key Runtime Traces & Empirical Proofs

### A. Discovery Query Plan (`EXPLAIN (ANALYZE, BUFFERS)` on PostgreSQL 18.3)
- Executed `backend/vega/live/pitchapi_adapter.py:DISCOVERY_SQL` on disposable migrated PG 18.3 (`vega_v2_live_test`):
  - Uses `provider_ids_current` index scan on `core.provider_ids` (`competition`/`match`/`team`), `match_watch_pending` + `match_watch_kickoff` bitmap index scans on `ops.match_watch`, `competition_seasons_cup_key_key` / `competition_seasons_id_season_id_key` on `core.competition_seasons`, and `teams_pkey` on `core.teams`.
  - Planning time: `2.923 ms`; Execution time: `0.175 ms`; `Buffers: shared hit=8`.
  - *(Pre-rollout Gate 3 still requires running `EXPLAIN (ANALYZE, BUFFERS)` on a production-scale snapshot before enabling `LiveProvider=pitchapi`.)*

### B. Raw Public Payload Neutrality (`PL-14`)
- Verified across BOTH `MemoryPublisher.sent` (AppSync WebSocket payload) AND live Node subprocess execution of `backend/api/src/live.mjs` (`GET /live/matches/m_live01` & `GET /live/config`):
  - Zero occurrences of `"provider"`, `provider_event_id`, `pa:`, `rating`, `pk_test_`, or `pitchapi`.
  - Shadow Mode (`exposure: "off"`) returns `{"enabled":false}` on `/live/config` and HTTP `404` on `/live/matches/m_live01` while DynamoDB and `ops.live_discrepancies` remain populated (`PL-27`).
  - Persistent concurrent write race (4 attempts) and cold-start `staging: true` both fail closed with HTTP `503`, `Cache-Control: no-store`, `Retry-After: 1` (`PL-16`).

### C. Red-to-Green Bugs Caught by Tests-First Execution
1. **Tier 2 multi-goal reconciliation (`PL-07`)**: When a striker's 1st goal shifted (`48' -> 45+3'`) in the same frame they scored a 2nd goal (`60'`), `len(cands) == 1` with `len(rev_cands) == 2` initially skipped the `<= 5m` strict-nearest-neighbor fallback. Fixed in `ingestor.py`; `seq 1` now updates in place to `45+3'` and `seq 3` records the `60'` goal with 0 false VAR cancellations.
2. **Mid-match core settlement forced-finish flag (`PL-26`)**: When `core.matches` reached `finished` before the live feed ever sent a natural final whistle, `_refresh_tracked()` closed the match without setting `forced_finish=True`, which would have recorded a false score discrepancy against the stale mid-match snapshot. Fixed in `ingestor.py` so `forced_finish=True` is set whenever core finishes a match whose live state never observed a whistle.
3. **Duck-typed custom adapters (`VAGUE2-12`)**: Added safe `getattr(...)` adapters in `ingestor.py` so minimal test adapters not subclassing `LiveAdapter` continue working seamlessly.

---

## 5. Remaining Pre-Rollout Gates (Explicitly Unverified Until Production Activation)

- **Gate 1 (Plan Tier & SSM KMS Probe)**: Run 1 authenticated probe with production `/vega/v2/pitchapi-key` (never printing the key) to confirm Free vs Pro/Data tier and AWS-managed vs CMK KMS encryption before setting `V2_LIVE_PROVIDER=pitchapi`.
- **Gate 2 (Stage 1A Shadow Mode Real Payloads)**: Capture real `/v1/matches/{id}/live` payloads in Shadow Mode (`LiveProvider=pitchapi`, `LiveExposure=off`) across regular, ET/PEN, VAR reversal, own goal, and scored/missed penalty matches before flipping `LiveExposure=public`.
- **Gate 3 (Production-Scale Query Plan)**: Run `EXPLAIN (ANALYZE, BUFFERS)` on `DISCOVERY_SQL` against a production-scale snapshot before activation.
- **Stage 1C Frontend Hardening**: Explicitly deferred to a separate PR requiring visual mockup approval per `AGENTS.md` (zero edits in `dashboard/frontend/`).
