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
  - Opta **never** writes `minsPlayed = 0` (`0 / 9,632,930` rows). Unused bench subs (`5,631,941` rows, including `M. Ljubičić` `2022-03-12Z` `783u074h1jtlxrlr4j79eqplg` and `D. Bielica` `2022-04-29Z` `2op5h4qnqgf6v9yqjkjz9n6l0`) have `minsPlayed = NULL`, `touches = NULL`, and all gameplay stats `NULL`/`0` (`formationPlace = 0.0`).
  - Meanwhile, `655` rows have `minsPlayed = NULL` and `touches > 0`, `287,785` rows have `minsPlayed = NULL` and `touches <= 0/NULL` yet another numeric gameplay stat `> 0`, and `22` rows in `opta_lineups.parquet` have `minutes_played = 0, is_starter = False, sub_on_minute = 0` yet `sub_off_minute > 0`.
- **Zero-FP Fix (`ownership.py`: `_scan_opta_player_stats_presence`, `_scan_opta_lineups_unused_sub_info`, `_load_player_opta_aliases`, `_player_has_match_activity`, `purge_phantom_pms`)**:
  - Acquires session advisory lock `vega_v2_panna_sync` when `not dry_run` (returning `status="skipped_locked"` on contention, unlocked in `finally:`).
  - Vectorized PyArrow C++ predicate-pushdown scan (`match_id IN target_omids`) evaluating `minsPlayed` (`safe_real > 0`, ceiling to `>= 1` so fractional minutes never truncate to `0`), `touches`, **all numeric/Decimal columns** (vectorized `is_valid & ~(== 0)` vetoing `> 0`, `< 0`, `NaN`, `±inf`), and **all non-metadata string columns** (vetoing any non-empty string that is unparseable, non-finite, or `!= 0`).
  - Cross-checks `opta_lineups.parquet`, requiring `sub_on_minute` in schema (raising `ValueError` if missing) and vetoing any non-zero/invalid `sub_on_minute` or `sub_off_minute` (verified directly on real Parquets: `22/22` real `sub_off_minute > 0` rows vetoed with `0` leaked!).
  - Includes `core.opta_lineup_details.opta_player_key` AND transitively merged `core.players.merged_into` Opta aliases in `p_keys` (rejecting empty alias sets and re-verifying under lock!), checks unresolved `core.match_actions` (`player_id IS NULL AND source_player_key = ANY(aliases)`), re-verifies current Opta match key under lock on `real_heals`, and bumps `core.matches.revision` + `ops.resource_versions` on both heals and purges.
  - Wired `--opta-lineups` and `require_lineups=True` through `backend/vega/panna/__main__.py` (`repair-phase3-cleanup`, `purge-phantom-pms`, `repair-over11-starters`) so production CLI runs can never silently skip lineup verification (preserving `require_lineups=False` default for legacy direct-Python synthetic tests).
  - Verified directly on real Parquets: `M. Ljubičić` (`2022-03-12Z`), `D. Bielica` (`2022-04-29Z`), and `Louis Musonda` (`6y2ppq100lxbdyo122yfqtrf8`) classify `om_present=True, played=None, pos_veto=False, znull=True, lu_unused=True`, while played matches (`13/17/83/90 min`) classify `played>0, lu_unused=False`.

### `PN-87` — Opta-Only `>11` Starters (`8,973` team-matches across `7,459` matches)

- **Real Parquet audit (`opta_lineups.parquet` & `opta_player_stats.parquet`)**:
  - Across `9.57M` rows, only `1,453` team-matches have raw `is_starter = True > 11` (`1,448` resolved by `position='Substitute'`/`sub_on_minute>0`, leaving `5` — `4/5` with exact `11` `gameStarted = 1` in `opta_player_stats.parquet`, `1/5` failing closed).
  - Round 1 audit uncovered two critical real-Parquet traps now fully neutralized:
    - Incomplete team sheet `epx3d846q2hrvp8jcv8xm6dxw` (Aiglon, only `3` rows total): requiring **complete XI (`len(r_starters) == 11`)** for Case B ghost deletion and `tid_i IN (home_team_id, away_team_id)` prevents deleting real starters on partial team sheets.
    - Contradictory `32jiojczibr9gcvlhi58ihp0` (Godoy Cruz vs Talleres, 4 real starters with `is_starter=True, formation_place=1..11, gameStarted=1, sub_on_minute>0`): verified directly on real Parquets that both teams have exact `11` `gameStarted == 1` (`{1we2nqwg18sjn6cevduuapbkf: 11, ajeh0pq7dtphe0btz4wc4xb0g: 11}`). SQL Pass 1 now never demotes `formation_place BETWEEN 1 AND 11 AND position <> 'substitute'` and restricts non-`'Substitute'` `sub_on_minute > 0` flips to `>11` team-matches without contradictory starter+`sub_on` rows; Raw Pass routes contradictory matches exclusively through un-intersected exact-11 `gameStarted == 1` (else fails closed!).
