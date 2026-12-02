# Track B Verification Evidence — PannaData Integrity & Phase 3 Cleanup (`PN-73`..`PN-83`)

- **Branch:** `fix/panna-data-integrity-and-phase3`
- **Base:** `origin/main@eabf75917ca5d77aceeb52d9caaab25c38193594` (includes Track C `PR #361 @ 72a63d97` and Track A `PR #362 @ eabf7591`)
- **Date:** `2026-12-02`
- **SQL Migrations Added:** `0` (strictly zero schema migrations)
- **Database Environment:** Disposable local PostgreSQL 18.3 (`postgresql://postgres@127.0.0.1:55483/vega_v2_tb_*`, dropped in `finally:`; production RDS untouched)
- **Runtimes:** Python `3.14` (`/Library/Frameworks/Python.framework/Versions/3.14/bin/python3` with `psycopg` + `pyarrow`), Node `v26.4.0`

---

## 1. Scope & File Ownership Summary

All 11 Track B items from `phase3_and_track3_design.md` (`OP-02`..`OP-05`, `P1-11` + `F06`/`F07`/`F17`, and Residuals `#1`..`#6`) are implemented strictly inside the Track B file boundary (plus CLI mode wiring into `backend/vega/panna/__main__.py` after Track C merged to `origin/main@72a63d97`):

| Item | Failure Mode | Files Modified |
| :--- | :--- | :--- |
| `OP-02` + `F17` | `PN-79` | `backend/vega/panna/catalog.py`, `backend/vega/panna/ingest.py`, `backend/vega/panna/ownership.py`, `backend/vega/xg.py` |
| `OP-03` | `PN-80` | `backend/vega/panna/ingest.py`, `backend/vega/panna/ownership.py`, `backend/vega/xg.py`, `backend/api/src/routes/match-details.mjs` |
| `OP-04` | `PN-81` | `backend/vega/panna/reconcile.py`, `backend/vega/store.py`, `backend/vega/panna/ingest.py` |
| `OP-05` | `PN-82` | `backend/vega/panna/ingest.py`, `backend/vega/panna/reconcile.py` |
| `P1-11` (`F06`/`F07`/`F17`) | `PN-83` | `backend/vega/panna/sync.py`, `backend/vega/panna/ownership.py`, `backend/vega/panna/reconcile.py`, `backend/vega/store.py`, `backend/vega/panna/ingest.py` |
| Residual `#1` | `PN-73` | `backend/vega/panna/catalog.py`, `backend/vega/sources/identity.py`, `backend/vega/sources/uefa.py`, `backend/vega/panna/reconcile.py` |
| Residual `#2` + `P1-10` | `PN-74` | `backend/vega/panna/ownership.py` |
| Residual `#3` (3A + 3B) | `PN-75` | `backend/vega/panna/ownership.py` |
| Residual `#4` | `PN-76` | `backend/vega/panna/ownership.py`, `backend/vega/panna/reconcile.py`, `backend/vega/panna/ingest.py` |
| Residual `#5` | `PN-77` | `backend/vega/panna/reconcile.py`, `backend/vega/sources/identity.py`, `backend/vega/sources/uefa.py` |
| Residual `#6` | `PN-78` | `backend/vega/forecast.py`, `backend/vega/panna/reconcile.py` |
| CLI & CI & Docs & Tests | `PN-73`..`PN-83` | `backend/vega/panna/__main__.py`, `backend/vega/panna/FAILURE_MODES.md`, `.github/workflows/ci.yml`, `backend/tests/test_panna_phase3_and_track3_e2e.py`, `backend/api/test/shots-etag.test.mjs` |

---

## 2. Tests-First RED-Before-Implementation Verification (`AGENTS.md`)

