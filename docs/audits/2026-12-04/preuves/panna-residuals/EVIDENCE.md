# Evidence — PannaData Residual Closure `PN-86`..`PN-88` (`fix/panna-residuals-phantom-over11-joint`)

- **Date**: 2026-12-04
- **Base commit**: `origin/main@e7a21aa4`
- **Branch**: `fix/panna-residuals-phantom-over11-joint`
- **Database engine**: Local PostgreSQL **18.3** at `127.0.0.1:55483`
- **Python runtime**: Python **3.14.6** (`psycopg` 3.3.9, `pyarrow` 24.0.0)
- **Disposable DB hygiene**: Every suite created its own isolated `vega_v2_panna_res_*` database and dropped it via `DROP DATABASE IF EXISTS ... WITH (FORCE)` in `finally:`. Post-run check confirmed `0` leftover `vega_v2_panna_res*` databases (`LEFTOVER_DBS=[]`). Zero touches to prod RDS.
- **Scope compliance**: Strict Track 3 owned file boundary (`backend/vega/panna/{FAILURE_MODES.md,ownership.py,reconcile.py,__main__.py}`, `backend/tests/{test_panna_residuals_pn86_pn88_e2e.py,test_panna_phase2c_e2e.py}`, `docs/audits/2026-12-04/preuves/panna-residuals/EVIDENCE.md`). Zero SQL migrations, zero edits to `dashboard/`, `infra/`, `backend/vega/live/`, or `WORKLOG.md`. Zero Parquet files copied into the repository.

---

## 1. Root Cause Summary & Real Opta Parquet Empirical Verification

### `PN-86` — Phantom `player_match_stats` (`1,746` unused bench subs skipped 100% by `purge_phantom_pms`)

- **Real Parquet audit (`opta_player_stats.parquet`: `9,632,930` rows, `293` columns; `opta_lineups.parquet`: `9,568,434` rows)**:
  - Opta **never** writes `minsPlayed = 0` (`0 / 9,632,930` rows!). Unused bench subs (`5,631,941` rows, including `M. Ljubičić` `2022-03-12Z` `783u074h1jtlxrlr4j79eqplg` and `D. Bielica` `2022-04-29Z` `2op5h4qnqgf6v9yqjkjz9n6l0`) have `minsPlayed = NULL`, `touches = NULL`, and all gameplay stats `NULL`/`0` (`formationPlace = 0.0`).
  - Meanwhile, `655` rows have `minsPlayed = NULL` and `touches > 0`, and `287,785` rows have `minsPlayed = NULL` and `touches <= 0/NULL` yet another numeric gameplay stat `> 0` (`goals: 243,791`, `goalAssist: 35,443`, `ownGoals: 6,667`, `gameStarted: 3,260`, `yellowCard: 2,889`, `goalsConceded: 1,880`, `totalSubOn: 923`, `totalSubOff: 702`, `redCard: 400`, etc.).
  - Because `purge_phantom_pms` previously treated ANY `minsPlayed = NULL` row as `unknown_mins_by_omid`, it skipped **1,746 / 1,746 (100%)** unused bench subs.