- **Zero-FP Fix (`reconcile.py`: `repair_opta_over11_starters`)**:
  - Serialized via session advisory lock `vega_v2_panna_sync` when `not dry_run` (`skipped_locked` on contention).
  - Safely handles nullable `core.lineup_players.team_id`, marks `raw_st IS NULL` or order-independent duplicate `(omid, vtid, opid)` starter/sub conflicts as `corrupt_omid_vtid`, requires un-intersected `len(gs_all) == 11 and gs_all.issubset(rmap.keys())`, checks opposing-side Opta aliases BEFORE Case A flips, requires `att_vpids.issubset(live_st_p)` under lock so starters never drop below attested count, requires `core.opta_lineup_details` on dual matches for BOTH Case A flips and Case B deletes (re-verified under lock), requires usable non-corrupt `ps_scan` for ANY Case B delete with unconditional veto on positive/invalid stats even when `omid not in present_omids`, checks transitive merged aliases + `opta_player_key` under lock, checks unresolved `match_actions` (`player_id IS NULL AND source_player_key = ANY(aliases)`), overwrites stale `sub_on_minute`/`minutes_played` on Case A flips, reads locked `competition_season_id`/`home_team_id`/`away_team_id` + `DELETE ... RETURNING team_id` for `dirty_scopes`, and journals EVERY purged ghost `(sid, mid, pid)` for PK-ordered `agg.player_match_grades`/`agg.player_grade_exclusions` cleanup (`status="incomplete"` if `_can_delete_agg` is False while cleanup is pending).

### `PN-88` — Final 3 Deferred Pass 1 Joint-Facts Pairs (`37815/212338`, `561/211602`, `15639/212337`)

- **Upgrade A (`unused_sub_side` — unblocks `37815/212338` Musonda on `AFCON_Qualifiers`)**:
  - Requires affirmative unused-side presence in `opta_player_stats.parquet` (`zero_stat_null_mins` with `touches` OR `explicit_zero`, not mere absence!), affirmative `opta_lineups` unused-sub attestation (`sub_on`/`sub_off <= 0`), and `omid_u in ev_present` whenever `has_c_ev or has_c_ma or has_c_sh` (tracking scanned `(omid, okeys)` per pair).
  - On `unused_side == 'kv'`, fails closed if `c_pid` has any non-Opta (`s_%`) shot on `j_mid`, gates shot `UPDATE` with `provider_shot_key ~ '^[0-9]+$'`, records `shots_touched_out`, and bumps `core.matches.revision` when mutations occur.
- **Upgrade B (`opta_actions_only_on_pitchapi_match` — unblocks `561/211602` Adediran/Čoudek & `15639/212337` Faßbender/Wolski)**:
  - Relaxes `pitchapi_or_non_opta_match` ONLY when `has_c_ma and not has_c_ev and not has_c_sh` (`len(omids_set) == 1`), failing closed whenever ANY pair `core.match_actions` row has `event_id IS NULL` or is absent from `ma_owners` (preventing partial Parquet replay from dropping DB actions).
  - Hardened `_move_match_scoped_player_facts` so on dual PitchAPI+Opta (`mid in pitch_mids` or `actions_only_mids`) joint matches, shared `lineup_players`/`player_match_stats`/`player_match_advanced`/`player_match_half_stats` are NEVER moved off `c_pid` on `(0,0)`/`(None,None)`/equal/swapped shirts or onto an existing `h_pid` lineup row; `d_holds_row` verifies stamped `opta_player_key` against `victim_okeys`; and `moved_pms_sid_mids` is built from ACTUAL moved `core.player_match_stats` rows returned by `_move_table_slices` (`RETURNING season_id, match_id`).
  - Updated `backend/tests/test_panna_phase2c_e2e.py` Pair 2 (`m_pa_joint`, authorized by `#406`) to add an Opta-owned `match_events` row (`has_c_ev = True`), preserving its fail-closed `pitchapi_or_non_opta_match` contract.

---

## 2. Tests-First RED -> GREEN Progression

### RED Verification (before implementation edits)

1. **Round 1 initial RED (`vega_v2_panna_res_red`, dropped in `finally:`)**: `4 / 4 RED` (`failures=2, errors=2` across `PN-86`, `PN-87`, `PN-88 Upgrade A`, `PN-88 Upgrade B`).
2. **Round 1 self-audit RED (`vega_v2_panna_res_m7red`, dropped in `finally:`)**: Match 7 (`m_not_st`: 1 attested starter stamped `is_starter=False` in DB) failed RED (`rows_flipped=3, ghost_rows_purged=3` instead of `2, 2`).
3. **Round 2 adversarial audit RED (`vega_v2_panna_res_r2red` / `vega_v2_panna_res_r2red1`, dropped in `finally:`)**: All **3 / 3** new Round 2 regression suites failed RED before Round 2 code changes:
   - `test_r2_p0_1_2_and_p1_1_2_5_p2_over11_hardening`: **ERROR** (`TypeError: int() argument must be a string, a bytes-like object or a real number, not 'NoneType'` on nullable `team_id`).
   - `test_r2_p0_4_and_p1_3_4_5_p2_phantom_pms_hardening`: **FAIL** (`AssertionError: ValueError not raised` on missing `sub_on_minute` schema).
   - `test_r2_p0_3_and_p1_6_7_p2_joint_facts_hardening`: **ERROR** (`TypeError: _move_match_scoped_player_facts() got an unexpected keyword argument 'victim_okeys'`).