Per `AGENTS.md` testing discipline:
1. `PN-73`..`PN-83` failure modes, edge cases, and expected outcomes were documented FIRST in `backend/vega/panna/FAILURE_MODES.md` (Section 15).
2. All 9 PG 18.3 E2E tests (`backend/tests/test_panna_phase3_and_track3_e2e.py`) and the Node `/shots` ETag test (`backend/api/test/shots-etag.test.mjs`) were written BEFORE implementing production code and verified **RED** on disposable local PG 18.3 databases:
   - `backend/api/test/shots-etag.test.mjs` on `vega_v2_tb_red_node`: **RED** (`1 fail, 0 pass, 0 skipped` — `AssertionError: expected match-shots-v2 ETag, got W/"match-v1-..."`).
   - `backend/tests/test_panna_phase3_and_track3_e2e.py` on `vega_v2_tb_red_py3`: **RED** (`9/9 failed/errored, 0 pass, 0 skipped` on missing Track B behaviors/entrypoints).

---

## 3. Exact Rerun Commands

### A. Python PG 18.3 Track B Phase 3 + Reep + Phase 2 Suites (Zero Skips)

```bash
/Library/Frameworks/Python.framework/Versions/3.14/bin/python3 - <<'PY'
import os, subprocess, sys, psycopg

adm = "postgresql://postgres@127.0.0.1:55483/postgres"
py = sys.executable

def run_suite(name, modules):
    db = f"vega_v2_tb_{name}"
    with psycopg.connect(adm, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{db}"')
    try:
        env = dict(os.environ)
        env["VEGA_V2_PANNADATA_E2E_DSN"] = f"postgresql://postgres@127.0.0.1:55483/{db}"
        env["PYTHONPATH"] = "backend:backend/tests"
        rc = subprocess.run([py, "-m", "unittest", "-v", *modules], env=env).returncode
        if rc != 0:
            sys.exit(rc)
    finally:
        with psycopg.connect(adm, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')

run_suite("p3", ["test_panna_phase3_and_track3_e2e"])
run_suite("reep", ["test_reep_bridge_e2e"])
run_suite("p2bc_native", ["test_panna_phase2c_e2e", "test_panna_phase2b_e2e", "test_pannadata_native_e2e"])
run_suite("p2r2", ["test_panna_phase2_ownership_r2_e2e", "test_panna_phase2_reconcile_r2_e2e"])
PY
```

### B. Core Python Regression Suites (`xg`, `forecast`, `identity`, `store`, `ci_zones`)

```bash
VEGA_V2_SOURCES_TEST_DSN=postgresql://postgres@127.0.0.1:55483/vega_v2_sources_test \
VEGA_V2_IDENTITY_TEST_DSN=postgresql://postgres@127.0.0.1:55483/vega_v2_identity_test \
VEGA_V2_STORE_TEST_DSN=postgresql://postgres@127.0.0.1:55483/vega_v2_store_test \
PYTHONPATH=backend:backend/tests \
/Library/Frameworks/Python.framework/Versions/3.14/bin/python3 -m unittest -v \
  test_xg test_forecast test_source_identity test_identity_corrections test_store test_ci_zones
```

### C. Node Read API Suites (`shots-etag`, `match-families`, `data-versions`, `versioned-reads`)

```bash
PATH="/Library/Frameworks/Python.framework/Versions/3.14/bin:$PATH" \
VEGA_V2_API_NODE_TEST_DSN=postgresql://postgres@127.0.0.1:55483/vega_v2_api_node_test \
VEGA_V2_SHOTS_ETAG_TEST_DSN=postgresql://postgres@127.0.0.1:55483/vega_v2_tb_shots_node \
node --test --test-concurrency=1 \
  backend/api/test/shots-etag.test.mjs \
  backend/api/test/match-families.test.mjs \
  backend/api/test/data-versions.test.mjs \
  backend/api/test/versioned-reads.test.mjs
```

---

## 4. Actual Verification Results (`276 / 276` PASS, `0` Failures, `0` Errors, `0` Skips)

