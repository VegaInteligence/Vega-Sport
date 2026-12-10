# Evidence — Phase 2c Unblock & Pass 6 Resilience (`PN-69..PN-71`)

- **Date**: 2026-12-02
- **Branch**: `fix/panna-phase2c-unblock-and-pass6` (branched from `origin/main@98665425`)
- **Worktree**: `/Users/lemonnierhugo/.gemini/antigravity/worktrees/d2e33795-d488-4492-b106-74247c758b94/swarm-phase2c-builder-060355ae`
- **Scope**: ZERO SQL migrations (`backend/sql/` untouched), ZERO `dashboard/frontend/` edits, ZERO prod RDS touches.
- **Database**: Local PostgreSQL 18.3 (`127.0.0.1:55483`), strictly disposable databases prefixed `vega_v2_p2c_*` dropped in `finally:`.

## 1. Failure Modes Documented First (`AGENTS.md` discipline)

Documented in [`backend/vega/panna/FAILURE_MODES.md`](../../../../backend/vega/panna/FAILURE_MODES.md) Section 13 (`PN-69`, `PN-70`, `PN-71`) BEFORE writing tests or editing production code:

1. **`PN-69` (Duplicate-entity `first_z` policy + Liga Pro 11-table coalescing)**:
   - Confirmed same-player merges (`ownership.py` Pass 1 `PO_vs_O`, Pass 3, Pass 4, and Pass 6 `merged_pids_all`) no longer defer/skip on differing `first_z`: survivor's published `first_z` wins (coalescing NULLs only, migrating loser grade where survivor lacks one, deleting redundant duplicate loser row). Pass 1 `migrated_pm` cross-identity splits (`c_pid -> h_pid`) strictly retain `CONFLICTING_FIRST_Z_GRADE` protection.
   - Duplicate-match merges (`reconcile.py` Step B + Step C `_record_fixture_agg_pending_tx` / `_drain_fixture_agg_pending`): for `rule in ("knockout_aet_same_day", "pitch_same_day_result")` strictly when forecasts=0 on BOTH endpoints (`match_forecast_log` & `match_lineup_forecasts`) and `round_teams` conflicts=0, lift `CONFLICTING_PUBLISHED_FIRST_GRADE` so canonical `c_mid`'s published `first_z` wins.
   - For `rule == "pitch_same_day_result"`, define `_PITCH_DUP_COALESCIBLE_TABLES` (exact 11 tables: `lineups`, `lineup_players`, `team_match_stats`, `team_match_advanced`, `player_match_stats`, `player_match_advanced`, `player_match_half_stats`, `player_heatmaps`, `team_heatmaps`, `pass_network_nodes`, `match_h2h`) for `skip_tables`, preserving `c_mid` non-NULL facts via `coalesce(c, d)` while keeping non-coalescible tables (`match_momentum`, `match_odds`, `player_physical_match`, `pass_network_edges`, etc.) strictly guarded.
2. **`PN-70` (Exact Opta-Parquet re-attribution for `UNSEPARABLE_JOINT_MATCH_FACTS` in Pass 1)**:
   - Case 1 (`zero_facts`): 0 `c_pid` rows in `match_actions` / Opta-owned `match_events` / Opta-owned `shots` -> separate in SQL with 0 parquet reload.
   - Case 2 (`opposing_teams`): distinct `team_h != team_v` on `joint_mid` -> separate `match_actions`, `match_events.(player_id, related_player_id)`, `shots.player_id` (`team_h`), and opposing `shots.keeper_id` (`team_v`) cleanly in SQL; fail closed on NULL/ambiguous `team_id` or own goals.
   - Case 3 (`opta_parquet`): same-team Opta-owned `joint_mid` (`source='opta'`, `has_pa=false`, all of `summary`/`events`/`shots` Opta-owned) -> stream ONLY needed `joint_mids` via PyArrow dataset C++ predicate pushdown (`match_id IN (...)`) from `opta_events.parquet`, `opta_shot_events.parquet`, and on-demand competition `events_<comp>.parquet` (handling PN-22 double-encoded ints), atomically re-attributing ONLY `{c_pid, d_pid}` rows inside the pair transaction while preserving 100% of other players' rows and failing closed on PitchAPI-owned matches, missing parquets/matches, `keeper_id` collisions, or 3rd-party `event_id`/`provider_shot_key` ownership. Accurate `--dry-run` counts match live apply.