- **Zero-FP Fix (`ownership.py`: `_scan_opta_player_stats_presence`, `_scan_opta_lineups_unused_sub_info`, `purge_phantom_pms`)**:
  - Vectorized PyArrow C++ predicate-pushdown scan (`match_id IN target_omids`) evaluating `minsPlayed` + `touches` + **all 267 numeric gameplay stat columns** (excluding `_OPTA_PS_METADATA_COLS`, verified to include `formationPlace` as a positive-starter guard while unused bench subs have `formationPlace = 0.0`), cross-checked against `opta_lineups.parquet` (`minutes_played, is_starter, sub_on_minute`).
  - Classification (`0.000%` FP):
    1. `minsPlayed > 0` (without unattested unknown-mins key) -> **REAL PLAYED** (`preserved_real_played`, heals `opta_lineup_details.minutes_played`).
    2. Any projected gameplay stat `> 0` on `minsPlayed IS NULL/<=0`, OR contradictory `opta_lineups.parquet` (`minutes_played > 0`, `is_starter IS TRUE`, `sub_on_minute > 0`, NULL, or absent) -> **UNKNOWN/REAL** (`skipped_unattested`).
    3. Attested `omid` (`>= 1` `minsPlayed > 0` player, zero corrupt null `player_id`) + `touches` column present + ZERO positive gameplay stats across all 267 columns + `opta_lineups.parquet` affirmatively attesting `(omid, pk)` with `minutes_played == 0 AND is_starter IS FALSE AND (sub_on_minute IS NULL OR sub_on_minute <= 0)` -> **100% PROVEN UNUSED BENCH SUB** -> purged under `core.matches FOR NO KEY UPDATE` lock (preserving all PitchAPI provenance gates, `PHANTOM_PMS_HAS_ACTIONS` deferrals, scoped `player_season` dirty scopes, and PK-ordered `agg.*` cleanup).
  - Verified directly on real Parquets: `M. Ljubičić` (`2022-03-12Z`) & `D. Bielica` (`2022-04-29Z`) classify `om_present=True, played=None, pos_stat=False, znull=True, lu_unused=True, lu_non=False` (purged), while their played matches (`17 min`, `90 min`, `83 min`) classify `played>0, lu_unused=False, lu_non=True` (preserved).
  - Wired `--opta-lineups` through `repair_phase3_cleanup()` (`reconcile.py`) and `backend/vega/panna/__main__.py` (`repair-phase3-cleanup`, `purge-phantom-pms`, `repair-over11-starters`).

### `PN-87` — Opta-Only `>11` Starters (`8,973` team-matches across `7,459` matches)

- **Real Parquet audit (`opta_lineups.parquet` & `opta_player_stats.parquet`)**:
  - Across the entire `9.57M`-row `opta_lineups.parquet`, only `1,453` team-matches have raw `is_starter = True > 11` (`1,448` resolved by `position = 'Substitute'` / `sub_on_minute > 0`, leaving only `5` — and `4 / 5` have exact `11` `gameStarted = 1` in `opta_player_stats.parquet`; `1 / 5` has `0` and fails closed).
  - The `8,973` Opta-only `>11` team-matches in RDS are stale pre-Phase-2 ghost `core.lineup_players` rows left behind after player re-resolution (especially `shirt = 0` leagues like `Tunisian_Ligue_1` & `FK Jablonec`), plus unflipped raw substitutes and the `4` `gameStarted = 1` matches.
- **Zero-FP Fix (`reconcile.py`: `repair_opta_over11_starters`)**:
  - Retains existing SQL passes (`position='Substitute'` / `sub_on_minute>0` + exact-11 `formation_place`), then runs a **raw-Parquet attested reconciliation pass** on remaining Opta-owned `>11` starter team-matches (strictly guarded by `opta_lu_guard_sql` — zero touch on PitchAPI-owned lineups even with retired PitchAPI match keys).
  - Predicate-pushdown scans `opta_lineups.parquet` for remaining `over11_omids`, resolves Opta `team_id` (transitively across `merged_into`) & `player_id` (`is_current = true` active players), applies exact-11 `formation_place` and exact-11 `gameStarted == 1` (`opta_player_stats.parquet`) tie-breakers when raw normalized starters `> 11`, and requires: (i) unique current Opta match key attested in `opta_lineups.parquet`, (ii) `1 <= len(raw_starters) <= 11`, AND (iii) every raw attested starter maps to a distinct active Vega `player_id` already `is_starter = true` in `core.lineup_players` (re-verified under lock so DB starter count can never drop below the attested count).
  - Under `core.matches FOR NO KEY UPDATE` lock:
    - **Case A (Attested substitute / non-starter in raw `opta_lineups.parquet` or non-`gameStarted=1`)**: flips `core.lineup_players.is_starter = false` and heals `core.opta_lineup_details` (`position`/`sub_on_minute`/`minutes_played`).
    - **Case B (Unattested stale ghost absent across all current/historical Opta keys & stamped `opta_player_key`)**: fails closed on corrupt `opta_player_stats`, positive stats in `opta_player_stats.parquet`, or dual-match rows lacking `core.opta_lineup_details` (re-verified under lock!); defers to `ops.identity_review` (`OVER11_GHOST_HAS_ACTIONS`) if ANY row exists in `core.match_events`, `core.shots`, or `core.match_actions`; otherwise deletes the ghost from `core.lineup_players` & `core.opta_lineup_details` (plus Opta-owned `player_match_stats`/`opta_player_match_extra`/`opta_player_xmetrics`/`opta_shot_aggregates`/`player_match_advanced`/`player_match_half_stats` + PK-ordered `agg.player_match_grades`/`agg.player_grade_exclusions` purge via `_ownership_agg_pending`, scoped `player_season` dirty scopes, `matches.revision`, and `ops.resource_versions`).

