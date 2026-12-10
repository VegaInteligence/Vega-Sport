# Phase 2b Dry-Run Hardening — Inspectable E2E Evidence

- **Date**: 2026-12-01
- **Branch**: `fix/panna-phase2b-dryrun-hardening` (branched from `origin/main@f12cdc90`, which includes PR #354 + PR #355)
- **Diagnostic Baseline**: Read-only production RDS diagnostic `#106` (`prod_diag_r7_parsed.json`, 827 ownership Pass 2 candidates + 40 `unmatched_close_pairs`)
- **Failure Modes Documented First**: `backend/vega/panna/FAILURE_MODES.md` Section 11 (`PN-63`..`PN-68`)
- **Schema / Frontend Guardrails**: **0** SQL migrations (slot `198` preserved for Reep v1 `#347`), **0** edits to `dashboard/frontend/`, **0** writes to production RDS.

---

## 1. Scope & Root-Cause Closures

| Defect | Failure Mode | Files Changed | Summary of Fix |
| --- | --- | --- | --- |
| **1A** | `PN-63` | `backend/vega/panna/reconcile.py` (`_tokens_match_injective`), `backend/vega/panna/ownership.py` (`_names_match_strict`) | Order-preserving injective subsequence matching + bounded 3-token East Asian cyclic rotation (`n_l == 3`). Rejects reversed/interleaved Arabic patronymic subsets (`Mohamed Salah` vs `Salah Mohsen Mohamed Shalabi` `728`; `Mohamed Ben Ali` vs `Mohamed Ali Ben Romdhane` `25793`) while preserving Western/Spanish/Portuguese subsets and CJK rotations (`Son Heung-Min` ↔ `Heung-Min Son`, `H. Son` ↔ `Son Heung-Min`, `Kim Min-Jae` ↔ `Min-jae Kim`). |
| **1B** | `PN-64` | `backend/vega/panna/ownership.py` (`_pa_check_names`, `_pa_name_matches_bio`, `_anchor_bio_compat`) | Excludes abbreviated PitchAPI initials (`'Á. Benítez'`) when full PitchAPI names exist and prevents abbreviated PitchAPI initials compatible with `tm_name` from masking `tm_ok=False` (`9331` Ángel Benítez vs Ariel Luciano Benítez Guillén) while preserving independent source-conflict deferral (`1C_ANCH_kv` / Astra P1-1). |
| **1C** | `PN-65` | `backend/vega/panna/ownership.py` (`repair_player_ownership`, `_best_canonical_name`) | Adds independent PitchAPI-match overlap (`pm_kh` vs `pm_kv` on `(match_id, team_id, shirt_number)` over `provider='pitchapi'` matches UNION `ops.family_provenance(lineups,'pitchapi')`): (1) Pass 1 Mode B tie-breaker (`pm_kh==0` & `((pm_kv>=3 and attested==same_sh) or pm_kv>=5)`) with `same_person_dual_opta` guard so same-person Opta-cup aliases route to Pass 4 instead of splitting (`44136`, `30362`, `11072` unhijacked; `_best_canonical_name` also avoids downgrading full names to abbreviated `player_name` like `'H. Ivanov'`); (2) Pass 1 Mode C `wrong_tm_homonym` (`13713` Gonzalo García 1983 vs 2004: `pm_kh==0`, `pm_kv>=10`, `attested>=10`, PA matches `k_v`, `|tm_dob - kv_dob| > 730d` -> detaches/moves wrong TM link onto hijacker row, logs `WRONG_HOMONYM_TM_DETACHED`, resets `birth_date` to `2004-03-24`); (3) Pass 2 fail-closed safety belt (`_pass2_pitch_overlap_blocks`, planning + locked apply + shirt-fixes) protecting `4832` Ali Youssef (routes to Pass 4 merge), `58004` Saud Zaid Al Bawardi, and sub-threshold homonyms while still purging incompatible-name contaminations (`1C_ANCH_kv`, `48569` A. Talal, `63161` Ricardo Fernandes). |
| **1D** | `PN-66` | `backend/vega/panna/ownership.py` (`repair_player_ownership` Pass 2 + Pass 5 `_eval_profile_row`) | Tracks committed Pass 2 witness DOBs (`purged_witness_dobs_by_pid`) and restores `core.players.birth_date` to `tm_dob` in Pass 5 (CAS-locked, `resource_versions` only, zero `agg.*` deletes) ONLY when `k_h.dob IS NULL`, `|pdob - tm_dob| > 1d`, `pdob` matches a purged witness's `k_v.dob` (`<= 1d`), `tm_name` positively matches `k_h` bio, and `tm_name` does not contradict any non-abbreviated PitchAPI spelling (70 prod `1D_DOB_kv` players, zero FPs). |
| **2A** | `PN-67` | `backend/vega/panna/reconcile.py` (`_SAME_DAY_KNOCKOUT_ROUND_RE`, Stage 3a + `_execute_match_merges`) | Introduces dedicated `_SAME_DAY_KNOCKOUT_ROUND_RE` (excluding `apertura|clausura|torneo`, still blocking `play-off|final|semi-final|quarter-final|1/16|1/8|1/4|1/2|group|leg [12]|liguilla`) for Stage 3a same-day regular-round deduplication (`'Clausura - Round 9'` vs `'9'`, 5 Liga Profesional prod pairs) and mirrors the name guard under `FOR UPDATE` lock; keeps `_PLAYOFF_ROUND_RE` untouched for Tier 5 & Stage 3a-2 Saudi. |
| **2B** | `PN-67` | `backend/vega/panna/reconcile.py` (`_is_aet_knockout_eligible`, `_aet_scores_compatible`, `_lineup_players_match_aet`, Stage 3b Pass 4 `knockout_aet_same_day`, `_execute_match_merges`, live `reconcile_matches` Pass 2b + Pass 4) | Handles knockout/cup/international AET score mismatches (Opta 90-min vs PitchAPI 120-min post-ET, strict monotonic increase) in BOTH `repair_duplicate_entities` Stage 3b (corroborated by `>= 5` matching players/shirts on each team or HT parity + `>= 3` each, re-verified under `FOR UPDATE` lock, cross-provider 5-table carve-out in `_find_fk_table_conflict` preserving PitchAPI columns via `coalesce`) AND live `reconcile_matches` (Pass 2b linking + Pass 4 post-ET score preservation & `home_score_90`/`away_score_90` backfill on initial link AND daily replays, 8 WC 2022 / WC 2026 / UEL prod pairs). |
| **2C** | `PN-68` | `backend/vega/panna/reconcile.py` (Stage 3c + `_execute_match_merges` + post-Stage-3c `unmatched_close`) | Allows Stage 3c Opta-vs-Opta past unplayed ghost merges (`not_started`/`postponed`, all scores NULL, 0 facts across all 27 tables) into `finished` counterparts in same edition/teams (`dd <= 1d`, non-friendly, `age_days >= 7`, `kickoff_at <= now() - 7d` when set) when BOTH have `round_id IS NULL` (re-verified under `FOR UPDATE` lock), preserving ghost Opta `provider_id` as `is_current=false` on keeper + `core.match_redirects` for 100% idempotent future Opta syncs (26 prod pairs); strictly preserves back-to-back played friendlies (`773126`/`773124`), recent `< 7d` unwithdrawn ghosts, and non-empty ghosts; moves `unmatched_close_pairs_count` audit after Stage 3c. |

---

## 2. Environment & Setup

- **Host**: macOS, Python 3.14 (`/Library/Frameworks/Python.framework/Versions/3.14/bin/python3`), `psycopg 3.3.4`, `pyarrow 24.0.0`.
- **Database Engine**: Local PostgreSQL 18.3 at `127.0.0.1:55483` (`postgres:postgres`).
- **Isolation**: Every PG test run creates a fresh disposable database prefixed `vega_v2_p2b_*`, applies all 197 migrations cleanly via `vega.store.migrate()`, executes under production least-privilege roles (`vega_collect` + `vega_calc`), and drops the database in `finally:`. Post-run check confirmed `0` leftover `vega_v2_p2b_*` databases.

---

## 3. Strict Tests-First Proof (RED -> GREEN)

### 3.1 Pre-Fix RED Run (before editing `ownership.py` / `reconcile.py`)

Command:
```bash
python3 -c "
import os, subprocess, sys, psycopg
admin_dsn = 'postgresql://postgres:postgres@127.0.0.1:55483/postgres'
db_name = 'vega_v2_p2b_red'
with psycopg.connect(admin_dsn, autocommit=True) as c:
    c.execute(f'DROP DATABASE IF EXISTS {db_name}')
    c.execute(f'CREATE DATABASE {db_name}')
env = os.environ.copy()
env['VEGA_V2_PANNADATA_E2E_DSN'] = f'postgresql://postgres:postgres@127.0.0.1:55483/{db_name}'
env['PYTHONPATH'] = 'backend:backend/tests'
try:
    sys.exit(subprocess.run([sys.executable, '-m', 'unittest', '-v', 'test_panna_phase2b_e2e'], env=env).returncode)
finally:
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS {db_name}')
"
```
Observed result before production edits: **6/6 FAIL, 0 ERROR, 0 SKIP** — every unit & PG 18.3 E2E test failed on the exact expected defect assertion (`Salah` matched `Shalabi`, `Á. Benítez` returned `None` instead of `False`, `hijacks_found=0` instead of `7`, `dobs_repaired=0` instead of `1`, `pitch_dup_matches_found=0` instead of `1`, `opta_vs_opta_matches_found=0` instead of `2`).

### 3.2 Post-Fix GREEN Runs (0 failures, 0 errors, 0 skips across all PG 18.3 Panna suites)

Exact rerun command for all PG 18.3 Panna suites + `test_panna.py` + non-PG Panna & identity unit suites:
```bash
python3 -c "
import os, subprocess, sys, psycopg
admin_dsn = 'postgresql://postgres:postgres@127.0.0.1:55483/postgres'
pg_suites = [
    ('vega_v2_p2b_green', 'VEGA_V2_PANNADATA_E2E_DSN', 'test_panna_phase2b_e2e'),
    ('vega_v2_p2b_own_r2', 'VEGA_V2_PANNADATA_E2E_DSN', 'test_panna_phase2_ownership_r2_e2e'),
    ('vega_v2_p2b_rec_r2', 'VEGA_V2_PANNADATA_E2E_DSN', 'test_panna_phase2_reconcile_r2_e2e'),
    ('vega_v2_p2b_native', 'VEGA_V2_PANNADATA_E2E_DSN', 'test_pannadata_native_e2e'),
    ('vega_v2_p2b_panna', 'VEGA_V2_PANNA_TEST_DSN', 'test_panna'),
]
for db_name, env_key, mod in pg_suites:
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS {db_name}')
        c.execute(f'CREATE DATABASE {db_name}')
    env = os.environ.copy()
    env[env_key] = f'postgresql://postgres:postgres@127.0.0.1:55483/{db_name}'
    env['PYTHONPATH'] = 'backend:backend/tests'
    try:
        r = subprocess.run([sys.executable, '-m', 'unittest', '-v', mod], env=env)
        assert r.returncode == 0, f'{mod} failed with {r.returncode}'
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS {db_name}')
"
PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_deploy test_panna_fargate_infra test_panna_infra
PYTHONPATH=backend:backend/tests python3 -m unittest -v test_normalize test_source_identity test_sources
```

### 3.3 Actual Executed Results (Round 2 — Post-Audit Hardening)

| Suite | Disposable DB / Mode | Executed | Passed | Failed | Skipped | Duration |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `test_panna_phase2b_e2e.py` (incl. 3 Round 2 regression tests) | PG 18.3 (`vega_v2_p2b_r2green`, dropped) | 9 | **9** | 0 | **0** | 36.9s |
| `test_panna_phase2_ownership_r2_e2e.py` | PG 18.3 (`vega_v2_p2b_r2_own`, dropped) | 20 | **20** | 0 | **0** | 255.4s |
| `test_panna_phase2_reconcile_r2_e2e.py` | PG 18.3 (`vega_v2_p2b_r2_rec`, dropped) | 22 | **22** | 0 | **0** | 196.5s |
| `test_pannadata_native_e2e.py` | PG 18.3 (`vega_v2_p2b_r2_nat`, dropped) | 15 | **15** | 0 | **0** | 92.7s |
| `test_panna.py` (Round 1; `loader.py` untouched in Round 2) | PG 18.3 (`vega_v2_p2b_panna`, dropped) | 55 | **55** | 0 | **0** | 127.5s |
| `test_panna_deploy`, `test_panna_fargate_infra`, `test_panna_infra` | Non-PG unit | 14 | **14** | 0 | **0** | <23s |
| `test_normalize`, `test_source_identity`, `test_sources` (pure tests) | Non-PG unit | 49 | **49** | 0 | 32 (DB-only classes not given sources DSN) | 0.02s |
| **Total Panna PG 18.3 + Panna non-PG** | — | **135** | **135** | **0** | **0** | — |

### 3.4 Round 2 Audit Closures (`#117` — 1 P0, 3 P1, 2 P2; 3/3 RED -> 3/3 GREEN)

Pre-fix RED run (`vega_v2_p2b_r2red`, dropped cleanly) reproduced every audit finding with **3/3 FAIL, 0 ERROR**:
- **P0-1 (`ownership.py`)**: Gated Pass 1 Mode B (`pitch_overlap_tiebreak`) on `not is_po_vs_po_p` so two distinct `PO_vs_PO` homonyms where `d_pid`'s PitchAPI+Opta matches contaminated `c_pid` NEVER detach `c_pid`'s valid `k_h` or merge `d_pid -> c_pid` in Pass 3 (`hijacks_po_detached=0`, `dual_pitchapi_merged=0`).
- **P1-1 (`ownership.py`)**: Added `require_full: bool = False` to `_pa_name_matches_bio` (enforced in Pass 1 Mode C & Pass 2 safety belt), limited the Pass 2 `ckv is False` override strictly to the `wrong_tm_homonym` shape (`pm_kh == 0 and tm_dob is not None and _pa_name_matches_bio(..., require_full=True)`), and explicitly cleared `_pass2_pitch_overlap_blocks` when `pm_kh > 0` and `cand_dob` agrees with `k_h.dob` while contradicting `k_v.dob`. Both `REPRO 3B-1` (abbreviated `'Á. Benítez'` 1996 vs `Ariel Benítez` 1999) and `REPRO 3B-2` (`David López` 1994 vs 2003) now purge all **8/8** contaminated rows cleanly.
- **P1-2 (`reconcile.py`)**: Replaced asymmetric `_tokens_match_injective` + blank-name accept in `_lineup_players_match_aet` with non-empty check + symmetric `_player_names_compatible(a_name, b_name, same_shirt=True, allow_skeleton=True)`. Live PG 18.3 WC 2022 QF Croatia-Brazil (`REPRO 3D-CROBRA`, unmerged full Opta names vs mononyms/initials) now merges cleanly (`matches_merged=1`, `(1, 1, 0, 0)`), and blank-name shirts return `False`.
- **P1-3 (`reconcile.py`)**: Rejected `"friendly"`/`"friendlies"` in `_is_aet_knockout_eligible`, rejected `pa_hht > opta_hs` / `pa_aht > opta_as` in `_aet_scores_compatible`, and gated `reconcile_matches` Pass 4 `preserve_aet_score` on `_aet_scores_compatible(...)`. Both `REPRO 3C-FRIENDLY` (`International Friendlies` `2-1` -> `1-1`, `h90/a90` stay `NULL`) and `REPRO 3C-NONAET90` (explicit `home_score_90=3, away_score_90=1` -> `2-1`) now update cleanly.
- **P2-1 (`reconcile.py`)**: Added optional plural `s?` to `_SAME_DAY_KNOCKOUT_ROUND_RE` (`play[\s-]?offs?`, `quarter[\s-]?finals?`, `semi[\s-]?finals?`, `finals?`), blocking `'Clausura - Playoffs'` while still merging `'Clausura - Round 9'` vs `'9'`.
- **P2-2 (`reconcile.py`)**: Added `if d_mid in loser_has_pitch_key: continue` inside Stage 3c `opta_vs_opta_superseded_ghost` locked verification under `FOR UPDATE`, verified via live concurrent PitchAPI-key insertion hook (`opta_vs_opta_matches_merged=0`).

Key assertions verified in `test_panna_phase2b_e2e.py`:
- **Ownership (`test_pn63_pn64_pn65_ownership_hijacks_aliases_and_pass2_safety_belt_e2e`)**:
  - Dry-run & live apply catch all **7/7** Pass 1 hijacks (`728` Salah, `25793` Ben Romdhane, `9331` Benítez, `44136` Hristo Ivanov keeping `'Hristo Ivanov'`, `30362` Prince Owusu, `11072` Hussein Ali, `13713` Gonzalo García detaching wrong 1983 TM key onto 1983 hijacker + logging `WRONG_HOMONYM_TM_DETACHED` + resetting `birth_date` to `2004-03-24`).
  - Pass 2 safety belt protects `4832` Ali Youssef & same-person Opta-cup alias (both merged cleanly by Pass 4: `dual_opta_aliases_merged=2`), plus `58004` Saud Zaid Al Bawardi and sub-threshold 2-match homonym (`0` rows lost).
  - Pass 2 purges **9/9** true contaminated rows across `56663` Anton Munukka (`1C_ANCH_kv`), `48569` A. Talal (`wpa=True`), and `63161` Ricardo Fernandes (twin).
  - Second run is 100% idempotent (`hijacks_repaired=0`, `contaminated_rows_purged=0`, `dual_opta_aliases_merged=0`).
- **Pass 5 `1D_DOB_kv` (`test_pn66_pass5_1d_dob_restoration_e2e`)**:
  - Dry-run & live apply restore `1/1` (`12409` Dejan Djokic `2002-08-01 -> 2000-09-26`) with `0` false positives on wrong-TM `1C_ANCH_kv`, uncontaminated player, and witness-DOB-mismatch player, preserving unrelated published `agg.player_match_grades.first_z`.
- **Stage 3a Liga Pro + Stage 3b & Live AET (`test_pn67_stage3a_ligapro_and_stage3b_live_aet_knockout_e2e`)**:
  - Stage 3a merges `1/1` Liga Pro (`'Clausura - Round 9'` vs `'9'`) while keeping `'Play-off Final'` vs `'Final'` separate.
  - Stage 3b merges `2/2` AET pairs (WC 2022 Final `3-3` vs `2-2`, UEL QF `3-1` vs `2-1`), preserving PitchAPI post-ET `home_score`/`away_score` & calibrated `lineup_players.position_id`/`pitch_x`, backfilling `home_score_90`/`away_score_90` & HT scores, migrating `opta_lineup_details` (22 rows) & `match_actions`, creating `core.match_redirects`, and blocking 0-lineup, regular-league, and non-monotonic controls.
  - Live `reconcile_matches` links WC 2026 Final (`1-0` vs `0-0`) without duplicating, preserves `1-0` & fills `home_score_90=0, away_score_90=0`, refuses regular-league score mismatch, preserves `3-3` on Stage 3b WC 2022 replay, and is 100% idempotent (`created=0, updated=0`) on subsequent replay.
- **Stage 3c Opta Past Unplayed Ghosts (`test_pn68_stage3c_opta_past_unplayed_ghosts_and_idempotency_e2e`)**:
  - Dry-run & live apply merge `2/2` (`Magyar Kupa` & `Slovenian Cup`, both `round_id IS NULL`, even with stale `opta_fixtures.parquet` still listing the ghost key), reduce `unmatched_close_pairs_count` from `5` to `3`, demote ghost `provider_id` to `is_current=false` on keeper + insert `core.match_redirects`, preserve back-to-back friendlies (`773126`/`773124`), recent `< 7d` ghost, and non-empty ghost, and remain 100% idempotent (`created=0, updated=0`) on subsequent Opta sync carrying both keys.

---

## 4. Production Diagnostic Verification Matrix (`prod_diag_r7_parsed.json`)

Evaluated updated production predicates directly against all sampled buckets and all 40 `unmatched_close_pairs` from `#106`:
- **Ownership (`DIAG_1B_*`)**:
  - All 9 hijacks/aliases cleanly separated (`728`, `25793`, `9331` -> Pass 1 Mode A; `44136`, `30362`, `11072` -> Pass 1 Mode B; `13713` -> Pass 1 Mode C; `4832` -> Pass 2 blocked / Pass 4 merge; `58004` -> Pass 2 blocked, 0 rows lost).
  - All 5 `1C_ANCH_kv` players, all 12 sampled `1D_DOB_kv` players, and twin `63161`: `p2_blk=False` (cleanly purged in Pass 2).
- **Close Pairs (`DIAG_2_CLOSE_40_ALL`, 40 total)**:
  - `2A_ok = 5/5` (Liga Profesional `Clausura - Round 9/10` vs `9/10`)
  - `2B_ok = 8/8` (WC 2022 + WC 2026 + UEL AET knockouts)
  - `2C_ok = 26/26` (Magyar Kupa / Slovenian Cup / FA Cup / Chatham Cup past unplayed `round_id IS NULL` ghosts)
  - `kept_friendly = 1/1` (`International Friendlies` Trinidad and Tobago vs Guyana, `dd=2`, both `finished`)
  - `other = 0`

---

## 5. Remaining Limitations / Follow-Ups

- `test_panna_s1.py` (S1 pilot arbitration tests, untouched by Phase 2b) was not run with `VEGA_V2_PANNA_S1_TEST_DSN` because S1 tables/code were not modified.
- Live RDS read-only dry-run validation on production is explicitly out of scope for `phase2b-builder` (never touch prod RDS) and will be executed separately after PR review/merge.
