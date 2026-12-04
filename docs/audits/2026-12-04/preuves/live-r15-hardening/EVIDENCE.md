# Track 2 — PitchAPI Live SSE Track D Round 15 Final Hardening (`R15-P1-1..4`, `R15-P2-1..2` & Round 2 Audit Remediation `P1-1..8`, `P2-A..C`) — E2E Validation Evidence

- **Date**: 2026-12-04
- **Base commit**: `origin/main@e7a21aa43e884968bf8f8c2a6ff46bcd379b5be3`
- **Branch**: `fix/live-sse-r15-quota-rollover`
- **Scope**: Track D Round 15 Final Hardening — Round 1 (**4 P1 + 2 P2**: `R15-P1-1..4`, `R15-P2-1..2`) and Round 2 audit remediation (`#409`: **8 P1 + 3 P2 + Docs**: `R15-R2-P1-1..8`, `R15-R2-P2-A..C`) across `backend/vega/live/` and `backend/tests/test_live_pitchapi_stream_e2e.py`.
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
- **Docker / DynamoDB Local note**: `amazon/dynamodb-local:latest` (`3.3.2`) is cached under Colima (`DOCKER_HOST=unix:///Users/lemonnierhugo/.colima/default/docker.sock`) and booted cleanly in-memory, but `botocore` HTTP calls to `http://localhost:18543` are blocked by the sandbox's `HTTP_PROXY` (`403 Port 18543 not allowed for HTTP`) and `http://127.0.0.1:18543` is rejected by DynamoDB Local 3.3.2 (`400 Direct IP access is not allowed`). Per sandbox policy we did not bypass `HTTP_PROXY`; the temporary container was removed (`0` containers left running). All `DynamoStore` write expressions were verified through strict conditional-expression simulators (`StrictR15Ddb` & `RolloverDdb`) and through the exact reproducible AWS DynamoDB expression grammar/placeholder/reserved-keyword validator in Section 4.2 (**35/35 expressions passed**).

---

## 2. Round 1 — Tests-First RED -> GREEN (`c40d5e5c`)

### 2.1 RED Verification (Before Round 1 Implementation)
Updated `PL-45` (`R15-P1-1..R15-P1-4`) and `PL-49` (`R15-P2-1..R15-P2-2`) in `backend/vega/live/FAILURE_MODES.md`, added 6 failing-first E2E tests (`test_R15_final_*`) covering both `MemoryStore` and `DynamoStore`, and ran against unmodified `e7a21aa4`:

```bash
VEGA_V2_LIVE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_td_r15_live" \
  PYTHONPATH=backend:backend/tests \
  python3 -m pytest -v -k "test_R15_final_" backend/tests/test_live_pitchapi_stream_e2e.py
```

Observed **6/6 FAILED (RED)** in `3.19s`.

### 2.2 Round 1 Implemented Fixes (`R15-P1-1..4` & `R15-P2-1..2`)
1. **`R15-P1-1` (`backend/vega/live/store.py`)**:
   - Updated `MemoryStore.record_provider_quota()` and `DynamoStore.record_provider_quota()` (both `remaining+reset_at` and reset-only branches, plus `_try_update_atomic_obs` `advancing_window` and same-window guards) to treat an expired stored reset (`old_rst <= now_f` with incoming `rst_f > now_f`, or `old_rst < rst_f - 60.0`) as a boundary crossing even within the `60.0 s` tolerance — atomically writing `provider_window_floor = max(prev_floor, old_rst[, expired_rem_until])`, `provider_reset_at = rst_f`, clearing stale `provider_remaining_until`, and in the `remaining+reset_at` branch setting `provider_remaining = rem_i` and `provider_observed_at = now_f` (while the **reset-only** branch clears stale `provider_remaining` and leaves `provider_observed_at` unchanged).