### `PN-88` — Final 3 Deferred Pass 1 Joint-Facts Pairs (`37815/212338`, `561/211602`, `15639/212337`)

- **Upgrade A (`unused_sub_side` — unblocks `37815/212338` Lubambo Musonda / Louis Musonda on `AFCON_Qualifiers`)**:
  - Verified directly on real Parquets (`match_id='6y2ppq100lxbdyo122yfqtrf8'`): Lubambo Musonda (`e0q7vplzzxb23i607ztmnm5lh`) has `played=13, lu_played=13`, while Louis Musonda (`a8gwjy9h5hrlhn235h6kq702c`) has `played=None, pos_stat=False, znull=True, lu_unused=True`.
  - `_classify_joint_match_separation()` checks `opta_lineups.parquet` + `opta_player_stats.parquet` + `opta_events.parquet` (fail-closed bench-card guard; required when `has_c_ev` is True and always scanned when available, tracking `scanned_ev_okeys_by_omid` per `(omid, okeys)` so multi-pair shared matches never skip keys!).
  - When `unused_side == 'kh'`: all `match_actions`/`match_events`/`shots` stay on `c_pid`, and `h_pid` receives ONLY `kh`'s `0`-minute bench lineup (`opta_lineup_details` + Opta-owned `lineup_players`, zero stat tables).
  - Symmetrically when `unused_side == 'kv'` (verifying `d_pid` holds zero actions / Opta events / Opta shots): `_apply_joint_unused_sub_tx()` moves `c_pid`'s `match_actions` and ONLY Opta-owned `match_events`/`shots` (recording `shots_touched_out`) to `h_pid`, never touching PitchAPI-owned events or shots.
- **Upgrade B (`opta_actions_only_on_pitchapi_match` — unblocks `561/211602` Adediran/Čoudek in `Czech_Liga` & `15639/212337` Faßbender/Wolski in `Ekstraklasa`)**:
  - In `_classify_joint_match_separation()`, when `has_c_ma and not has_c_ev and not has_c_sh`, relaxes `pitchapi_or_non_opta_match` to require ONLY `len(omids_set) == 1` (PitchAPI never writes `core.match_actions`; `has_c_ev` or `has_c_sh` on a PitchAPI/non-Opta match still fails closed as `pitchapi_or_non_opta_match`!).
  - Hardened `_move_match_scoped_player_facts` so on dual PitchAPI+Opta joint matches where `c_pid`'s `core.lineup_players` holds victim's distinct positive shirt (`kv_sh != kh_sh`), `c_pid`'s shared `lineup_players` / `player_match_stats` are NEVER moved/clobbered onto `h_pid` (even when `family_provenance(lineups/player_stats) = 'opta'`), moving ONLY `k_h`'s Opta-native tables when `d_pid` holds `k_v`'s `opta_lineup_details`.
  - Updated `backend/tests/test_panna_phase2c_e2e.py` Pair 2 (`m_pa_joint`, per coordinator authorization `#406`) to add an Opta-owned `match_events` row (`has_c_ev = True`), preserving its fail-closed `pitchapi_or_non_opta_match` regression contract.