### GREEN Verification (all 6 PG 18.3 E2E suites, 0 skips, 0 failures)

Exact reproducible rerun command (runs all 6 suites on isolated disposable `vega_v2_panna_res_r2_*` DBs dropped in `finally:`):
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
    db_name = f"vega_v2_panna_res_r2_{idx}"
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
| `test_panna_residuals_pn86_pn88_e2e` | `vega_v2_panna_res_r2_1` | **7 / 7 OK** | 0 | 57.37s |
| `test_panna_phase3_and_track3_e2e` | `vega_v2_panna_res_r2_2` | **30 / 30 OK** | 0 | 287.59s |
| `test_panna_hotfix_pn84_pn85_e2e` | `vega_v2_panna_res_r2_3` | **4 / 4 OK** | 0 | 35.19s |
| `test_panna_phase2b_e2e` | `vega_v2_panna_res_r2_4` | **9 / 9 OK** | 0 | 49.86s |
| `test_panna_phase2c_e2e` | `vega_v2_panna_res_r2_5` | **8 / 8 OK** | 0 | 67.74s |
| `test_panna_phase2_ownership_r2_e2e` | `vega_v2_panna_res_r2_6` | **20 / 20 OK** | 0 | 282.14s |
| **TOTAL** | **All dropped (`LEFTOVER_DBS=[]`)** | **78 / 78 PASS** | **0** | **371.67s wall** |

---

## 3. Changed Files

- `backend/vega/panna/FAILURE_MODES.md` — documented `PN-86..PN-88` root causes, Round 2 zero-FP edge cases (`P0-1..4`, `P1-1..8`, `P2-1..5`), and contracts (§17).
- `backend/vega/panna/ownership.py` — `_load_player_opta_aliases`, `_player_has_match_activity`, hardened `_scan_opta_player_stats_presence` & `_scan_opta_lineups_unused_sub_info`, `PN-86` `purge_phantom_pms` (`require_lineups`, advisory lock, transitive aliases/`opta_player_key`, unresolved `source_player_key`, `matches.revision`/`resource_versions`), `PN-88` Upgrade A (`unused_sub_side` affirmative PS presence, `ev_present`, `s_%` shot guard, `matches.revision`), Upgrade B (exact `event_id` in `ma_owners`, dual-match `_move_match_scoped_player_facts` shirt/stamp protection, and actual `RETURNING` `moved_pms_sid_mids`).
- `backend/vega/panna/reconcile.py` — `PN-87` `repair_opta_over11_starters` (advisory lock, SQL Pass 1 positive-starter guard, nullable/non-participating `team_id` guard, complete XI `== 11` Case B requirement, contradictory `fp 1..11 & sub_on>0` -> `gameStarted==1` routing, `raw_st IS NULL` & order-independent duplicate corruption checks, un-intersected exact-11 `gameStarted==1` subset check, opposing-side check before Case A, dual-match `opta_lineup_details` check for Case A & B, non-corrupt `ps_scan` + unconditional positive-stat veto, transitive aliases/`opta_player_key` lock-time re-check, unresolved `source_player_key`, stale Case A detail overwrite, locked `competition_season_id` + deleted PMS `RETURNING team_id`, full ghost `agg.*` journaling + `incomplete` status on missing `agg` priv); `require_lineups` pass-through in `repair_phase3_cleanup`.
- `backend/vega/panna/__main__.py` — `--opta-lineups` & `require_lineups=True` wired through `repair-phase3-cleanup` and `purge-phantom-pms`, plus `--opta-lineups` / `--opta-player-stats` / `calc_conn` on `repair-over11-starters`.
- `backend/tests/test_panna_residuals_pn86_pn88_e2e.py` — 7 live PG 18.3 E2E suites covering `PN-86`, `PN-87`, `PN-88` Upgrades A & B, and all Round 2 audit fixes (`P0-1..4`, `P1-1..8`, `P2-1..5`) + tightened disposable test DB guard (`_is_disposable_test_db_path`).
- `backend/tests/test_panna_phase2c_e2e.py` — updated Pair 2 (`m_pa_joint`, authorized by `#406`) to seed Opta-owned `match_events` (`has_c_ev=True`).
- `docs/audits/2026-12-04/preuves/panna-residuals/EVIDENCE.md` — this reproducible evidence artifact.
