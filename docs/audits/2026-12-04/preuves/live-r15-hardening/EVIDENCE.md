# Track 2 — PitchAPI Live SSE Track D Round 15 Final Hardening (`R15-P1-1..4` + `R15-P2-1..2`) — E2E Validation Evidence

- **Date**: 2026-12-04
- **Base commit**: `origin/main@e7a21aa43e884968bf8f8c2a6ff46bcd379b5be3`
- **Branch**: `fix/live-sse-r15-quota-rollover`
- **Scope**: Track D Round 15 Final Hardening — all **4 P1 quota/embargo fixes** (`R15-P1-1`..`R15-P1-4`) and **2 P2 rollover guard fixes** (`R15-P2-1`..`R15-P2-2`) across `backend/vega/live/` and `backend/tests/test_live_pitchapi_stream_e2e.py`.
- **Strict owned-file boundary**:
  - `backend/vega/live/FAILURE_MODES.md`
  - `backend/vega/live/store.py`
  - `backend/vega/live/pitchapi_adapter.py`
  - `backend/vega/live/ingestor.py`
  - `backend/tests/test_live_pitchapi_stream_e2e.py`
  - `docs/audits/2026-12-04/preuves/live-r15-hardening/EVIDENCE.md`
  - Zero edits to `dashboard/`, `infra/`, `backend/vega/panna/`, or `backend/sql/` (0 SQL migrations, 0 frontend changes).

---

## 1. Environment & Disposable Setup