---

## 2. Tests-First RED -> GREEN Progression

### RED Verification (before implementation edits)

1. Initial RED run on disposable PG 18.3 DB `vega_v2_panna_res_red` (dropped in `finally:`):
   - `test_pn86_phantom_pms_null_mins_unused_sub_and_zero_fp_guards`: **ERROR** (`TypeError: purge_phantom_pms() got an unexpected keyword argument 'opta_lineups_path'`).
   - `test_pn87_over11_starters_raw_parquet_ghost_purge_game_started_and_guards`: **ERROR** (`TypeError: repair_opta_over11_starters() got an unexpected keyword argument 'opta_lineups_path'`).
   - `test_pn88_upgrade_a_unused_sub_side_musonda_and_bench_card_fail_closed`: **FAIL** (`AssertionError: 3 != 1` — Musonda & symmetric `kv` pairs stayed deferred).
   - `test_pn88_upgrade_b_pitchapi_match_actions_only_adediran_coudek_and_fassbender_wolski`: **FAIL** (`AssertionError: 3 != 1` — Adediran/Čoudek & Faßbender/Wolski stayed deferred).
   - **Initial RED summary**: `4 / 4 RED` (`failures=2, errors=2`).
2. Self-audit hardening RED run (`vega_v2_panna_res_m7red`, dropped in `finally:`):
   - Added Match 7 (`m_not_st`: 1 of 11 raw attested starters has `is_starter=False` in DB + 2 extra ghosts = 12 starters) to `test_pn87`: **FAIL** (`AssertionError: 3 != 2 : rows_flipped=3, ghost_rows_purged=3` — would have dropped DB starters from 12 down to 10!). Fixed by requiring `att_vpids.issubset(db_st_p)` and lock-time `tplan["starters"].issubset(live_st_p)`.

### GREEN Verification (all 6 PG 18.3 E2E suites, 0 skips, 0 failures)

Exact reproducible rerun command (runs all 6 suites on isolated disposable `vega_v2_panna_res_*` DBs dropped in `finally:`):
```bash
python3 - <<'PY'
import concurrent.futures, os, subprocess, sys, time, psycopg

admin_dsn = "postgresql://postgres:postgres@127.0.0.1:55483/postgres"
suites = [
    "test_panna_residuals_pn86_pn88_e2e",
    "test_panna_phase3_and_track3_e2e",
    "test_panna_hotfix_pn84_pn85_e2e",
    "test_panna_phase2b_e2e",
    "test_panna_phase2c_e2e",
    "test_panna_phase2_ownership_r2_e2e",
]

def run_suite(idx_mod):
    idx, mod = idx_mod
    db_name = f"vega_v2_panna_res_fin_{idx}"
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {db_name} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {db_name}")
    t0 = time.monotonic()
    try:
        env = {
            **os.environ,
            "PYTHONPATH": "backend:backend/tests",
            "VEGA_V2_PANNADATA_E2E_DSN": f"postgresql://postgres:postgres@127.0.0.1:55483/{db_name}",
        }
        res = subprocess.run([sys.executable, "-m", "unittest", "-v", mod], env=env, capture_output=True, text=True)
        return idx, mod, res.returncode, time.monotonic() - t0, res.stderr
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {db_name} WITH (FORCE)")

with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
    results = sorted(ex.map(run_suite, enumerate(suites, 1)))

ok = True
for idx, mod, rc, dt, err in results:
    print(f"[{idx}/{len(suites)}] {mod}: rc={rc} ({dt:.2f}s)")
    if rc != 0:
        ok = False
        print(err[-3000:])
with psycopg.connect(admin_dsn, autocommit=True) as conn:
    rem = [r[0] for r in conn.execute("SELECT datname FROM pg_database WHERE datname LIKE 'vega_v2_panna_res%' ORDER BY 1").fetchall()]
print(f"LEFTOVER_DBS={rem}")
sys.exit(0 if ok and not rem else 1)
PY
```

