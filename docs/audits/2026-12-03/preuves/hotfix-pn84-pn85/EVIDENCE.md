# Evidence — Production Hotfix `PN-84` & `PN-85` (`fix/panna-openplay-situation-and-players-deadlock`)

- **Date**: 2026-12-03
- **Base commit**: `origin/main@aaa20bb0b1cb1a788b4a02bec812513c64d418c5`
- **Branch**: `fix/panna-openplay-situation-and-players-deadlock`
- **Database engine**: Local PostgreSQL **18.3** (`18.3 (Debian 18.3-1.pgdg13+1) on aarch64-unknown-linux-gnu`) at `127.0.0.1:55483`
- **Python runtime**: Python **3.14.6** (`psycopg`, `pyarrow`)
- **Disposable DB hygiene**: Every suite created its own isolated `vega_v2_hf_*` database and dropped it via `DROP DATABASE IF EXISTS ... WITH (FORCE)` in `finally:`. Post-run check confirmed `0` leftover `vega_v2_hf_*` databases. Zero touches to prod RDS.
- **Scope compliance**: Zero SQL migrations, zero edits to `dashboard/frontend/`, zero edits to `infra/aws/*`, zero edits to `backend/vega/live/*`.

---

## 1. Root Cause Summary & Production Evidence

### `PN-84` — `"pen" in "openplay"` Shot Situation Misclassification + `--mode repair-shot-situations`

- **Production symptoms (`prod_final_verification.json`)**:
  - `core.shots` Opta distribution (`1,830,958` rows): `penalty=1,364,315`, `from_corner=289,275`, `set_piece=177,368`, **`regular_play=0`**.
  - Sample shot `2492350709` (`x=77.07 m`, `y=45.016 m`, Opta xG `0.012`) was stored as `situation='penalty'` and scored by `agg.shot_xg` at `0.7788121` (penalty rate).
- **Upstream Parquet audit (`opta-latest/opta_shot_events.parquet`, 3,606,436 rows)**:
  - Exact distinct `situation` values: `OpenPlay` (`2,604,480`), `Corner` (`530,360`), `SetPiece` (`415,430`), `Penalty` (`56,166`).
  - Exact distinct `opta_events.parquet` `event_type` values: `substitution`, `yellow_card`, `goal`, `red_card`, `second_yellow`, `sub_off`, `sub_on`, `card`.
- **Root cause**: `backend/vega/panna/ingest.py:_map_situation` checked `if "pen" in s:` before handling `"openplay"`, so `"pen" in "openplay"` evaluated `True` for 100% of Opta open-play shots (affecting both `ingest.py:load_shot_events` and `ownership.py:_scan_opta_shots_for_omids`). `ingest.py:_map_event_type` also had an unguarded `"pen" in s and "goal" in s` check.
- **Fix**:
  - Updated `ingest.py:_map_situation` to handle `"openplay"` / `"regularplay"` / `"regular"` / `"open"` -> `"regular_play"` BEFORE penalty checks, match penalty strictly via `"penalty" in s or s == "pen"`, map `"individual"` -> `"individual_play"`, map `"owngoal"` -> `None`, and preserve `"from_corner"`, `"fast_break"`, `"throw_in_set_piece"`, `"free_kick"`, `"set_piece"` verified against `core.shot_situation` and `backend/vega/xg.py`.
  - Hardened `ingest.py:_map_event_type` to match `"penalty"` or non-alpha-bounded `"pen"`.
  - Added fast, idempotent `ingest.py:repair_shot_situations()` wired to CLI `--mode repair-shot-situations` in `backend/vega/panna/__main__.py` (`--dry-run`, `--scratch`, `--opta-shot-events`, `--calc-database-url` / `V2_CALC_DATABASE_URL`, `_has_agg_delete_privilege` preflight). Reuses `repair_shot_coords`'s PyArrow streaming scan (`columns=["match_id", "event_id", "situation"]`), current/retired key resolution (`CONFLICTING_RETIRED_SHOT_SITUATION` review on conflicts), `provider_shot_key ~ '^[0-9]+$'` guard (zero touch on PitchAPI `^s_` shots), `IS DISTINCT FROM` guard (100% idempotent), `core.matches.revision` bump + `ops.dirty_scopes` queue + `ops.resource_versions` bump + PK-ordered chunked `_drain_shots_agg_pending`.

### `PN-85` — Reproducible `core.players` `DeadlockDetected` (`40P01`) vs `vega-v2-worker` Transfermarkt

