# Evidence — GH #383 / VI-201 (Lot 1: Live Ingestor, Quota, Rollover, Alerts & Client Hardening)

- **Branch**: `fix/audit-live-hardening`
- **Issue**: `VegaInteligence/Vega-Sport#383` / Linear `VI-201`
- **Date**: 2026-12-04
- **Audit reference**: `vega-data-stack-audit-2026-12-04.md` (items `P1-1`..`P1-4`, `P2` live/client/alerts/route-family)
- **Failure-mode catalog**: `backend/vega/live/FAILURE_MODES.md` (`PL-55`..`PL-63`)

## Scope Delivered

- **P1-1 (Repo variables)**: Updated GitHub repository variables on `VegaInteligence/Vega-Sport` to match PitchAPI Pro contractual limits (`600 req/min` live, no daily allowance): `V2_LIVE_MAX_RPM=500`, `V2_LIVE_DAILY_BUDGET=0`.
- **PL-55 (P1-2)**: Resolved `core.competitions.tier IS NULL` in `_stream_comp_tier()` (`backend/vega/live/pitchapi_adapter.py`) via `vega.power.TIERS` / `vega.power.WOMEN` with zero `agg.*` SQL access (preserving `vega_collect` least privilege).
- **PL-56 (P1-3)**: Kept `Ingestor._leased_matches` as a `set` paired with `_leased_match_until` (`{match: until_ts}`), opportunistically pruning expired match leases in `_lease_match()` / `step()` and bounding `release_match_leases(max_wall_seconds=3.0)` inside `StopTimeout: 30`.
- **PL-57 (P1-4)**: Required `>= 60 s` future margin before preserving `prev_rollover_at` in `infra/aws/deploy.sh`, scheduled fresh `LiveRolloverAt` at `+120 s` (Pass 1 & Pass 2), and bumped `ROLLOVER_GRACE_DEFAULT = 240.0` in `backend/vega/live/ingestor.py`.
- **PL-58 (P2)**: Required `has_explicit_retry` before passing `rem_until_ts` on reset-less/Retry-After-less `429 DAILY_QUOTA_EXCEEDED`, keeping the `not acct_read_ok and not has_bounded_ru` fail-closed guard intact.
- **PL-59 (P2)**: Decoupled `post_lease_deadline` from expired pre-lease `lease_deadline` using monotonic `min(LEASE_RENEW_INTERVAL, max(0.0, rem_lease_s - 5.0))`.
- **PL-60 (P2)**: Added process-wide `_STDOUT_LOCK`-serialized `safe_log()` in `backend/vega/live/store.py` and wired every logger and stdout print across `ingestor.py` (`main()`, `Ingestor`, `ScheduleGuard`, `_emit_live_emf`), `broadcast.py` (`AppSyncPublisher`), and `pitchapi_adapter.py` (`__init__`, `set_context`).
- **PL-61 (P2)**: Fixed `_stop_streams()` to count only alive unresolved connecting/unacked handshake threads, eliminating false 10 s global embargoes from lingering already-open stream threads.
- **PL-62 (P2)**: Emitted explicit `outcome=ddb_unavailable_exhausted` on both 10-minute DynamoDB exhaustion exits and `outcome=rollover_lease_unresolved` on `_release_post_lease_abort()` failure, and added all 5 Track D critical outcomes to `LiveCriticalErrorsFilter` in `infra/aws/alerts.yaml` (493 chars, 1 regex block).
- **PL-63 (P2)**:
  - `PL-63a`: Tightened 429 stream-capacity regex in `backend/vega/pitchapi.py` (requires explicit capacity qualifier; distinguishes `"Concurrent stream rate limit exceeded"` from `"Upstream rate limit ..."` and bare `"Live stream rate limit exceeded"` / `"active stream"`).
  - `PL-63b` (`F15`): Aligned `backend/api/src/route-family.mjs` synthetic ID regex to `v\d{7,10}` matching `infra/aws/api.yaml` (`EdgeFamily`) and `backend/api/src/live.mjs`.
  - `PL-63c` (`#369`): Tracked `hadFailure` in `dashboard/frontend/src/services/live-client.js` (set only on socket `drop()` / `connect()` error, preserving `L5` pre-ACK `online` semantics) so `onReconnect()` fires on first `connection_ack` after offline-first-load or initial drop.

## Reproducible Verification Commands & Observed Results

### 1. Shell & CloudFormation lint

```bash
bash -n infra/aws/deploy.sh
python3 -c '
import sys, cfnlint.config
from cfnlint.runner import Runner
for f in ("infra/aws/alerts.yaml", "infra/aws/live.yaml", "infra/aws/api.yaml"):
    cfg = cfnlint.config.ConfigMixIn(["--template", f])
    matches = list(Runner(cfg).run())
    assert not matches, matches
print("cfnlint OK: 0 matches across alerts.yaml, live.yaml, api.yaml")
'
```

- **Result**: `bash -n` exit `0`; `cfnlint` `0` matches across `alerts.yaml`, `live.yaml`, `api.yaml`.

### 2. Node.js API & Live Client / Hook suites

```bash
node --test backend/api/test/edge-logs.test.mjs backend/api/test/live.test.mjs tests/live-client.test.mjs tests/use-live-match.test.mjs
```

- **Result**: **40/40 PASS** (`0` fail, `0` skipped, `2.26 s`).

### 3. PostgreSQL 18.3 Live Stream, Live Ingestor, Alerts, Deploy & CI Zones suites

```bash
VEGA_V2_LIVE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_td_lot1_final" \
CI=true PYTHONPATH="backend:backend/tests" python3 -m unittest -v \
  test_live_pitchapi_stream_e2e \
  test_live_pitchapi_e2e \
  test_live \
  test_alerts \
  test_deploy_state \
  test_deploy_grants \
  test_vague3_infra_optimisations \
  test_ci_zones
```

- **Result**: **315/315 PASS** (`0` fail, `0` skipped, `108.18 s`).

### 4. Independent Adversarial Audit

- **Round 1**: Identified `1 × P1` (`PL-60` lambda `print` bypass in `ingestor.py:main()`), `4 × P2` (`PL-62` silent `_release_post_lease_abort`, `PL-59` 5.0 s non-monotonic cliff, `PL-63a` missing `\b` / bare `"Live stream rate limit"`, `PL-57` `ROLLOVER_GRACE_DEFAULT` headroom + stale comment). All 5 fixed tests-first (RED -> GREEN).
- **Round 2**: **0 × P0, 0 × P1, 0 × P2** — **CLEAN / APPROVED**.