| Suite | Disposable DB | Result | Skips | Elapsed |
| --- | --- | --- | ---: | ---: |
| `test_panna_residuals_pn86_pn88_e2e` | `vega_v2_panna_res_fin_1` | **4 / 4 OK** | 0 | 34.90s |
| `test_panna_phase3_and_track3_e2e` | `vega_v2_panna_res_fin_2` | **30 / 30 OK** | 0 | 286.87s |
| `test_panna_hotfix_pn84_pn85_e2e` | `vega_v2_panna_res_fin_3` | **4 / 4 OK** | 0 | 33.10s |
| `test_panna_phase2b_e2e` | `vega_v2_panna_res_fin_4` | **9 / 9 OK** | 0 | 56.28s |
| `test_panna_phase2c_e2e` | `vega_v2_panna_res_fin_5` | **8 / 8 OK** | 0 | 73.27s |
| `test_panna_phase2_ownership_r2_e2e` | `vega_v2_panna_res_fin_6` | **20 / 20 OK** | 0 | 282.15s |
| **TOTAL** | **All dropped (`LEFTOVER_DBS=[]`)** | **75 / 75 PASS** | **0** | **377.74s wall** |

---

## 3. Changed Files

- `backend/vega/panna/FAILURE_MODES.md` — documented `PN-86`, `PN-87`, and `PN-88` root causes, edge cases, and zero-FP contracts (§17) before tests and implementation.
- `backend/vega/panna/ownership.py` — vectorized `_scan_opta_player_stats_presence` & `_scan_opta_lineups_unused_sub_info`; `PN-86` `purge_phantom_pms` `minsPlayed=NULL` unused-sub cross-check; `PN-88` Upgrade A (`unused_sub_side` + `_apply_joint_unused_sub_tx` + `opta_events` bench-card guard + `scanned_ev_okeys_by_omid` + `shots_touched_out`), Upgrade B (`actions_only_pitch_safe` in `_classify_joint_match_separation`), and `_move_match_scoped_player_facts` `c_holds_kv_shirt` PitchAPI preservation.
- `backend/vega/panna/reconcile.py` — `PN-87` raw-Parquet attested reconciliation pass in `repair_opta_over11_starters` (Case A flips + Case B action-free ghost purges + exact-11 `formation_place`/`gameStarted=1` fallbacks + `att_vpids.issubset(live_st_p)` + lock-time dual-match `opta_lineup_details` check + `OVER11_GHOST_HAS_ACTIONS` + PK-ordered `agg.*` cleanup); wired `opta_lineups_path`/`opta_player_stats_path`/`calc_conn`/`scratch_dir` in `repair_phase3_cleanup`.
- `backend/vega/panna/__main__.py` — added `--opta-lineups` CLI flag and wired it through `repair-phase3-cleanup`, `purge-phantom-pms`, and `repair-over11-starters` (including `_has_agg_delete_privilege` preflight & `calc_conn` on `repair-over11-starters`).
- `backend/tests/test_panna_residuals_pn86_pn88_e2e.py` — 4 comprehensive live PG 18.3 E2E suites covering every positive & fail-closed guard of `PN-86`, `PN-87` (incl. Match 7 starter-subset guard), `PN-88` Upgrade A, and `PN-88` Upgrade B.
- `backend/tests/test_panna_phase2c_e2e.py` — updated Pair 2 (`m_pa_joint`, authorized by `#406`) to seed Opta-owned `match_events` (`has_c_ev=True`), keeping its fail-closed `pitchapi_or_non_opta_match` contract intact.
- `docs/audits/2026-12-04/preuves/panna-residuals/EVIDENCE.md` — this reproducible evidence artifact.