2. **`R15-P1-2` (`backend/vega/live/pitchapi_adapter.py`)**:
   - In `_sync_quota_headers()`, when `remaining` is numeric and `<= self.quota_reserve`, resolved `acct_cap` **before** calling `record_provider_quota(...)`; returned `None` early if `acct_cap <= now.timestamp()` without writing an expired older zero, else clamped `eff_remaining_until`.
3. **`R15-P1-3` (`backend/vega/live/pitchapi_adapter.py`)**:
   - In `_sync_quota_headers()` fallback when `recorded is None` and `reset_at is None`, extracted numeric `ex_rst > receipt.timestamp()` from `existing = get_state(f"quota#utc#{receipt_day}")` into `rec_rst` / `has_rec_rst` so `eff_rec_deadline` honors exact known same-window resets (`< midnight`, `> midnight`, and skipping when `<= now`).
4. **`R15-P1-4` (`backend/vega/live/pitchapi_adapter.py`, `backend/vega/live/store.py`)**:
   - **(i)** Included queued pending embargo caps (`observed_at > receipt_ts`) and a 2-attempt (`0.02 s` sleep) retry on `get_quota_account()`/`get_state("quota#account")`.
   - **(ii)** Atomically clamped `paused_until = min(paused_until, cur_ru)` (and `reset_at` if present) inside BOTH `MemoryStore.record_provider_embargo` and `DynamoStore.record_provider_embargo` when `cur_obs > obs_f` with numeric `cur_ru`, guarding `DynamoStore`'s fallback `ConditionExpression` on `provider_remaining_until = :cur_ru` / `attribute_not_exists(provider_remaining_until)`.
   - **(iii)** `_flush_pending_embargo()` returns the stored account doc and clamps any newly widened local `self._daily_paused_until` against a strictly newer returned `provider_remaining_until`.
5. **`R15-P2-1` (`backend/vega/live/ingestor.py`)**:
   - In `wait_rollover`, required both confirmed `own_td` and `own_td == guard.last_observed_td_id` before signaling readiness or calling `store.lease()`, and forced a fresh post-lease `guard` recheck (`guard._last_check = None`, `guard.check(_now())`) immediately after `store.lease()` succeeds before clearing readiness or starting DB init.
6. **`R15-P2-2` (`backend/vega/live/ingestor.py`)**:
   - Aborted immediately in `wait_rollover` **only** on confirmed stop reasons (`task_def_changed`, `schedule_disabled`, `exposure_disabled`), retrying transient startup errors (`schedule_check_failed`, `schedule_metadata_failed`) within `lease_deadline`.

Round 1 GREEN baseline: **189 / 189 PASSED** (`0` skips, `0` failures) in `39.23 s`.

---

## 3. Round 2 Audit Remediation — Tests-First RED -> GREEN (`#409`: 8 P1 + 3 P2 + Docs)

### 3.1 Failure Modes & RED Verification (Before Round 2 Implementation)
Updated `PL-45` (`R15-R2-P1-1..8`, `R15-R2-P2-A`) and `PL-49` (`R15-R2-P2-B..C`) in `backend/vega/live/FAILURE_MODES.md`, added 8 failing-first E2E tests (`test_R15_r2_*`) covering both `MemoryStore` and `DynamoStore`, and ran against unmodified `c40d5e5c`:

```bash
VEGA_V2_LIVE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_td_r15_live" \
  PYTHONPATH=backend:backend/tests \
  python3 -m pytest -v -k "test_R15_r2_" backend/tests/test_live_pitchapi_stream_e2e.py
```