- **Production symptoms (`prod_final_sync.json` & `prod_final_sync_retry_players.json`)**:
  - `opta_players.parquet` failed 2/2 times (`11:58:21Z`, `13:50:28Z`), `opta_lineups.parquet` (`12:00:58Z`), and `opta_player_stats.parquet` (`12:20:14Z`) all failed with `DEADLOCKDETECTED`: `Process ... waits for ShareLock on transaction ...; blocked by process ... CONTEXT: while locking tuple (...) in relation "players"`.
- **Root cause** (reproduced character-for-character on live PG 18.3 in RED run):
  1. `_enrich_player_bio` (`reconcile.py:2955`) and `claim_reep_link` (`reep.py:2570`) acquired **`FOR UPDATE`** instead of **`FOR NO KEY UPDATE`**, colliding directly with PostgreSQL FK RI trigger `SELECT 1 FROM ONLY "core"."players" x WHERE "id" = $1 FOR KEY SHARE OF x` executed by `transfermarkt.py` (`BATCH=100` `write_profile` / `write_search` inserting `core.player_contracts`) and PitchAPI child inserts.
  2. `load_players_bio` held ONE monolithic ~60–72s transaction locking every already-linked player row (even 99.9% unchanged rows!) in arbitrary Parquet order; `reconcile_players_for_appearances` locked `all_pids` in random Python `set` order, Stage 0 Reep proposals by `opid` string instead of `vega_pid`, and confirmed `new_links` in arbitrary `RETURNING` order.
  3. `transfermarkt.py` (`write_profile`, `write_search`) and `player_fact_snapshot.py` updated/locked multi-player batches without ascending `core.players.id` order.
  4. Contending write units in `ingest.py` / `reconcile.py` had no bounded retry on `(DeadlockDetected, SerializationFailure)`.
- **Fix**:
  1. Switched `_enrich_player_bio` (`reconcile.py`) and `claim_reep_link` (`reep.py` player/team) from `FOR UPDATE` to **`FOR NO KEY UPDATE`**.
  2. Added `_player_bio_needs_core_update` / `_player_bio_needs_any_db_work` / `_lock_players_for_bio_enrichment` to skip locking unchanged `core.players` rows and batch-lock ONLY rows needing mutation in a single ascending-PK `ORDER BY id FOR NO KEY UPDATE` query.
  3. Enforced ascending `core.players.id` lock order across `reconcile_players_from_bios`, `reconcile_players_from_bios_chunked` (500-row chunks), `reconcile_players_for_appearances` (already-linked, Stage 0 Reep, confirmed `new_links`, orphan cleanup), `transfermarkt.py` (`write_profile`, `write_search`), and `player_fact_snapshot.py`.
  4. Added bounded jittered-backoff `_run_tx_with_retry` (6 attempts on `(psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure)`) with fresh per-attempt transaction/savepoint rollback, strict post-commit accumulator/cache updates (preventing lost chunks or double-counted `team_match_stats`), and immediate propagation of non-retryable errors.

---

## 2. Tests-First RED -> GREEN Progression

### RED Verification (before implementation edits)

Executed `test_panna_hotfix_pn84_pn85_e2e` on disposable PG 18.3 DB `vega_v2_hf_red` (dropped in `finally:`):
- `test_pn84_map_situation_all_opta_strings_and_xg_scoring`: **FAIL** (`AssertionError: 'penalty' != 'regular_play' : _map_situation('OpenPlay') returned 'penalty', expected 'regular_play'`).
- `test_pn84_repair_shot_situations_cli_dryrun_live_retired_and_idempotent`: **ERROR** (`argparse.ArgumentError: argument --mode: invalid choice: 'repair-shot-situations'`).
- `test_pn85_panna_bio_vs_transfermarkt_no_deadlock_and_ascending_lock_order`: **FAIL** with authentic PG 18.3 server deadlock:
  `DeadlockDetected: Process 90902 waits for ShareLock on transaction 1692291; blocked by process 90903 ... CONTEXT: while locking tuple (0,6) in relation "players" SQL statement "SELECT 1 FROM ONLY "core"."players" x WHERE "id" OPERATOR(pg_catalog.=) $1 FOR KEY SHARE OF x"`.
- `test_pn85_live_deadlock_retry_and_savepoint_rollback_hygiene`: **FAIL** (`AttributeError: module 'vega.panna.reconcile' has no attribute '_run_tx_with_retry'`).
- **RED summary**: `Ran 4 tests in 28.737s — FAILED (failures=3, errors=1)`.

### GREEN Verification (all 7 PG 18.3 suites sequentially, 0 skips)