| Suite | Expected | Actual | Duration | Skipped |
| :--- | :--- | :--- | ---: | ---: |
| `test_panna_phase3_and_track3_e2e` (`PN-73`..`PN-83`, real `ops.reep_links` `F07`, CLI dry-run) | `9/9 OK` | **`9/9 OK`** | `45.44s` | `0` |
| `test_reep_bridge_e2e` (Track C Reep v1 compatibility post-rebase) | `30/30 OK` | **`30/30 OK`** | `12.34s` | `0` |
| `test_panna_phase2_ownership_r2_e2e` + `test_panna_phase2_reconcile_r2_e2e` | `42/42 OK` | **`42/42 OK`** | `371.42s` | `0` |
| `test_panna_phase2c_e2e` + `test_panna_phase2b_e2e` + `test_pannadata_native_e2e` | `32/32 OK` | **`32/32 OK`** | `171.24s` | `0` |
| `test_xg` + `test_forecast` + `test_source_identity` + `test_identity_corrections` + `test_store` + `test_ci_zones` | `121/121 OK` | **`121/121 OK`** | `28.52s` | `0` |
| Node API (`shots-etag`, `match-families`, `data-versions`, `versioned-reads`, incl. `GH137A-n` closure & trigger audit) | `42/42 pass` | **`42/42 pass`** | `16.37s` | `0` |
| **Total** | **`276/276`** | **`276/276 OK`** | — | **`0`** |

---

## 5. Key Safety & Zero-FP Invariants Verified

1. **`OP-02` (`PN-79`) Idempotency:** `repair_shot_coords` streams authoritative raw `[0..100]` `opta_shot_events.parquet`, joins `core.shots` on `(season_id, match_id, provider_shot_key)`, skips PitchAPI shots, updates ONLY rows where scaled values `IS DISTINCT FROM` stored values, and was verified 100% idempotent on repeat run (`rows_updated=0`, `matches_updated=0`, bit-identical coordinates, `revision` unchanged).
2. **`OP-03` (`PN-80`) `/shots` Cache & `agg.shot_xg` Coherency:** `SHOTS_SPEC` (`family: "match-shots"`) passes full `data-versions.test.mjs` (`GH137A-n` PostgreSQL read-table closure & trigger audit) AND `shots-etag.test.mjs` (ETag changes immediately on `agg.shot_xg` mutation without a `core.matches.revision` bump); `load_shot_events` / `repair_shot_coords` / Pass 1 Case 3 bump `revision`, queue `ops.dirty_scopes`, and purge stale `agg.shot_xg` in PK-ordered chunks.
3. **`OP-04` (`PN-81`) Lifecycle vs Authority:** Dual unplayed matches keep `source='pitchapi'` without `prov('summary')='opta'`; already-linked Opta fixtures advance `not_started -> in_play -> finished` with live & final score progression and post-ET `home_score_90/away_score_90` preservation while keeping finished Opta scores immutable (`PN-06`), `PN-44` first-time linking date preserved, and `PN-56j` postponed rewind guard intact.
4. **`PN-75` Residual #3B (0.000% FP):** `purge_phantom_pms` streams raw `opta_player_stats.parquet` (`minsPlayed`), preserves 100% of real played matches (`minsPlayed > 0`, healing `old.minutes_played`), fails closed with `PHANTOM_PMS_HAS_ACTIONS` when actions/events/shots exist, and `_move_match_scoped_player_facts` never migrates stat tables onto unused bench subs (`kh_mins == 0`).
5. **`PN-76` Residual #4 (0.00% FP):** Pass 2 sub-contamination enforces all 6 guards (verified: purges `Ozobic` on bench-covered Opta matches, preserves `Ozobic` on `PN-56o` starters-only match); non-abbreviated `bio_disp` (`Al Musrati`, `Beni Mukendi`) works while abbreviated `'M. Sangaré'` stays strictly blocked; Pass 2 wrong-TM override emits `WRONG_CONTAM_TM_REVIEW`; Pass 3 merges `Matías Moreno` and `Tchanturishvili` (detaching wrong TM with `PASS3_WRONG_TM_DETACHED`).
6. **`PN-77` & `PN-78` Residuals #5 & #6:** PK-ordered chunked deadlock-retryable `purge_merged_team_agg()` purges all 5 `agg.*` team tables and rebuilds survivor standings (`api.standings` gap = 0); `purge_orphan_match_forecasts()` and `forecast.refresh()` reap cross-season orphan `agg.match_forecasts` + dead `agg.forecast_models` while preserving live forecasts and `agg.match_forecast_log`.
7. **Database Hygiene:** Post-run check on `127.0.0.1:55483`:
   ```
   SELECT datname FROM pg_database WHERE datname LIKE 'vega_v2_tb_%' -> []
   ```
