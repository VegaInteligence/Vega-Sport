# E2E Evidence — Final Tricky-Case Closure PN-89..PN-92 (GH #372 / VI-196)

- **Date**: 2026-12-04
- **Branch**: `fix/panna-tricky-closure-pn89` (off `origin/main@0288d6ff`)
- **Scope**:
  - **PN-89** (`repair-false-dob-merges`): Raw-Parquet-attested separation of pre-Phase-2 `dob_diff > 365` false player merges (e.g. Adama Ba `67871` / Abdoullah Ba `54786`, Artem Dudik `207984` / Anton Dudik `53493`), preserving single-player DOB-typo merges (`Luizão`), joint co-appearance matches, and rows affirmatively stamped with a different non-NULL `opta_player_key`.
  - **PN-90** (`repair-player-ownership` Pass 1): Unblocks final 2 deferred joint-facts pairs (`561/211602` & `15639/212337`) on dual-linked (`j_mid in j_pitch`) matches where `core.matches.source = 'opta'`, explicit `ops.family_provenance = 'opta'` on `summary`/`events`/`shots`, and zero non-numeric (`s_%`) PitchAPI shots exist, while failing closed whenever any non-numeric shot, non-`opta`/missing provenance, or `source != 'opta'` exists.
  - **PN-91** (`purge-phantom-pms` + `load_player_stats` prevention): Replays pre-Phase-2 `source_player_key IS NULL` match actions from raw Parquets, heals genuine on-pitch action rows, purges bench-card-only (`type_code = 17`) and `DeletedEvent`-only (`type_code = 43`) phantom PMS rows while preserving bench cards and failing closed on positive non-card gameplay stats or un-replayed shots/non-card events, and syncs `opta_lineup_details.minutes_played` strictly for rows written with `minsPlayed > 0` in `load_player_stats`.
  - **PN-92** (`repair-pitchapi-dup-players`, `repair-over11-starters`, `load_lineups` / `load_events` prevention):
    - Merges bio/name/shirt-attested duplicate PitchAPI players sharing `exact11_fp` Opta-owned lineups under strict split production roles (`vega_collect` + `vega_calc`), coalescing nullable profile columns and cleaning/migrating all `agg.*` tables (PK-ordered `agg.player_match_grades` without `run_id` filter + earliest `first_z`/`least(graded_at)`, `round_teams`, `round_season_race`, `match_probable_lineups`, dynamic remaining `agg.*`), while unconditionally vetoing twins/brothers regardless of DOB match or short surnames (`len >= 2`), conflicting TM/Wikidata keys, and distinct-shirt co-appearances.
    - Prunes stale PitchAPI pre-match forecast rows (`old IS NULL`) on Opta-owned `exact11_fp` matches (demoting instead of deleting whenever events/shots/actions/PMS without Opta key/heatmaps/pass network/physical/advanced/half facts exist), replays Opta-only ghost matches in a single consolidated Parquet pass before ghost/substitution classification (requiring `mid_i in replayed_ev_mids` before trusting DB `substitution` events), and prevents recurrence in `load_lineups` and `load_events`.

## Setup & Inputs

- Local disposable PostgreSQL 18.3 database: `postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_panna_res_pn89` (full production schema migrated via `vega.store.migrate()`, including split roles `vega_collect` and `vega_calc`).
- Synthetic Opta Parquet fixtures generated inside isolated temporary directories (`opta_lineups.parquet`, `opta_players.parquet`, `opta_player_stats.parquet`, `opta_events.parquet`, `opta_shot_events.parquet`, `events_<comp>.parquet`).

## Exact Rerun Commands

```bash
# Primary PN-89..PN-92 + PN-86..PN-88 + PN-70 Phase 2c + CI Zones E2E verification
VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_panna_res_pn89 \
  PYTHONPATH=backend:backend/tests python3 -m unittest -v \
  test_panna_tricky_closure_pn89_e2e \
  test_panna_residuals_pn86_pn88_e2e \
  test_panna_phase2c_e2e \
  test_ci_zones

# Broad PannaData / Reep / Deploy / Infra regression verification
VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_panna_res_pn89 \
  PYTHONPATH=backend:backend/tests python3 -m unittest -v \
  test_panna_tricky_closure_pn89_e2e \
  test_panna_residuals_pn86_pn88_e2e \
  test_panna_phase2_ownership_r2_e2e \
  test_panna_phase3_and_track3_e2e \
  test_panna_hotfix_pn84_pn85_e2e \
  test_reep_bridge_e2e \
  test_ci_zones \
  test_panna_deploy \
  test_panna_infra \
  test_panna_fargate_infra
```

## Expected & Actual Results

1. **Primary E2E Verification (`task-5621`, post-Round 3 final fix)**:
   - Expected: All 51 tests pass (`OK`), including split-role `vega_collect` + `vega_calc` execution across all new CLI/library repair modes, exact dry-run vs live parity, dual-`run_id` `agg.player_match_grades` merge without `UniqueViolation`, historical `is_current=false` Opta alias preservation during replay, single-Opta same-DOB & short-surname twin vetoes, un-replayed `opta_events` fail-closed guard, `load_events` `sub_on` CTE fan-out guard, and legacy PN-70 Salah AFCON Opta-only compatibility.
   - Actual: **`Ran 51 tests in 121.815s — OK`** (exit code `0`).
2. **Broad Regression Suite (`task-5535`)**:
   - Expected: All 141 PannaData, Reep, CI Zones, and Infra tests pass (`OK`).
   - Actual: **`Ran 141 tests in 646.537s — OK`** (exit code `0`).
3. **Additional Legacy Suites (`task-5541`)**:
   - `test_pannadata_native_e2e`, `test_panna_phase2_reconcile_r2_e2e`, `test_panna_phase2b_e2e`: all passed (`53/53`); `test_panna_phase2c_e2e` subsequently verified `OK` in `task-5621`.
4. **Independent Adversarial Audit Progression**:
   - Round 1: `8 P0, 6 P1, 5 P2` -> all fixed & regression-tested.
   - Round 2: `1 P0, 3 P1, 4 P2` -> all fixed & regression-tested.
   - Round 3: `0 P0, 1 P1, 0 P2` (2-line short-surname + `0.65` twin threshold in `_pitchapi_dup_names_compatible`) -> fixed & re-verified (`51/51 OK`). Final status: **`P0: 0, P1: 0, P2: 0` (GO)**.