Exact reproducible rerun command:
```bash
python3 - <<'PY'
import os, subprocess, sys, time, psycopg

admin_dsn = "postgresql://postgres:postgres@127.0.0.1:55483/postgres"
suites = [
    ("vega_v2_hf_pn8485", "VEGA_V2_PANNADATA_E2E_DSN", "test_panna_hotfix_pn84_pn85_e2e"),
    ("vega_v2_hf_xg", "VEGA_V2_SOURCES_TEST_DSN", "test_xg"),
    ("vega_v2_hf_tm", "VEGA_V2_SOURCES_TEST_DSN", "test_transfermarkt"),
    ("vega_v2_hf_reep", "VEGA_V2_PANNADATA_E2E_DSN", "test_reep_bridge_e2e"),
    ("vega_v2_hf_p2r2", "VEGA_V2_PANNADATA_E2E_DSN", "test_panna_phase2_reconcile_r2_e2e"),
    ("vega_v2_hf_native", "VEGA_V2_PANNADATA_E2E_DSN", "test_pannadata_native_e2e"),
    ("vega_v2_hf_phase3", "VEGA_V2_PANNADATA_E2E_DSN", "test_panna_phase3_and_track3_e2e"),
]

for db_name, env_key, mod in suites:
    test_dsn = f"postgresql://postgres:postgres@127.0.0.1:55483/{db_name}"
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {db_name} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {db_name}")
    try:
        env = {**os.environ, env_key: test_dsn, "PYTHONPATH": "backend:backend/tests"}
        res = subprocess.run([sys.executable, "-m", "unittest", "-v", mod], env=env)
        if res.returncode != 0:
            sys.exit(res.returncode)
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {db_name} WITH (FORCE)")
PY
```

| Suite | Disposable DB | Result | Skips | Elapsed |
| --- | --- | --- | ---: | ---: |
| `test_panna_hotfix_pn84_pn85_e2e` | `vega_v2_hf_pn8485` | **4 / 4 OK** | 0 | 22.16s |
| `test_xg` | `vega_v2_hf_xg` | **5 / 5 OK** | 0 | 0.36s |
| `test_transfermarkt` | `vega_v2_hf_tm` | **17 / 17 OK** | 0 | 2.48s |
| `test_reep_bridge_e2e` | `vega_v2_hf_reep` | **30 / 30 OK** | 0 | 12.42s |
| `test_panna_phase2_reconcile_r2_e2e` | `vega_v2_hf_p2r2` | **22 / 22 OK** | 0 | 131.56s |
| `test_pannadata_native_e2e` | `vega_v2_hf_native` | **15 / 15 OK** | 0 | 89.49s |
| `test_panna_phase3_and_track3_e2e` | `vega_v2_hf_phase3` | **30 / 30 OK** | 0 | 225.46s |
| **TOTAL** | **All dropped in `finally:`** | **123 / 123 PASS** | **0** | **483.93s** |

---

## 3. Changed Files

- `backend/vega/panna/FAILURE_MODES.md` — documented `PN-84` & `PN-85` contracts (§16) before tests and fixes.
- `backend/tests/test_panna_hotfix_pn84_pn85_e2e.py` — 4 live PG 18.3 E2E tests (situation mapping + xG scoring, CLI `--mode repair-shot-situations` dry-run/live/retired/PitchAPI-guard/idempotency, live Transfermarkt FK `FOR KEY SHARE` vs Panna bio concurrency + ascending `write_profile` lock order, and live barrier `DeadlockDetected` retry + rollback/non-double-count hygiene across `load_players_bio`/`load_lineups`/`load_player_stats`/`repair_shot_situations`).
- `backend/vega/panna/ingest.py` — `_map_situation`, `_map_event_type`, `repair_shot_situations`, chunked bio enrichment in `load_players_bio` / `_reconcile_players_two_pass`, and `_run_tx_with_retry` around contending batch/chunk transactions with strict post-commit accumulator & cache hygiene.
- `backend/vega/panna/__main__.py` — wired `--mode repair-shot-situations` (`--dry-run`, `--scratch`, `--opta-shot-events`, `--calc-database-url`).
- `backend/vega/panna/reconcile.py` — `_in_transaction`, `_run_tx_with_retry`, `_player_bio_needs_core_update`, `_player_bio_needs_any_db_work`, `_lock_players_for_bio_enrichment`, `reconcile_players_from_bios` / `reconcile_players_from_bios_chunked`, `_enrich_player_bio` (`FOR NO KEY UPDATE`, zero lock on unchanged rows), ascending PK ordering in `reconcile_players_for_appearances`.
- `backend/vega/panna/reep.py` — `FOR NO KEY UPDATE` on `core.players` and `core.teams` in `claim_reep_link`.
- `backend/vega/transfermarkt.py` — ascending `core.players.id` ordering in `write_profile` and `write_search`.
- `backend/vega/sources/player_fact_snapshot.py` — ascending `ORDER BY p.id FOR NO KEY UPDATE` pre-lock before bulk `UPDATE core.players`.