3. **`PN-71` (Pass 6 `agg_target` deadlock resilience + `calculator.py` PK order)**:
   - Pass 6 `agg_target` cleanup refactored into per-table, PK-sorted (`pg_index` PK columns `ORDER BY ... FOR UPDATE`) chunked transactions (`_PASS6_CHUNK_SIZE = 200`, grouping merged losers by canonical root for `round_teams`, `round_season_race`, `player_match_grades`) wrapped in a 6-attempt jittered exponential backoff retry loop (`_run_agg_tx_with_retry`) on `(DeadlockDetected, SerializationFailure)`.
   - Counters/seasons/mids/reviews accumulate strictly post-commit (zero double-counting on retry); `_ownership_agg_pending` is deleted in the final `conn` transaction (also 6-attempt jittered retry) strictly AFTER all `agg_target` chunks succeed.
   - `backend/vega/calculator.py`: added `ORDER BY k.player_id, k.team_id` to `PLAYER_SQL`, PK-ordered `FOR UPDATE` CTE to `PLAYER_STALE_SQL`, and `ORDER BY side.team_id` to `TEAM_SQL`.

## 2. Red-Phase Run (BEFORE Production Code Edits)

Executed `backend/tests/test_panna_phase2c_e2e.py` against disposable `vega_v2_p2c_red3` BEFORE editing any production file:

- **Result**: `Ran 5 tests ... FAILED (failures=5)` — **5/5 clean `AssertionError` failures, 0 setup errors**, reproducing all 3 blockers (`PN-69` player + match/Liga Pro, `PN-70` Case 1/2 + Case 3 Salah AFCON, `PN-71` Pass 6 chunked deadlock/crash + `calculator.py`).
- Disposable DB `vega_v2_p2c_red3` dropped cleanly in `finally:`.

## 3. Round 2 Adversarial Audit Fixes (`#151`: 1 P0, 1 P1, 1 P2 — Red-Before-Green)

1. **[P0] Pass 6 EPQ `ctid` drift under concurrent `UPDATE` / `calculator.PLAYER_SQL`**:
   - **Red reproducer** (`test_pn71_pass6_concurrent_update_epq_zero_stranded_rows` on `vega_v2_p2c_red_r2` against `cc01bc9d`): `AssertionError: [(6, 95)] != []` (silent dropped DELETE under concurrent `UPDATE` moving `ctid`).
   - **Fix (`ownership.py`)**: Replaced all 16 `tableoid`/`ctid` CTE joins in Pass 6 with `_delete_agg_pk_ordered` joining by actual `pg_index` PK columns (`WHERE tgt.<pk1> = d.<pk1> AND ...`, plus fresh post-lock 2-statement fallback if unkeyed) and PK joins on `round_teams`/`round_season_race` Step 1b.
2. **[P1] Pass 6 Step 2b wiping Step 2a-protected `CONFLICTING_FIRST_Z_GRADE` on Pass 1 `PO_vs_PO` split + same-run Pass 3 merge**:
   - **Red reproducer** (`test_pn69_po_vs_po_split_plus_same_run_pass3_retains_conflicting_first_z` on `vega_v2_p2c_red_r2b` against `cc01bc9d`): `AssertionError: [(7, 1.9)] != [(5, 0.4), (7, 1.9)]`.
   - **Fix (`ownership.py`)**: Step 2b builds `_agg_split_fz_guard` from BOTH current-run `fact_migrated_pm` AND durable pending `grade_first_z_split_conflict:*` rows in `ops.identity_review`, excluding protected cross-identity rows from `coal`, `cand`, and `DELETE` on Run 1 AND subsequent reruns.
3. **[P2] Dead code removal (`ownership.py`)**: Removed unused `_find_conflicting_first_z_grades` and unused `can_read_grades` `information_schema` probe.

## 4. Green-Phase & Full PG 18.3 Regression Results (0 Skips, Round 2 Final)