Observed **8/8 FAILED (RED)** in `2.02s`:
- `test_R15_r2_P1_1_concurrent_boundary_crossing_retries_and_lowers_to_zero`: **FAILED** (Writer B dropped `remaining=0` and returned `8000` after concurrent Writer A crossed first).
- `test_R15_r2_P1_2_reset_seconds_zero_boundary_crossing_parity`: **FAILED** (`reset_seconds=0` at `rst_f == now_f > old_rst` failed to cross boundary / set floor).
- `test_R15_r2_P1_3_account_cap_never_widens_observation_midnight_deadline`: **FAILED** (later `02:00Z` account cap widened `23:29:59Z` observation's midnight deadline).
- `test_R15_r2_P1_4_failed_account_read_skips_uncapped_day_row_and_flush_reconciles`: **FAILED** (failed account read wrote uncapped `remaining=0` to day row and blocked cold restart at `13:00:01Z`).
- `test_R15_r2_P1_5_same_window_remaining_until_install_and_older_tighter_cap_preservation`: **FAILED** (equal-count `0 -> 0` dropped `remaining_until`; older `remaining=0` clobbered newer tighter cap).
- `test_R15_r2_P1_6_and_P1_7_throttled_fallback_preserves_remaining_until_and_later_day_healthy_supersession`: **FAILED** (throttled fallback dropped existing `provider_remaining_until`; `existing_rec_rst` defeated healthy later-day supersession).
- `test_R15_r2_P1_8_and_P2_A_ordered_pending_embargo_queue_and_equal_obs_parity`: **FAILED** (`_pending_embargo` single-dict merge overwrote older `observed_at` with newer `observed_at` while keeping midnight `paused_until`; `DynamoStore` equal-`observed_at` stripped existing cap).
- `test_R15_r2_P2_B_and_P2_C_post_lease_exception_expiry_and_claimed_handoff_extension`: **FAILED** (post-lease `guard.check()` exception leaked `lease#ingestor`; expired lease started DB init; claimed sentinel during transient guard failure exited early without extending deadline).

### 3.2 Round 2 Implemented Fixes (`R15-R2-P1-1..8` & `R15-R2-P2-A..C`)
1. **`R15-R2-P1-1` (`store.py`)**: Wrapped `DynamoStore.record_provider_quota` (`remaining+reset_at`, `remaining`-only, and `reset-only`) in a bounded 3-attempt retry loop on boundary-crossing `ConditionalCheckFailedException` so concurrent writers re-enter Attempt 1 and atomically lower `8000 -> 0` (and reset-only retries advance/clear cleanly).
2. **`R15-R2-P1-2` (`store.py`)**: Unified `old_rst <= now_f and rst_f >= now_f and rst_f > old_rst` (including `X-Quota-Reset: 0` where `rst_f == now_f`) as a boundary crossing across both `MemoryStore` and `DynamoStore` (`remaining+reset_at`, reset-only, `_try_update_atomic_obs`, and same-window guards).
3. **`R15-R2-P1-3` (`pitchapi_adapter.py`)**: Computed observation's own `obs_bound` first in `_sync_quota_headers()`, clamping `eff_remaining_until = acct_cap` **only** when `acct_cap < obs_bound`; guarded `embargo_rem_until` with `external_cap <= paused_until_ts`; and guarded `_reconcile_day_row_cap()` against `day_bound = min(cur_rst or day_midnight, cur_ru)` so a later account cap never widens an earlier day row's deadline.
4. **`R15-R2-P1-4` (`pitchapi_adapter.py`)**: Added `_account_cap_with_status(receipt_ts) -> (cap, read_ok)` (preserving `_account_cap_for()`). When `read_ok is False` and `remaining <= quota_reserve` without a bounded `eff_remaining_until`, skipped writing an uncapped exhausted zero onto the UTC day row (keeping local/account fail-closed embargo); added `_reconcile_day_row_cap()` on `_flush_pending_embargo()` whenever a strictly newer tighter cap is discovered.
5. **`R15-R2-P1-5` (`store.py`)**: Unified `provider_remaining_until` parity across `MemoryStore` and `DynamoStore`: equal-count (`provider_remaining == :rem`) same-window writes atomically install missing or tighten `provider_remaining_until`, and older observations (`cur_obs > now_f`) lowering `remaining` with `remaining_until` preserve `min(cur_ru, remaining_until)` guarded atomically on `provider_remaining_until = :cur_ru` / `attribute_not_exists(provider_remaining_until)`.
6. **`R15-R2-P1-6` (`pitchapi_adapter.py`)**: In `_sync_quota_headers()` `recorded is None` `existing` fallback, carried forward `existing_rec_rem_until` into `rec_rem_until` whenever same-window merge preserves it (`ex_newer_obs`, or active `ex_ru > receipt.timestamp()` with `ex_rem <= remaining`).
7. **`R15-R2-P1-7` (`pitchapi_adapter.py`)**: In `_sync_quota_headers()` cross-midnight `today_rec` supersession check, checked incoming `reset_at is None` (rather than `eff_reset_chk is None`) for healthy later-day supersession while keeping `eff_reset_chk` for floor and `t_rst > eff_reset_chk + 60.0`.
8. **`R15-R2-P1-8` (`pitchapi_adapter.py`)**: Replaced single-dict `_pending_embargo` with ordered per-observation queue `self._pending_embargoes` (preserving `_pending_embargo` property compatibility), merging only identical `observed_at` (clamping older/newer queued entries against caps without stamping newer `observed_at` onto older midnight `paused_until`) and replaying in order in `_flush_pending_embargo()`.
9. **`R15-R2-P2-A` (`store.py`)**: Changed `DynamoStore.record_provider_embargo` Attempt 1 to strict `provider_observed_at < :obs` and added a dedicated `float(cur_obs) == obs_f` parity branch matching `MemoryStore` (preserving existing cap when incoming is `None`, retaining `min` when both exist, advancing `paused_until` when higher).
10. **`R15-R2-P2-B` (`ingestor.py`)**: Tracked actual `granted_lease_until` across `store.lease()` and lost-ACK recovery; wrapped post-lease `guard.check()` in `try/finally` that releases `lease#ingestor` on unexpected exception or failed confirmation; resampled `stop_requested[0]` immediately after `guard.check()`; and rejected acceptance if `_now().timestamp() >= granted_lease_until`.
11. **`R15-R2-P2-C` (`ingestor.py`)**: Extracted `_maybe_extend_for_claim()` and routed `lease_deadline` in both transient-guard-error and unconfirmed-TD wait branches through conditional-clear / claimed-handoff extension instead of breaking directly to `force=True` cleanup while an incumbent handoff is in flight.

---

## 4. Final GREEN Verification Results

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
| `backend/tests/test_live_pitchapi_stream_e2e.py` | SSE wire, immediate application, Track D R1..R15 + 6 R15 final (`test_R15_final_*`) + 8 R15 Round 2 (`test_R15_r2_*`) | **168 / 168** | 0 | 0 |
| **TOTAL** | **All live suites on PG 18.3 (`50.12 s`)** | **197 / 197** | **0** | **0** |

### 4.2 Focused Checks & Reproducible DynamoDB Expression Validator Command
- **Round 2 targeted suite (`-k test_R15_r2_`)**: **8 / 8 PASSED** in `4.72 s` (both `MemoryStore` and `DynamoStore`).
- **Bytecode syntax (`python3 -m py_compile`)**: **PASS** on `store.py`, `pitchapi_adapter.py`, `ingestor.py`, `test_live_pitchapi_stream_e2e.py`.
- **Strict AWS DynamoDB Expression Grammar & Placeholder Validator**: **35 / 35 PASS** (`28` quota/embargo + `7` rollover/lease write expressions: `0` reserved-keyword collisions, balanced parentheses, `100%` finite Decimal numbers, exact 1-to-1 `:val`/`#name` binding, `0` overlapping `SET`/`REMOVE` attributes). Exact reproducible command:

```bash
PYTHONPATH=backend:backend/tests python3 - <<'PY'
import re
from decimal import Decimal
from vega.live.store import DynamoStore, INGESTOR
from test_live_pitchapi_stream_e2e import PitchApiLiveStreamE2ETest

RESERVED = {
    "ABORT","ABSOLUTE","ACTION","ADD","AFTER","AGENT","AGGREGATE","ALL","ALLOCATE","ALTER","ANALYZE","AND","ANY","ARCHIVE","ARE","ARRAY","AS","ASC","ASCII","ASENSITIVE","ASSERTION","ASYMMETRIC","AT","ATOMIC","ATTACH","ATTRIBUTE","AUTH","AUTHORIZATION","AUTHORIZE","AUTO","AVG",
    "BACK","BACKUP","BASE","BATCH","BEFORE","BEGIN","BETWEEN","BIGINT","BINARY","BIT","BLOB","BLOCK","BOOLEAN","BOTH","BREADTH","BUCKET","BULK","BY","BYTE",
    "CALL","CALLED","CALLING","CAPACITY","CASCADE","CASCADED","CASE","CAST","CATALOG","CHAR","CHARACTER","CHECK","CLASS","CLOB","CLOSE","CLUSTER","CLUSTERING","COALESCE","COLLATE","COLLATION","COLLECTION","COLUMN","COLUMNS","COMBINE","COMMENT","COMMIT","COMPACT","COMPILE","COMPRESS","CONDITION","CONFLICT","CONNECT","CONNECTION","CONSISTENCY","CONSISTENT","CONSTRAINT","CONSTRAINTS","CONSTRUCTOR","CONSUMED","CONTINUE","CONVERT","COPY","CORRESPONDING","COUNT","COUNTER","CREATE","CROSS","CUBE","CURRENT","CURSOR","CYCLE",
    "DATA","DATABASE","DATE","DATETIME","DAY","DEALLOCATE","DEC","DECIMAL","DECLARE","DEFAULT","DEFERRABLE","DEFERRED","DEFINE","DEFINED","DEFINITION","DELETE","DELIMITED","DEPTH","DEREF","DESC","DESCRIBE","DESCRIPTOR","DETACH","DETERMINISTIC","DIAGNOSTICS","DIRECTORIES","DISABLE","DISCONNECT","DISTINCT","DISTRIBUTE","DO","DOMAIN","DOUBLE","DROP","DUMP","DURATION","DYNAMIC",
    "EACH","ELEMENT","ELSE","ELSEIF","EMPTY","ENABLE","END","EQUAL","EQUALS","ERROR","ESCAPE","ESCAPED","EVAL","EVALUATE","EXCEEDED","EXCEPT","EXCEPTION","EXCEPTIONS","EXCLUSIVE","EXEC","EXECUTE","EXISTS","EXIT","EXPLAIN","EXPLODE","EXPORT","EXPRESSION","EXTENDED","EXTERNAL","EXTRACT",
    "FAIL","FALSE","FAMILY","FETCH","FIELDS","FILE","FILTER","FILTERING","FINAL","FINISH","FIRST","FIXED","FLATTERN","FLOAT","FOR","FORCE","FOREIGN","FORMAT","FORWARD","FOUND","FREE","FROM","FULL","FUNCTION","FUNCTIONS",
    "GENERAL","GENERATE","GET","GLOB","GLOBAL","GO","GOTO","GRANT","GREATER","GROUP","GROUPING","HANDLER","HASH","HAVE","HAVING","HEAP","HIDDEN","HOLD","HOUR","IDENTIFIED","IDENTITY","IF","IGNORE","IMMEDIATE","IMPORT","IN","INCLUDING","INCLUSIVE","INCREMENT","INDEX","INDEXED","INDEXES","INDICATOR","INFINITE","INITIALLY","INLINE","INNER","INNTER","INOUT","INPUT","INSENSITIVE","INSERT","INSTEAD","INT","INTEGER","INTERSECT","INTERVAL","INTO","INVALIDATE","IS","ISOLATION","ITEM","ITEMS","ITERATE",
    "JOIN","KEY","KEYS","LAG","LANGUAGE","LARGE","LAST","LATERAL","LEAD","LEADING","LEAVE","LEFT","LENGTH","LESS","LEVEL","LIKE","LIMIT","LIMITED","LINES","LIST","LOAD","LOCAL","LOCALTIME","LOCALTIMESTAMP","LOCATION","LOCATOR","LOCK","LOCKS","LOG","LOGED","LONG","LOOP","LOWER",
    "MAP","MATCH","MATERIALIZED","MAX","MAXLEN","MEMBER","MERGE","METHOD","METRICS","MIN","MINUS","MINUTE","MISSING","MOD","MODE","MODIFIES","MODIFY","MODULE","MONTH","MULTI",
    "NAME","NAMES","NATIONAL","NATURAL","NCHAR","NCLOB","NEW","NEXT","NO","NONE","NOT","NULL","NULLIF","NUMBER","NUMERIC",
    "OBJECT","OF","OFFLINE","OFFSET","OLD","ON","ONLINE","ONLY","OPAQUE","OPEN","OPERATOR","OPTION","OR","ORDER","ORDINALITY","OTHER","OTHERS","OUT","OUTER","OUTPUT","OVER","OVERLAPS","OVERRIDE","OWNER",
    "PAD","PARALLEL","PARAMETER","PARAMETERS","PARTIAL","PARTITION","PARTITIONED","PARTITIONS","PATH","PERCENT","PERCENTILE","PERMISSION","PERMISSIONS","PIPE","PIPELINED","PLAN","POOL","POSITION","PRECISION","PREPARE","PRESERVE","PRIMARY","PRIOR","PRIVATE","PRIVILEGES","PROCEDURE","PROCESSED","PROJECT","PROJECTION","PROPERTY","PROVISIONED","PUBLIC","PUT",
    "QUERY","QUIT","QUORUM","RAISE","RANDOM","RANGE","RANK","RAW","READ","READS","REAL","REBUILD","RECORD","RECURSIVE","REDUCE","REF","REFERENCE","REFERENCES","REFERENCING","REGEXP","REGION","REINDEX","RELATIVE","RELEASE","REMAINDER","RENAME","REPEAT","REPLACE","RESIGNAL","RESOLVE","RESOURCE","RESPONSE","RESTORE","RESTRICT","RESULT","RETURN","RETURNING","RETURNS","REVERSE","REVOKE","RIGHT","ROLE","ROLES","ROLLBACK","ROLLUP","ROUTINE","ROW","ROWS","RULE","RULES",
    "SAMPLE","SATISFIES","SAVE","SAVEPOINT","SCAN","SCHEMA","SCOPE","SCROLL","SEARCH","SECOND","SECTION","SEGMENT","SEGMENTS","SELECT","SELF","SEMI","SENSITIVE","SEPARATE","SEQUENCE","SERIALIZABLE","SESSION","SET","SETS","SHARD","SHARE","SHARED","SHORT","SHOW","SIGNAL","SIMILAR","SIZE","SKEWED","SMALLINT","SNAPSHOT","SOME","SOURCE","SPACE","SPACES","SPARSE","SPECIFIC","SPECIFICTYPE","SPLIT","SQL","SQLCODE","SQLERROR","SQLEXCEPTION","SQLSTATE","SQLWARNING","START","STATE","STATIC","STATUS","STORAGE","STORE","STORED","STREAM","STRING","STRUCT","STYLE","SUB","SUBMULTISET","SUBPARTITION","SUBSTRING","SUBTYPE","SUM","SUPER","SYMMETRIC","SYNONYM","SYSTEM",
    "TABLE","TABLESAMPLE","TEMP","TEMPORARY","TERMINATED","TEXT","THAN","THEN","THROUGHPUT","TIME","TIMESTAMP","TIMEZONE","TINYINT","TO","TOKEN","TOTAL","TOUCH","TRAILING","TRANSACTION","TRANSFORM","TRANSLATE","TRANSLATION","TREAT","TRIGGER","TRIM","TRUE","TRUNCATE","TTL","TUPLE","TYPE",
    "UNDER","UNDO","UNION","UNIQUE","UNIT","UNKNOWN","UNLOGGED","UNNEST","UNPROCESSED","UNSIGNED","UNTIL","UPDATE","UPPER","URL","USAGE","USE","USER","USERS","USING","UUID",
    "VACUUM","VALUE","VALUES","VARCHAR","VARIABLE","VARIANCE","VARINT","VARYING","VIEW","VIEWS","VIRTUAL","VOID",
    "WAIT","WHEN","WHENEVER","WHERE","WHILE","WINDOW","WITH","WITHIN","WITHOUT","WORK","WRAPPED","WRITE","YEAR","ZONE",
}

def validate_ddb_call(op, kw):
    vals, names = kw.get("ExpressionAttributeValues") or {}, kw.get("ExpressionAttributeNames") or {}
    used_vals, used_names = set(), set()
    for vk, vd in vals.items():
        assert re.fullmatch(r":[A-Za-z0-9_]+", vk) and isinstance(vd, dict) and len(vd) == 1
        if "N" in vd:
            assert Decimal(vd["N"]).is_finite()
    for nk, nv in names.items():
        assert re.fullmatch(r"#[A-Za-z0-9_]+", nk) and isinstance(nv, str) and nv
    cond = kw.get("ConditionExpression")
    if cond:
        depth = 0
        for ch in cond:
            depth += 1 if ch == "(" else (-1 if ch == ")" else 0)
            assert depth >= 0
        assert depth == 0
        used_vals.update(re.findall(r":[A-Za-z0-9_]+", cond))
        used_names.update(re.findall(r"#[A-Za-z0-9_]+", cond))
        for tok in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", re.sub(r"[:#][A-Za-z0-9_]+", " ", cond)):
            if tok not in ("AND", "OR", "NOT", "attribute_exists", "attribute_not_exists", "if_not_exists"):
                assert tok.upper() not in RESERVED, f"reserved {tok} in {cond}"
    upd = kw.get("UpdateExpression")
    if upd:
        used_vals.update(re.findall(r":[A-Za-z0-9_]+", upd))
        used_names.update(re.findall(r"#[A-Za-z0-9_]+", upd))
        set_attrs, rem_attrs = set(), set()
        m_set = re.search(r"\bSET\b(.*?)(?=\bREMOVE\b|\bADD\b|\bDELETE\b|$)", upd)
        if m_set:
            for part in re.split(r",\s*(?![^()]*\))", m_set.group(1).strip()):
                lhs, rhs = [p.strip() for p in part.split("=", 1)]
                attr = names.get(lhs, lhs)
                assert (lhs in names or lhs.upper() not in RESERVED) and attr not in set_attrs
                set_attrs.add(attr)
                for tok in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", re.sub(r"[:#][A-Za-z0-9_]+", " ", rhs)):
                    assert tok == "if_not_exists" or tok.upper() not in RESERVED
        m_rem = re.search(r"\bREMOVE\b(.*?)(?=\bSET\b|\bADD\b|\bDELETE\b|$)", upd)
        if m_rem:
            for part in [p.strip() for p in m_rem.group(1).split(",") if p.strip()]:
                attr = names.get(part, part)
                assert (part in names or part.upper() not in RESERVED) and attr not in rem_attrs
                rem_attrs.add(attr)
        assert not (set_attrs & rem_attrs)
    assert set(vals.keys()) == used_vals and set(names.keys()) == used_names

class ValidatingWrapper:
    def __init__(self, inner): self.inner, self.checked = inner, 0
    def get_item(self, **kw): return self.inner.get_item(**kw)
    def scan(self, **kw): return self.inner.scan(**kw)
    def put_item(self, **kw): validate_ddb_call("PutItem", kw); self.checked += 1; return self.inner.put_item(**kw)
    def update_item(self, **kw): validate_ddb_call("UpdateItem", kw); self.checked += 1; return self.inner.update_item(**kw)
    def delete_item(self, **kw): validate_ddb_call("DeleteItem", kw); self.checked += 1; return self.inner.delete_item(**kw)

qw = ValidatingWrapper(PitchApiLiveStreamE2ETest._make_r15_quota_ddb())
ds = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=qw)
ds.record_provider_quota("2026-12-02", remaining=7000, reset_at=1000.0, limit=10000, now=999.0, remaining_until=1015.0)
ds.record_provider_quota("2026-12-02", remaining=0, reset_at=1032.0, limit=10000, now=1002.0)
ds.record_provider_quota("2026-12-02", remaining=8000, reset_at=1032.0, limit=10000, now=1032.0)
ds.record_provider_quota("2026-12-02", remaining=None, reset_at=1060.0, limit=10000, now=1060.0)
ds.record_provider_quota("2026-12-03", remaining=0, reset_at=None, limit=10000, now=2000.0)
ds.record_provider_quota("2026-12-03", remaining=0, reset_at=None, limit=10000, now=2001.0, remaining_until=5000.0)
ds.record_provider_quota("2026-12-03", remaining=0, reset_at=None, limit=10000, now=2002.0, remaining_until=4000.0)
ds.record_provider_quota("2026-12-04", remaining=500, reset_at=None, limit=10000, now=3010.0, remaining_until=6000.0)
ds.record_provider_quota("2026-12-04", remaining=0, reset_at=None, limit=10000, now=3005.0, remaining_until=7000.0)
ds.record_provider_quota("2026-12-04", remaining=0, reset_at=None, limit=10000, now=3004.0, remaining_until=5500.0)
ds.record_provider_quota("2026-12-05", remaining=500, reset_at=None, limit=10000, now=3010.0)
ds.record_provider_quota("2026-12-05", remaining=0, reset_at=None, limit=10000, now=3005.0, remaining_until=7000.0)
ds.record_provider_embargo(5000.0, remaining=0, reset_at=5000.0, now=3000.0, observed_at=3000.0, remaining_until=5000.0)
ds.record_provider_embargo(5500.0, remaining=0, reset_at=5500.0, now=3001.0, observed_at=3000.0, remaining_until=None)
ds.record_provider_embargo(5200.0, remaining=0, reset_at=5200.0, now=3002.0, observed_at=3000.0, remaining_until=4800.0)
ds.record_provider_embargo(9000.0, remaining=0, reset_at=9000.0, now=3003.0, observed_at=2999.0, remaining_until=None)

rw = ValidatingWrapper(PitchApiLiveStreamE2ETest._make_r15_rollover_ddb())
ds_r = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=rw)
assert ds_r.signal_rollover_ready("w1", now=100.0, expires_at=160.0, valid_until=150.0, task_def="td:11")
assert ds_r.claim_rollover_handoff("w1", "inc", now=101.0, expected_task_def="td:11")
assert ds_r.refresh_rollover_claim("w1", "inc", now=102.0, expires_at=200.0, valid_until=190.0)
assert ds_r.lease(INGESTOR, "w1", 160.0, 103.0)
assert ds_r.release_lease(INGESTOR, "w1", now=104.0)
assert ds_r.clear_rollover_ready("w1", force=True)
print(f"STRICT_DDB_EXPR_VALIDATOR_OK quota_calls={qw.checked} rollover_calls={rw.checked} total={qw.checked + rw.checked}")
PY
```

- **Residual limitation**: Live HTTP execution against `amazon/dynamodb-local:3.3.2` inside Colima could not connect from `botocore` due to sandbox `HTTP_PROXY` rejecting port `18543` (`403 Port 18543 not allowed for HTTP`); documented accurately without bypassing the proxy.