- **PostgreSQL**: Local PostgreSQL **18.3** (`PostgreSQL 18.3 (Debian 18.3-1.pgdg13+1) on aarch64-unknown-linux-gnu`) at `postgresql://postgres:postgres@127.0.0.1:55483/postgres`.
- **Disposable DB hygiene**: Ran all database-backed tests against unique disposable DB `vega_v2_td_r15_live` (honoring `STREAM_DSN`'s `/vega_v2_td_` isolation prefix) and dropped it cleanly via `DROP DATABASE IF EXISTS vega_v2_td_r15_live WITH (FORCE)` post-run. Post-run query `SELECT datname FROM pg_database WHERE datname LIKE 'vega_v2%r15%'` returned `[]`.
- **Python runtime**: Python **3.14.6** (`pytest 8.4.1`, `psycopg`, `boto3`, `botocore`).
- **Docker / DynamoDB Local note**: `amazon/dynamodb-local:latest` (`3.3.2`) is cached under Colima (`DOCKER_HOST=unix:///Users/lemonnierhugo/.colima/default/docker.sock`) and booted cleanly in-memory, but `botocore` HTTP calls to `http://localhost:18543` are blocked by the sandbox's `HTTP_PROXY` (`403 Port 18543 not allowed for HTTP`) and `http://127.0.0.1:18543` is rejected by DynamoDB Local 3.3.2 (`400 Direct IP access is not allowed`). Per sandbox policy we did not bypass `HTTP_PROXY`; the temporary container was removed (`0` containers left running). All `DynamoStore` write expressions were verified both through strict conditional-expression simulators (`StrictR15Ddb` & `RolloverDdb`) and through a dedicated AWS DynamoDB expression grammar/placeholder/reserved-keyword validator (**22/22 expressions passed**, `0` reserved-word collisions, `0` unused or missing `:val`/`#name` placeholders, `0` overlapping `SET`/`REMOVE` paths, `100%` finite Decimal numbers).

---

## 2. Tests-First RED -> GREEN Progression

### Step 1: Failure-Mode Documentation First
Updated `PL-45` (`R15-P1-1..R15-P1-4`) and `PL-49` (`R15-P2-1..R15-P2-2`) in `backend/vega/live/FAILURE_MODES.md` before writing tests or production edits.

### Step 2: RED Verification (Before Implementation Edits)
Added 6 failing-first E2E tests covering both `MemoryStore` and `DynamoStore` in `backend/tests/test_live_pitchapi_stream_e2e.py` and ran them against unmodified `e7a21aa4`:

```bash
VEGA_V2_LIVE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_td_r15_live" \
  PYTHONPATH=backend:backend/tests \
  python3 -m pytest -v -k "test_R15_final_" backend/tests/test_live_pitchapi_stream_e2e.py
```

Observed **6/6 FAILED (RED)** in `3.19s`:
- `test_R15_final_P1_1_expired_reset_within_60s_tolerance_crosses_boundary`: **FAILED** (`MemoryStore` omitted `provider_window_floor=12:00:00Z`; `DynamoStore` dropped fresh `remaining=0` and kept `7000`).
- `test_R15_final_P1_2_sync_quota_headers_resolves_account_cap_before_day_row_write`: **FAILED** (uncapped delayed `11:59:59Z` HTTP 200 `rem=0` poisoned `quota#utc#2026-12-02` without `provider_remaining_until=13:00Z` and blocked cold restart at `13:00Z`).
- `test_R15_final_P1_3_throttled_day_row_write_honors_existing_provider_reset_at`: **FAILED** (throttled `record_provider_quota` fell back to UTC midnight instead of existing `12:05Z` / next-day `01:00Z` / skipping expired `12:05Z`).
- `test_R15_final_P1_4_pending_embargo_cap_retry_and_atomic_store_embargo_clamping`: **FAILED** (`_account_cap_for` ignored `_pending_embargo`, did not retry transient read errors, `record_provider_embargo` widened to midnight, `_flush_pending_embargo` did not return stored account doc or clamp `_daily_paused_until`).
- `test_R15_final_P2_1_wait_rollover_requires_confirmed_own_td_and_post_lease_fresh_recheck`: **FAILED** (signaled/leased with unconfirmed `own_td` and skipped fresh post-lease `guard` recheck after `store.lease()`).
- `test_R15_final_P2_2_wait_rollover_retries_transient_check_and_metadata_errors_until_deadline`: **FAILED** (`wait_rollover` aborted prematurely at tick 3 on `schedule_check_failed` instead of retrying within `lease_deadline`).

---

## 3. Summary of Implemented Fixes (`R15-P1-1..4` & `R15-P2-1..2`)

1. **`R15-P1-1` (`backend/vega/live/store.py`)**:
   - Updated `MemoryStore.record_provider_quota()` and `DynamoStore.record_provider_quota()` (both `remaining+reset_at` and reset-only branches, plus `_try_update_atomic_obs` `advancing_window` and same-window `Attempt 3`/`Attempt 4a`/`Attempt 2` guards) to treat an expired stored reset (`old_rst <= now_f` with incoming `rst_f > now_f`, or `old_rst < rst_f - 60.0`) as a boundary crossing even within the `60.0 s` tolerance — atomically writing `provider_window_floor = max(prev_floor, old_rst[, expired_rem_until])`, incoming `remaining`, `provider_reset_at = rst_f`, `provider_observed_at = now_f`, and clearing stale `provider_remaining_until` (and stale `provider_remaining` in reset-only).
2. **`R15-P1-2` (`backend/vega/live/pitchapi_adapter.py`)**:
   - In `_sync_quota_headers()`, when `remaining` is numeric and `<= self.quota_reserve`, resolved `acct_cap = self._account_cap_for(receipt.timestamp())` **before** calling `record_provider_quota(...)`. Returned `None` early if `acct_cap <= now.timestamp()` without writing an expired older zero; otherwise passed `eff_remaining_until = min(remaining_until, acct_cap)` (or `acct_cap` when `remaining_until` is unset) into `record_provider_quota(...)` and downstream embargo calculations.
3. **`R15-P1-3` (`backend/vega/live/pitchapi_adapter.py`)**:
   - In `_sync_quota_headers()` fallback when `recorded is None` and `reset_at is None`, extracted numeric `ex_rst > receipt.timestamp()` from `existing = get_state(f"quota#utc#{receipt_day}")` into `rec_rst` / `has_rec_rst` (combining via `min` with `eff_remaining_until` when present) so `eff_rec_deadline` honors exact known same-window resets (`< midnight`, `> midnight`, and skipping when already `<= now`).
4. **`R15-P1-4` (`backend/vega/live/pitchapi_adapter.py`, `backend/vega/live/store.py`)**:
   - **(i)** `_account_cap_for(receipt_ts)` checks queued `self._pending_embargo` (`observed_at > receipt_ts` and numeric `remaining_until`) and retries `get_quota_account()`/`get_state("quota#account")` once (2 attempts, `0.02 s` sleep), returning `min` of applicable caps. `_queue_pending_embargo()` also clamps older merged embargoes against a newer pending cap.
   - **(ii)** `MemoryStore.record_provider_embargo()` and `DynamoStore.record_provider_embargo()` atomically clamp `paused_until = min(paused_until, cur_ru)` (and `reset_at` if present) whenever `observed_at is not None` and `cur_obs > obs_f` with numeric `cur_ru = cur.get("provider_remaining_until")`; `DynamoStore`'s fallback `ConditionExpression` guards `provider_remaining_until = :cur_ru` when `cur_ru` exists or `attribute_not_exists(provider_remaining_until)` when absent.
   - **(iii)** `_flush_pending_embargo()` returns the stored account `dict` returned by `record_provider_embargo()` and clamps any newly widened local `self._daily_paused_until` against a strictly newer returned `provider_remaining_until`.
5. **`R15-P2-1` (`backend/vega/live/ingestor.py`)**:
   - In `main()` `wait_rollover`, when `guard` has a configured `schedule_name` and `last_observed_td_id`, required both confirmed `own_td` and `own_td == guard.last_observed_td_id` before signaling readiness or calling `store.lease()`. Immediately after `store.lease()` succeeds (`leased = True`), forced a fresh `guard` recheck (`guard._last_check = None`, `guard.check(_now())`, verifying `_last_check_fresh` and `own_td == obs_td`, bounded by `min(lease_deadline, now + LEASE_RENEW_INTERVAL)`) before clearing readiness or starting DB init; on confirmed mismatch/disable or unconfirmable deadline expiry, released `lease#ingestor`, set `leased = False`, and exited `0` (with 0 RDS connections).
6. **`R15-P2-2` (`backend/vega/live/ingestor.py`)**:
   - In `main()` `wait_rollover`, aborted immediately **only** on confirmed stop reasons (`task_def_changed`, `schedule_disabled`, `exposure_disabled`), while treating transient startup check/metadata errors (`schedule_check_failed`, `schedule_metadata_failed`) as retryable within `lease_deadline` (resetting `_last_check = None`, `_consecutive_errors = 0`, `_error_since = None`, `_metadata_errors = 0`, sleeping `rollover_poll_s` without signaling readiness or acquiring the lease until confirmed).

---

## 4. GREEN Verification Results

### 4.1 Full Live E2E Suites on PostgreSQL 18.3 (`0` skips, `0` failures)

Exact reproducible rerun command:
```bash
python3 - <<'PY'
import os, subprocess, sys, psycopg
admin = "postgresql://postgres:postgres@127.0.0.1:55483/postgres"
db = "vega_v2_td_r15_live"
with psycopg.connect(admin, autocommit=True) as c:
    c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
    c.execute(f"CREATE DATABASE {db}")
try:
    env = {
        **os.environ,
        "VEGA_V2_LIVE_TEST_DSN": f"postgresql://postgres:postgres@127.0.0.1:55483/{db}",
        "PYTHONPATH": "backend:backend/tests",
    }
    sys.exit(
        subprocess.run(
            [
                sys.executable, "-m", "pytest", "-v",
                "backend/tests/test_live.py",
                "backend/tests/test_live_pitchapi_e2e.py",
                "backend/tests/test_live_pitchapi_stream_e2e.py",
            ],
            env=env,
        ).returncode
    )
finally:
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
PY
```

| Suite | Scope | Passed | Skipped | Failed |
| --- | --- | ---: | ---: | ---: |
| `backend/tests/test_live.py` | Core live ingestor, store types, AppSync signing, expiry & discrepancies | **6 / 6** | 0 | 0 |
| `backend/tests/test_live_pitchapi_e2e.py` | PitchAPI Live Data pure & PG 18.3 E2E contracts (`PL-01..PL-36`) | **23 / 23** | 0 | 0 |
| `backend/tests/test_live_pitchapi_stream_e2e.py` | SSE wire, immediate application, Track D R1..R15 + 6 new R15 final hardening tests (`test_R15_final_*`) | **160 / 160** | 0 | 0 |
| **TOTAL** | **All live suites on PG 18.3 (`39.23 s`)** | **189 / 189** | **0** | **0** |

### 4.2 Focused Checks
- **New R15 tests (`-k test_R15_final_`)**: **6 / 6 PASSED** in `2.18 s` (both `MemoryStore` and `DynamoStore`).
- **Bytecode syntax (`python3 -m py_compile`)**: **PASS** on `store.py`, `pitchapi_adapter.py`, `ingestor.py`, `test_live_pitchapi_stream_e2e.py`.
- **DynamoDB Expression Grammar & Placeholder Validator**: **22 / 22** `DynamoStore` write expressions (`record_provider_quota`, `record_provider_embargo`, `signal_rollover_ready`, `lease`, `release_lease`, `clear_rollover_ready`) verified with `0` reserved-keyword collisions, exact 1-to-1 `:val`/`#name` placeholder binding, `0` overlapping `SET`/`REMOVE` paths, and `100%` finite Decimal numbers.
- **Residual limitation**: Live HTTP execution against `amazon/dynamodb-local:3.3.2` inside Colima could not connect from `botocore` due to sandbox `HTTP_PROXY` rejecting port `18543` (`403 Port 18543 not allowed for HTTP`); documented accurately without bypassing the proxy.