All runs executed on Python 3.14 (`psycopg 3.3.4`, `pyarrow 24.0.0`) against PostgreSQL 18.3 (`127.0.0.1:55483`), each suite in its own fresh disposable `vega_v2_p2c_*` database dropped cleanly in `finally:`:

| Suite | Disposable DB | Tests | Skips | Failures / Errors | Duration | Result |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `backend/tests/test_panna_phase2c_e2e.py` | `vega_v2_p2c_r2_green` | 7 | 0 | 0 | 39.29s | **PASS** |
| `backend/tests/test_panna_phase2b_e2e.py` | `vega_v2_p2c_r2_1a` | 9 | 0 | 0 | 35.29s | **PASS** |
| `backend/tests/test_panna_phase2_ownership_r2_e2e.py` | `vega_v2_p2c_r2_1b` | 20 | 0 | 0 | 270.10s | **PASS** |
| `backend/tests/test_panna_phase2_reconcile_r2_e2e.py` | `vega_v2_p2c_r2_2a` | 22 | 0 | 0 | 138.35s | **PASS** |
| `backend/tests/test_pannadata_native_e2e.py` | `vega_v2_p2c_r2_2b` | 15 | 0 | 0 | 95.81s | **PASS** |
| `backend/tests/test_reep_bridge_e2e.py` | `vega_v2_p2c_r2_2c` | 24 | 0 | 0 | 10.06s | **PASS** |
| `backend/tests/test_vague2_worker_optimisations.py` | `vega_v2_p2c_r2_2d` | 18 | 0 | 0 | 6.28s | **PASS** |
| **Total** | **0 leftover `vega_v2_p2c_*` DBs** | **115** | **0** | **0** | **595.18s** | **115/115 PASS** |

Notes on existing tests:
- Two legacy same-player `first_z` deferral/retention sub-cases in `backend/tests/test_panna_phase2_ownership_r2_e2e.py` (Test 16 Sub-case C historical merged pair and Test 19 Sub-case D Pass 3 pair) were updated to assert the `PN-69` survivor-wins policy while `test_panna_phase2c_e2e.py` verifies `CONFLICTING_FIRST_Z_GRADE` remains enforced on Pass 1 `migrated_pm` cross-identity splits.
- `test_calculator.py` (`CalculatorTest`/`ApiViewTest`), `test_worker.py` (`WorkerTest`), and `test_concurrency.py` hardcode pre-existing DB names (`/vega_v2_agg_test`, `/vega_v2_worker_test`, `/vega_v2_concurrency_test`); per workspace rule ("use ONLY disposable DBs prefixed `vega_v2_p2c_*`"), those pre-existing DBs were not touched. `GeneratedMigrationTest` (`1/1 PASS`), non-DB `test_worker` suites (`18/18 PASS`), `test_vague2_worker_optimisations.py` (`18/18 PASS` exercising `calculator.process_dirty` + `refresh_competition_season`), and `test_panna_phase2c_e2e.py` Test 5 (verifying `ORDER BY k.player_id, k.team_id`, live `calculator.PLAYER_SQL` + `PLAYER_STALE_SQL` rebuild, and live two-connection concurrent contention against Pass 6) all passed.

## 5. Exact Rerun Command

```bash
python3 -c '
import os, subprocess, sys, psycopg

admin = "postgresql://postgres:postgres@127.0.0.1:55483/postgres"
for idx, pat in enumerate([
    "test_panna_phase2c_e2e.py",
    "test_panna_phase2b_e2e.py",
    "test_panna_phase2_ownership_r2_e2e.py",
    "test_panna_phase2_reconcile_r2_e2e.py",
    "test_pannadata_native_e2e.py",
    "test_reep_bridge_e2e.py",
]):
    db = f"vega_v2_p2c_rerun_{idx}"
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {db}")
    try:
        env = os.environ.copy()
        env["VEGA_V2_PANNADATA_E2E_DSN"] = f"postgresql://postgres:postgres@127.0.0.1:55483/{db}"
        env["PYTHONPATH"] = "."
        rc = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-v", "-s", "tests", "-p", pat],
            env=env, cwd="backend",
        ).returncode
        if rc != 0:
            sys.exit(rc)
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
'
```
