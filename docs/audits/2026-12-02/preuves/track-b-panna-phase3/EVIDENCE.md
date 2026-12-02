# Track B Verification Evidence — PannaData Integrity & Phase 3 Cleanup (`PN-73`..`PN-83`)

- **Branch:** `fix/panna-data-integrity-and-phase3`
- **Base:** `origin/main@eabf75917ca5d77aceeb52d9caaab25c38193594` (includes Track C `PR #361 @ 72a63d97` and Track A `PR #362 @ eabf7591`)
- **Date:** `2026-12-02` (Round 15 Final Hardening after `@panna-data-verifier` `#299` Round 14 adversarial audit)
- **SQL Migrations Added:** `0` (strictly zero schema migrations)
- **Database Environment:** Disposable local PostgreSQL 18.3 (`postgresql://postgres@127.0.0.1:55483/vega_v2_tb_*`, dropped in `finally:`; dedicated local repo test DBs where enforced by existing test guards; production RDS untouched)
- **Runtimes:** Python `3.14` (`/Library/Frameworks/Python.framework/Versions/3.14/bin/python3` with `psycopg` + `pyarrow`), Node `v26.4.0`

---

## 1. Scope & File Ownership Summary

All 11 Track B items from `phase3_and_track3_design.md` (`OP-02`..`OP-05`, `P1-11` + `F06`/`F07`/`F17`, and Residuals `#1`..`#6`) plus all **26 Round 1 Adversarial Audit findings (`9 P0 + 12 P1 + 5 P2`)** are implemented strictly inside the Track B file boundary (plus CLI mode wiring into `backend/vega/panna/__main__.py` after Track C merged to `origin/main@72a63d97`):

| Item | Failure Mode | Files Modified |
| :--- | :--- | :--- |
| `OP-02` + `F17` | `PN-79` | `backend/vega/panna/catalog.py`, `backend/vega/panna/ingest.py`, `backend/vega/panna/ownership.py`, `backend/vega/xg.py` |
| `OP-03` | `PN-80` | `backend/vega/panna/ingest.py`, `backend/vega/panna/ownership.py`, `backend/vega/panna/sync.py`, `backend/vega/xg.py`, `backend/api/src/routes/match-details.mjs` |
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

1. **Round 1 (Initial Track B Implementation):**
   - `PN-73`..`PN-83` documented first in `backend/vega/panna/FAILURE_MODES.md` (Section 15).
   - 9 PG 18.3 E2E tests (`test_panna_phase3_and_track3_e2e.py`) and Node `/shots` ETag test (`shots-etag.test.mjs`) verified **RED** before implementation (`9/9` + `1/1` failing).
2. **Round 2 (Adversarial Audit Hardening — `9 P0 + 12 P1 + 5 P2`):**
   - Replaced `_FakeReepIndex` with `_make_real_reep_index` returning a genuine `ReepIndex` (`reep.py:257`, 3-tuple `resolve_1to1_detailed`).
   - Added 6 comprehensive Round 2 adversarial PG 18.3 E2E test suites (`test_r2_p0_2_and_p0_3_*` .. `test_r2_p1_3_p2_1_*`) covering all 9 P0, 12 P1, and 5 P2 findings; verified **RED** against `4f0c0fab` before applying Round 2 fixes.
3. **Round 3 (Round 2 Adversarial Audit Hardening — `4 P0 + 10 P1 + 3 P2`):**
   - Added 3 targeted Round 3 adversarial PG 18.3 E2E test suites (`test_r3_p0_1_p0_3_p0_4_*`, `test_r3_p0_2_p1_1_p1_2_*`, `test_r3_p1_3b_p1_4b_p1_8a_*`) covering all 17 `#249` findings; verified **RED** (`3/3` failed) against `60874145`, then verified **GREEN** (`320/320` PASS, `0` skips).
4. **Round 4 (Round 3 Adversarial Audit Hardening — `3 P0 + 10 P1 + 0 P2`):**
   - Added targeted Round 4 adversarial PG 18.3 E2E suite (`test_r4_final_13_audit_fixes_e2e`) covering all 13 `#254` findings (`R3-P0-1..3`, `R3-P1-1..10`); verified **RED** against `e3bd6efd`, then verified **GREEN** (`321/321` PASS, `0` skips).
5. **Round 5 (Round 4 Adversarial Audit Hardening — `1 P0 + 5 P1 + 1 P2`):**
   - Added targeted Round 5 adversarial PG 18.3 E2E suite (`test_r5_final_7_audit_fixes_e2e`, `20a..20g`) covering all 7 `#259` findings (`R4-P0-1`, `R4-P1-1..5`, `R4-P2-1`); verified **RED** (`AssertionError: [4] != []`) against `e0b9f540`, then verified **GREEN** (`322/322` PASS, `0` skips).
6. **Round 6 (Round 5 Adversarial Audit Hardening — `1 P0 + 2 P1 + 1 P2`):**
   - Added targeted Round 6 adversarial PG 18.3 E2E suite (`test_r6_final_4_audit_fixes_e2e`, `21a..21d`) covering all 4 `#263` findings (`R5-P0-1`, `R5-P1-1`, `R5-P1-2`, `R5-P2-1`); verified **RED** (`AssertionError: 1 != 0`) against `a1a1dc3e`, then verified **GREEN** (`323/323` PASS, `0` skips).
7. **Round 7 (Round 6 Adversarial Audit Hardening — `1 P0 + 2 P1 + 0 P2`):**
   - Added targeted Round 7 adversarial PG 18.3 E2E suite (`test_r7_final_3_audit_fixes_e2e`, `22a..22c`) covering all 3 `#267` findings (`R6-P0-1`, `R6-P1-1`, `R6-P1-2`); verified **RED** (`AssertionError: [('competition_season', None, None, 2)] != [('team_season', None, 1, 2)]`) against `9431a0ee`, then verified **GREEN** (`324/324` PASS, `0` skips).
8. **Round 8 (Round 7 Adversarial Audit Hardening — `1 P0 + 2 P1 + 0 P2`):**
   - Added targeted Round 8 adversarial PG 18.3 E2E suite (`test_r8_final_3_audit_fixes_e2e`, `23a..23b`) + updated `22a` for both clubs, covering all 3 `#270` findings (`R7-P0-1`, `R7-P1-1`, `R7-P1-2`); verified **RED** (`failures=2`) against `591e040f`, then verified **GREEN** (`325/325` PASS, `0` skips).
9. **Round 9 (Round 8 Adversarial Audit Hardening — `1 P0 + 3 P1 + 0 P2`):**
   - Added targeted Round 9 adversarial PG 18.3 E2E suite (`test_r9_final_4_audit_fixes_e2e`, `24a..24d`) covering all 4 `#274` findings (`R8-P0-1`, `R8-P1-1`, `R8-P1-2`, `R8-P1-3`); verified **RED** (`AssertionError: [('competition_season', None, None, 2)] != [('player_season', 5, 1, 2)]`) against `4caa12f4`, then verified **GREEN** (`326/326` PASS, `0` skips).
10. **Round 10 (Round 9 Adversarial Audit Hardening — `1 P0 + 2 P1 + 0 P2`):**
    - Added targeted Round 10 adversarial PG 18.3 E2E suite (`test_r10_final_3_audit_fixes_e2e`, `25a..25c`) covering all 3 `#277` findings (`R9-P0-1`, `R9-P1-1`, `R9-P1-2`); verified **RED** (`AssertionError: True is not false : Legacy pre-R9 sweep:/reep_stub: rows MUST NEVER promote to competition_season! got [('competition_season', None, None, 2)]`) against `a19137fa`, then verified **GREEN** (`327/327` PASS, `0` skips).
11. **Round 11 (Round 10 Adversarial Audit Hardening — `0 P0 + 2 P1 + 0 P2`):**
    - Added targeted Round 11 adversarial PG 18.3 E2E suite (`test_r11_final_2_audit_fixes_e2e`, `26a..26b`) covering both `#282` findings (`R10-P1-1`, `R10-P1-2`); verified **RED** (`AssertionError: ('player_season', 7, 2, 2) not found in [('player_season', 6, 1, 2)]`) against `5ef5f791`, then verified **GREEN** (`328/328` PASS, `0` skips).
12. **Round 12 (Round 11 Adversarial Audit Hardening — `0 P0 + 2 P1 + 0 P2`):**
    - Added targeted Round 12 adversarial PG 18.3 E2E suite (`test_r12_final_2_audit_fixes_e2e`, `27a..27b`) covering both `#286` findings (`R11-P1-1`, `R11-P1-2`); verified **RED** (`AssertionError: [] != [(4, 1, 9)] : Deleted explicit edition 999999 MUST NEVER wipe surviving sibling edition ed_b`) against `9d1303fa`, then verified **GREEN** (`329/329` PASS, `0` skips).
13. **Round 13 (Round 12 Adversarial Audit Hardening — `0 P0 + 1 P1 + 2 P2`):**
    - Added targeted Round 13 adversarial PG 18.3 E2E suite (`test_r13_final_3_audit_fixes_e2e`, `28a..28c`) covering all 3 `#289` findings (`R12-P1-1`, `R12-P2-1`, `R12-P2-2`); verified **RED** (`AssertionError: 1 != 0 : Explicit-edition journal (ed_4, 2025) MUST NOT suppress edition-less journal (eds=[], 2025) purging ed_5!`) against `165b9b3a`, then verified **GREEN** (`330/330` PASS, `0` skips).
14. **Round 14 (Round 13 Adversarial Audit Hardening — `0 P0 + 1 P1 + 1 P2`):**
    - Added targeted Round 14 adversarial PG 18.3 E2E suite (`test_r14_final_2_audit_fixes_e2e`, `29a..29b`) covering both `#294` findings (`R13-P1-1`, `R13-P2-1`); verified **RED** (`AssertionError: [] != [(5, 2, 1)] : Pre-discovered ed_5 MUST be purged while concurrently published ed_6 survives untouched!`) against `07f2b1b8`, then verified **GREEN** (`331/331` PASS, `0` skips).
15. **Round 15 (Round 14 Adversarial Audit Hardening — `0 P0 + 2 P1 + 2 P2`):**
    - Added targeted Round 15 adversarial PG 18.3 E2E suite (`test_r15_final_4_audit_fixes_e2e`, `30a..30d`) covering all 4 `#299` findings (`R14-P1-1`, `R14-P1-2`, `R14-P2-1`, `R14-P2-2`); verified **RED** (`AssertionError: ('player_season', 6, 2, 5) not found in [] : R14-P1-1: agg.* discovery MUST run BEFORE core discovery so ed_6 is ALWAYS queued in ops.dirty_scopes!`) against `105aed13`, then verified **GREEN** (`332/332` PASS, `0` skips).

---

## 3N. Round 14 Audit Resolution Matrix (`0 P0 + 2 P1 + 2 P2` = 4/4 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R14-P1-1** | Swapped Pass 6 pre-purge discovery order in `ownership.py` so `agg_player_targets` runs **FIRST** (on `agg_target`) and `core.matches` JOIN `(PMS U LP U PMA)` runs **SECOND** (on `conn`). Because `calculator.py` publishes `agg.*` strictly after `core` commits, any concurrently published edition observed by Step 1 (`agg.*`) already has its backing `core` appearance committed and is 100% observed by Step 2 (`core`) and queued in `dirty_player_scopes`, closing the race window where a new edition could be deleted without a rebuild. | `test_r15_final_4_audit_fixes_e2e` (30a) + `test_r14_final_2_audit_fixes_e2e` (29a) |
| **R14-P1-2** | Isolated `checkpoint_refresh_seasons` strictly for `pass6:discovered_eds` `j_seasons`, merged-loser pre-purge `discovered_seasons` (incl. cohort-only `agg.player_percentiles` via `agg.cohorts`), and Step 2b/Step 3 merged-loser deleted seasons, merging `checkpoint_refresh_seasons` into `affected_seasons` strictly AFTER the `agg_player_targets` loop (right before `mids_to_bump`) so unrelated historical seasons NEVER widen `cohort_id` fallback `cur_aff_seasons`. Also mapped `row_ps` through `merged_root_map` into `fact_changed_pid_seasons` for scoped journals with `entry_p_scopes` so merged-player scoped journals hit the exact `live_pid_seasons_list` predicate. | `test_r15_final_4_audit_fixes_e2e` (30b) + `test_panna_phase2c_e2e` (8/8) |
| **R14-P2-1** | Collected `merged_ed_only_ids` from the `elif has_cs_d:` branch (edition-only tables without `season_id`, e.g. `agg.round_season_race`) during pre-purge merged-loser discovery and resolved `SELECT DISTINCT season_id FROM core.competition_seasons WHERE id = ANY(%s) AND season_id IS NOT NULL` on `conn` into `discovered_seasons` + `checkpoint_refresh_seasons`, durably persisting `seasons` in `pass6:discovered_eds` before any `agg_target` repoint/delete chunk. | `test_r15_final_4_audit_fixes_e2e` (30c) |
| **R14-P2-2** | Hoisted `split_guard_by_from` loading (`fact_migrated_pm` + pending `grade_first_z_split_conflict:*` reviews in `ops.identity_review`) right above Pass 6 pre-purge discovery, and applied the exact Step 2b `AND NOT EXISTS (... sp.first_z IS DISTINCT FROM g.first_z)` exclusion when scanning `agg.player_match_grades` so retained protected `first_z` grades are skipped on subsequent runs (true 0-op idempotent reruns with zero spurious `pass6:discovered_eds` writes or historical match bumps). | `test_r15_final_4_audit_fixes_e2e` (30d) + `test_panna_phase2c_e2e` (8/8) |

---

## 3M. Round 13 Audit Resolution Matrix (`0 P0 + 1 P1 + 1 P2` = 2/2 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R13-P1-1** | Eliminated BOTH blind `WHERE (player_id, season_id) IN uncovered_full_ps` deletes on `competition_season_id`-bearing tables in Pass 6 (`ownership.py`). Pre-purge discovery captures exact `(pid, tid, ed)` into `discovered_edless_pte` and `(pid, ed)` into `discovered_edless_pe` from `core.matches` JOIN `(PMS U LP U PMA)` AND every non-special `competition_season_id`-bearing `agg.*` table, merges them into `live_player_scopes_list` / `live_pid_eds_list` (keeping `dirty_player_scopes` strictly live-only), and deletes ONLY pre-discovered exact targets — protecting concurrently published editions/clubs 100%. | `test_r14_final_2_audit_fixes_e2e` (29a) + `test_r13_final_3_audit_fixes_e2e` (28a, 28b) |
| **R13-P2-1** | Tracked `prev_discovered_seasons` + `already_journaled_seasons` in `parsed_pending` pre-parse, extended merged-loser pre-purge discovery across ALL `agg_player_targets` having `competition_season_id` OR `season_id` (collecting `discovered_seasons` into `affected_seasons`), and durably persisted both `eds` and `seasons` into `pass6:discovered_eds` (`pids=()`, `scoped_only=True`) before any `agg_target` delete chunk so a post-purge crash still bumps finished historical league matches (`worker.due_seasons()`) on retry. | `test_r14_final_2_audit_fixes_e2e` (29b) + `test_panna_phase2c_e2e` (8/8) |

---

## 3L. Round 12 Audit Resolution Matrix (`0 P0 + 1 P1 + 2 P2` = 3/3 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R12-P1-1** | Removed `ed_to_season_full` and `covered_full_pid_seasons` subtraction in Pass 6 (`ownership.py`), computing `uncovered_full_ps = sorted((p, s) for p, s in editionless_full_pid_seasons if p not in merged_root_map)` directly so an explicit-edition full journal never suppresses an independent edition-less journal for the same `(player_id, season_id)`, and guarded core-discovered `dirty_player_scopes` with `if ed_i not in dirty_eds_full:` to avoid redundant `'player_season'` rows for editions already queued as `'competition_season'`. | `test_r13_final_3_audit_fixes_e2e` (28a) + `test_r12_final_2_audit_fixes_e2e` (27a, 27b) |
| **R12-P2-1** | Generalized zero-fact `competition_season_id` discovery in Pass 6 (`ownership.py`) across ALL `competition_season_id`-bearing tables in `agg_player_targets` on `agg_target` for BOTH `uncovered_full_ps` (when `"season_id" in tcols`) AND `merged_pids_all` (chunked by `p6_chunk_sz`), ensuring every purged edition bumps `ops.resource_versions`. | `test_r13_final_3_audit_fixes_e2e` (28b) |
| **R12-P2-2** | Moved `uncovered_full_ps` + `discovered_ed_ids` discovery strictly BEFORE the first `agg_target` mutation chunk in Pass 6 (`ownership.py`), tracked `prev_discovered_eds` + `already_journaled_eds`, and durably persisted any not-yet-journaled `discovered_ed_ids` to `pass6:discovered_eds` (`scoped_only=True`) on `conn` BEFORE deleting any `agg_target` rows so a post-purge crash still bumps `ops.resource_versions` on retry and clears `pass6:discovered_eds` atomically. | `test_r13_final_3_audit_fixes_e2e` (28c) + `test_panna_phase2c_e2e` (8/8) |

---

## 3K. Round 11 Audit Resolution Matrix (`0 P0 + 2 P1 + 0 P2` = 2/2 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R11-P1-1** | Added `editionless_full_pid_seasons` tracked strictly at Pass 1–4 (`if not eff_eds_tx` / `if not l_eds`) and Pass 6 journal-parse time using pre-resolved `all_ns_ed_seasons` (`core.competition_seasons` for all non-scoped `j_eds`). A non-scoped journal row adds `(jp, js)` to `editionless_full_pid_seasons` ONLY when `not j_eds` OR `all(je in all_ns_ed_seasons for je in j_eds)` with `js not in row_ed_seasons`; any row naming a deleted edition keeps its exact `fact_changed_pid_eds_full` boundary and NEVER widens into surviving sibling editions of the same season. | `test_r12_final_2_audit_fixes_e2e` (27a) + `test_panna_phase2_ownership_r2_e2e` (20/20) |
| **R11-P1-2** | Computed `uncovered_full_ps` strictly from `editionless_full_pid_seasons` minus `covered_full_pid_seasons` inside the `can_del_agg` Pass 6 block BEFORE computing `live_player_scopes_list`/`live_pid_eds_list` and final enqueue. When non-empty: (1) queries `core.matches` joined to `(PMS UNION ALL LP UNION ALL PMA)` on `(player_id, season_id)` to add live `(ed, root_pid, tid)` to `dirty_player_scopes` (surgical `'player_season'` rebuild in `ops.dirty_scopes`, never `'competition_season'`) and `ed` to `dirty_eds_all`; (2) queries `agg.player_season_stats` + `agg.player_list_editions` on `agg_target` to add zero-fact purged editions to `dirty_eds_all` so `ops.resource_versions` invalidates cleanly before clearing the journal. | `test_r12_final_2_audit_fixes_e2e` (27b) + `test_r11_final_2_audit_fixes_e2e` (26b) |

---

## 3J. Round 10 Audit Resolution Matrix (`0 P0 + 2 P1 + 0 P2` = 2/2 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R10-P1-1** | Replaced match-wide `covered_mids` / `matched_ed_tids` / `if not entry_p_scopes:` short-circuits in Pass 6 legacy scoped journal derivation (`ownership.py`) with per-`(match_id, root_pid)` (`covered_mid_pids`), per-`(ed, root_pid, tid)` (`matched_ed_pid_tids`, queried on exact `(ed, pid, tid)` tuples per uncovered `(mid, root_pid)`), and per-`(ed, root_pid)` (`covered_ed_roots` in the `not j_mids` branch) tracking; also added derived `entry_p_scopes` canonical roots to `fact_changed_pids` so merged-only `j_pids` still trigger scoped live cleanup. | `test_r11_final_2_audit_fixes_e2e` (26a) + `test_panna_phase2_ownership_r2_e2e` (20/20) |
| **R10-P1-2** | Resolved `ed_to_season_full` once from `core.competition_seasons` for `live_pid_eds_full_list` and computed `(p, s)`-keyed `uncovered_full_ps = [(p, s) for p, s in live_pid_seasons_full_list if (p, s) not in covered_full_pid_seasons]`. In Pass 6 live-player purge on `competition_season_id + team_id` tables (`agg.player_season_stats`, `agg.player_list_teams`, `agg.player_award_honours`), deleted `live_player_scopes_list` first, `live_pid_eds_full_list` by `(player_id, competition_season_id)` second (never widening into untouched clubs in other editions of the same `season_id`!), and `uncovered_full_ps` by `(player_id, season_id)` third; reused `(p, s)`-keyed `uncovered_full_ps` on edition-only tables so multi-season full journals without `eds` in one season are never shadowed by another season's `eds`. | `test_r11_final_2_audit_fixes_e2e` (26b) + `test_panna_phase2_ownership_r2_e2e` (20/20) |

---

## 3I. Round 9 Audit Resolution Matrix (`1 P0 + 2 P1 + 0 P2` = 3/3 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R9-P0-1** | Pass 6 (`ownership.py`) classifies `is_scoped_asset = bool(data.get("scoped_only")) or str(asset_name).startswith(("sweep:", "reep_stub:", "phantom_pms:"))`, NEVER adds `j_eds` to `dirty_eds_full` for scoped assets, hoists `merged_root_map` before journal loading, and for legacy pre-R9 scoped rows missing stored `player_scopes`/`team_scopes`, derives exact `'player_season'` scopes from `core.player_match_stats UNION ALL core.lineup_players UNION ALL core.player_match_advanced` (plus `agg.player_season_stats` club pinpoint for already-purged `phantom_pms:` rows) and `'team_season'` fallback from `core.matches(home_team_id, away_team_id)` for uncovered edge-only matches. | `test_r10_final_3_audit_fixes_e2e` (25a) + `test_panna_phase2_ownership_r2_e2e` (20/20) |
| **R9-P1-1** | Tracked full-edition Phase 2 targets (`fact_changed_pids_full`, `fact_changed_pid_seasons_full`, `fact_changed_pid_eds_full`) separately from scoped-only targets (`dirty_player_scopes`, `fact_changed_pid_eds`). Reordered Pass 6 live-player purge specificity (`ownership.py`) to check `competition_season_id + team_id` (`agg.player_season_stats`, `agg.player_list_teams`, `agg.player_award_honours`) FIRST — purging scoped entries strictly by `(player_id, team_id, competition_season_id)` so unaffected clubs in the same edition & other editions in `season_id` remain 100% preserved — and `competition_season_id` without `team_id` (`agg.player_list_editions`, `agg.player_list_positions`, `agg.player_grade_editions`) SECOND by `(player_id, competition_season_id)` before `season_id`. | `test_r10_final_3_audit_fixes_e2e` (25b) + `test_panna_phase2_ownership_r2_e2e` (20/20) |
| **R9-P1-2** | Extended `_copy_upsert` (`ingest.py`) with optional `returning_col` / `changed_out` returning only actually-inserted/modified keys via `ON CONFLICT ... DO UPDATE ... WHERE (...) IS DISTINCT FROM (...) RETURNING match_id`. In `load_xmetrics`, captured `upsert_changed_mids` from BOTH `opta_rows` and `pitch_preserve_rows`, unioned `changed_tms_mids = sorted(upsert_changed_mids | reconciled_mids)` outside `if live_opta_touched:`, and fed it to the in-tx invalidation block (`core.matches.revision`, both clubs' `'team_season'` in `ops.dirty_scopes`, and `ops.resource_versions`) — while identical / preserved no-op replays produce `0` writes. | `test_r10_final_3_audit_fixes_e2e` (25c) + `test_pannadata_native_e2e` (15/15) |

---

## 3H. Round 8 Audit Resolution Matrix (`1 P0 + 3 P1 + 0 P2` = 4/4 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R8-P0-1** | Added `scoped_only`, `player_scopes`, and `team_scopes` to `_record_agg_pending_tx` (`ownership.py`) and passed `scoped_only=True` + scoped tuples from `_sweep_residual_unindexed_refs`, `merge_reep_zero_fact_stubs`, and `purge_phantom_pms`; separated `dirty_eds_full` from `dirty_eds_all` across Passes 1–6 (and `sweep_out`), and extended `_bump_invalidation_tx` with `dirty_eds` so Pass 6 replays scoped Phase 3 journal rows strictly as `'player_season'`/`'team_season'` (never promoting to `'competition_season'`) while preserving Phase 2 Pass 1–4 compatibility in one universal lock-ordered statement. | `test_r9_final_4_audit_fixes_e2e` (24a) + `test_panna_phase2_ownership_r2_e2e` (20/20) |
| **R8-P1-1** | Added `UNION SELECT match_id, team_id FROM core.player_match_advanced` to both `_sweep_residual_unindexed_refs` and `merge_reep_zero_fact_stubs` scope lookups so advanced-only appearances resolve `'player_season'` scopes cleanly. | `test_r9_final_4_audit_fixes_e2e` (24b) |
| **R8-P1-2** | Dropped the non-NULL filter from `load_xmetrics` (`ingest.py`) `base` CTE (`WHERE t.period = 'all'`) and checked `((xg IS NULL) <> (sh_xg IS NULL))` / `((xgot IS NULL) <> (sh_xgot IS NULL))` so `NULL -> known shot sum` converges cleanly to exact `core.shots` totals. | `test_r9_final_4_audit_fixes_e2e` (24c) |
| **R8-P1-3** | Added `RETURNING t.match_id` to `load_xmetrics` (`ingest.py`) Opta-only shot reconciliation and, when rows change, bumped `core.matches.revision`, enqueued `'team_season'` in `ops.dirty_scopes` for BOTH participating clubs `(ed, htid)` and `(ed, atid)` (ordered `(ed, tid)`), and bumped `ops.resource_versions` in the same locked tx. | `test_r9_final_4_audit_fixes_e2e` (24d) |

---

## 3G. Round 7 Audit Resolution Matrix (`1 P0 + 2 P1 + 0 P2` = 3/3 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R7-P0-1** | Extended `_bump_invalidation_tx` (`ownership.py`) with optional `player_scopes` (`(ed, pid, tid)`) and `team_scopes` (`(ed, tid)`) inserted in `store.dirty_scope_order` (`(ed, kind, pid or 0, tid or 0)`) before `ops.resource_versions`; updated `purge_phantom_pms`, `merge_reep_zero_fact_stubs`, and `_sweep_residual_unindexed_refs` to pass `queue_dirty=False, player_scopes=..., team_scopes=...` (zero `'competition_season'` enqueues while preserving pre-existing Phase 2 Pass 1–6 callers). | `test_r8_final_3_audit_fixes_e2e` (23a) + `test_panna_phase2_ownership_r2_e2e` (20/20) |
| **R7-P1-1** | `repair_zeroed_team_xmetrics` (`reconcile.py`) returns `(t.match_id, c.competition_season_id, c.home_team_id, c.away_team_id)` and enqueues `'team_season'` for BOTH participating clubs so opponent `xpts`, `against_xg`, and `keeper_xgot_against` recompute cleanly. | `test_r7_final_3_audit_fixes_e2e` (22a) |
| **R7-P1-2** | `load_xmetrics` (`ingest.py`) computes exact shot sums (`sh_xg`, `sh_xgot`) per `(season_id, match_id, team_id)` when 0 non-NULL `opta_player_xmetrics` rows exist for that column, converging stale `t.xg`/`t.xgot` to exact shot totals (or `NULL` when 0 shots, untouched when already equal within `1e-4` like shot-backed opponent `0.85`/`1.15`). | `test_r7_final_3_audit_fixes_e2e` (22b, 22c) + `test_r8_final_3_audit_fixes_e2e` (23b) |

---

## 3F. Round 6 Audit Resolution Matrix (`1 P0 + 2 P1 + 0 P2` = 3/3 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R6-P0-1** | Replaced all remaining unconditional `'competition_season'` `ops.dirty_scopes` enqueues with scoped invalidation (never triggering `STANDINGS_STALE_SQL`): `repair_zeroed_team_xmetrics` (`reconcile.py`) -> `'team_season'` `(ed, tid)`, `repair_opta_over11_starters` (`reconcile.py`) -> `'player_season'` `(ed, pid, tid)`, and `_bump_shots_invalidation_tx` (`ingest.py`) -> `'team_season'` `(ed, tid)` for participating home/away clubs. Every remaining `'competition_season'` write in Track B is strictly gated by `filter_safe_rebuild_editions`. | `test_r7_final_3_audit_fixes_e2e` (22a) + `test_pn80` |
| **R6-P1-1 + R6-P1-2** | Unified `load_xmetrics` (`ingest.py`) Opta-only stale-team xG reset over all `touched_xm_matches`: resets `xg`, `npxg`, and `xgot` **independently** ONLY when `NOT EXISTS` a non-NULL `core.opta_player_xmetrics` row for that column **AND** (for `xg`/`xgot`) `NOT EXISTS` a non-NULL `core.shots` row for `(season_id, match_id, team_id)`, preserving shot-backed opponent `xg`/`xgot` while making non-NULL `A -> B` reassignments and `NULL`-team replays 100% crash-idempotent across retries (never touching PitchAPI-linked matches). | `test_r7_final_3_audit_fixes_e2e` (22b, 22c) |

---

## 3E. Round 5 Audit Resolution Matrix (`1 P0 + 2 P1 + 1 P2` = 4/4 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R5-P0-1** | Removed unconditional `INSERT INTO ops.dirty_scopes(scope_kind='competition_season', ...)` from `unfreeze_unplayed_dual_matches` (`reconcile.py`) so unfreezing unplayed/suspended/in-play dual fixtures never triggers `calculator.STANDINGS_STALE_SQL` wipes (`ops.resource_versions` invalidates caches cleanly). | `test_r6_final_4_audit_fixes_e2e` (21a) |
| **R5-P1-1** | `filter_safe_rebuild_editions` (`reconcile.py`) fails closed (`return []`) whenever `agg.standings` cannot be inspected (`not can_read_agg`), eliminating collector-only fallback blind spots. | `test_r6_final_4_audit_fixes_e2e` (21b) |
| **R5-P1-2** | `load_xmetrics` (`ingest.py`) tracks `null_clear_matches[(sid, vmid)]` for every match receiving any `team_id IS NULL` or all-NULL `(xg, npxg, xgot)` row and runs a crash-idempotent Opta-only `core.team_match_stats` reset (`NOT EXISTS` active `opta_player_xmetrics`) inside the locked chunk tx (never touching PitchAPI-linked matches). | `test_r6_final_4_audit_fixes_e2e` (21c) |
| **R5-P2-1** | Wrapped `repair_stranded_merged_pfo` (`ownership.py`) per-candidate transactions in bounded 2-attempt `(DeadlockDetected, SerializationFailure)` retry (deferring `summary["repaired"] += 1` until after commit and marking `status="incomplete"` + `skipped += 1` if retries exhaust). | `test_r6_final_4_audit_fixes_e2e` (21d) |

---

## 3D. Round 4 Audit Resolution Matrix (`1 P0 + 5 P1 + 1 P2` = 7/7 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R4-P0-1** | `filter_safe_rebuild_editions` (`reconcile.py`) rejects any edition still holding a finished regular/group `core.matches` referencing a merged team (`th.merged_into IS NOT NULL OR ta.merged_into IS NOT NULL`, checked on `conn`), resolves `s.team_id` via cycle-safe `WITH RECURSIVE` active root (`merged_into IS NULL`) without `OR s.team_id` M+S double-counting, and fails closed on the collector-only fallback (`not can_read_agg`) unless `core.standings_official` exists, has `>= 1` row for `ed_id`, and every row is 100% covered via the same recursive-root rule. | `test_r5_final_7_audit_fixes_e2e` (20a) |
| **R4-P1-1** | `_cleanup_wrong_homonym_tm_history_tx` (`ownership.py`) locks `core.player_transfers` (`ORDER BY id FOR UPDATE`) before coalescing, copying `core.player_transfer_absences`, and deleting `f`, and locks + coalesces `competition_id`, `season_year`, `as_of = greatest(...)`, and `absent_since` on `core.player_suspensions`; `repair_stranded_merged_pfo` locks `core.player_fact_observations` in global PK order (`ORDER BY source, source_player_id FOR UPDATE`) before reading DOBs for cutoff checks. | `test_r5_final_7_audit_fixes_e2e` (20b) |
| **R4-P1-2** | `_sweep_residual_unindexed_refs` (`ownership.py`) tracks `out["errors"]` across BOTH the `entity_names` and match-fact sweeps (updating `summary["pairs_skipped_on_error"]` and `summary["status"] = "incomplete"` safely via `.get(...)`); both `merge_reep_zero_fact_stubs` and `repair_phase3_cleanup` (`reconcile.py`) propagate sweep errors into `"status": "incomplete"`. | `test_r5_final_7_audit_fixes_e2e` (20c) |
| **R4-P1-3** | Added `'suspended'` to `reconcile_matches` `preserve_source` (`reconcile.py`), `unfreeze_unplayed_dual_matches` (discovery, under-lock recheck, and `UPDATE core.matches`), and `Store` `_LIFECYCLE_FORWARD` + `allow_schedule_update` (`store.py`, keeping `allow_live_scores` strictly `incoming_status in ("in_play", "finished")`). | `test_r5_final_7_audit_fixes_e2e` (20d) |
| **R4-P1-4** | `catalog.discover_github_assets` preserves raw non-empty `digest` (never turning malformed `"sha256:"` into `None`); `sync._asset_is_current` validates `sha256` BEFORE checking stored `row[1]` and returns `False` whenever `sha256` is supplied while stored `asset_sha256` is `NULL` (never falling through to timestamp equality). | `test_r5_final_7_audit_fixes_e2e` (20e) |
| **R4-P1-5** | `load_xmetrics` (`ingest.py`) captures prior non-NULL `(season_id, match_id, team_id)` rows in `core.opta_player_xmetrics` before upsert (plus intra-file team revocations/NULLs) and, on Opta-owned matches ONLY (`vmid in opta_owned_mids`, verified under current-key match lock), resets stale `core.team_match_stats` `xg/npxg/xgot` to `NULL` when no non-NULL `opta_player_xmetrics` contributor remains. | `test_r5_final_7_audit_fixes_e2e` (20f) |
| **R4-P2-1** | `purge_phantom_pms` (`ownership.py`) checks `if has_unknown_mins:` BEFORE `elif raw_played_mins > 0:` so a dual-key candidate with both positive and `NULL` `minsPlayed` keys fails closed (`skipped_unattested += 1`). | `test_r5_final_7_audit_fixes_e2e` (20g) |

---

## 3C. Round 3 Audit Resolution Matrix (`3 P0 + 10 P1 + 0 P2` = 13/13 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R3-P0-1** | `purge_phantom_pms` (`ownership.py`) tracks `unknown_mins_by_omid[omid].add(opid)` on `mins_v is None` (and excludes `corrupt_omids` with empty `opid`), skipping mixed-match candidates with `minsPlayed=NULL` as `skipped_unattested`. | `test_r4_final_13_audit_fixes_e2e` (19a) |
| **R3-P0-2** | `purge_orphan_match_forecasts`, `_can_delete_agg`, and `xg.prune_orphan_shot_xg` guard `agg` schema USAGE via `pg_namespace` + `has_schema_privilege(oid, 'USAGE')` before any `to_regclass('agg....')` (returning `skipped_no_privilege` under `vega_collect`); `filter_safe_rebuild_editions` checks ALL `agg.standings` rows via `coalesce(tm2.merged_into, tm.merged_into, s.team_id)` and tightens collector-only fallback with `cs.cup_key IS NULL` + active `core.team_seasons` match coverage. | `test_r4_final_13_audit_fixes_e2e` (19b) |
| **R3-P0-3** | `_cleanup_wrong_homonym_tm_history_tx` restricts natural transfer dedupe strictly to `f.source_key IS NULL AND t.source_key IS NULL`, copies `core.player_transfer_absences` (`f.id -> t.id`, `ON CONFLICT DO NOTHING`) before deleting same-key `f`, and coalesces `player_suspensions` on `(start_date, competition_code, label)`; `repair_stranded_merged_pfo` reads `live_dup_pfo_dob` under `FOR UPDATE`. | `test_r4_final_13_audit_fixes_e2e` (19c) |
| **R3-P1-1** | `load_lineups` (`ingest.py`) cross-batch SQL adds `d.formation_place IS NOT NULL AND` in both `SET` and `IS DISTINCT FROM` so NULL `formation_place` sets `is_starter = FALSE` (never `NULL`). | `test_r4_final_13_audit_fixes_e2e` (19d) |
| **R3-P1-2** | Restored `_collect_player_sid_mids` to 14 indexed queries (removing unindexed seq-scans), invoked `_sweep_residual_unindexed_refs` after `merge_reep_zero_fact_stubs`, and locked intermediate `A->B->C` hops + live chain check in `_sweep_residual_unindexed_refs`'s fact branch. | `test_r3_p0_1_*` (16d) + `test_r4_final_13_*` (19h) |
| **R3-P1-3** | Added `'suspended'` to `reconcile_matches` `is_lifecycle_rewind` + SQL guard; upgraded `unfreeze_unplayed_dual_matches` `core.matches` lock to `FOR UPDATE` (blocking concurrent `FOR KEY SHARE` key retirement). | `test_r2_p0_6_*` + `test_r3_p0_2_*` |
| **R3-P1-4** | `repair_shot_coords` (`ingest.py`) stores a `set` of observed coord tuples per `event_id` for retired keys so intra-key conflicts quarantine order-independently. | `test_r4_final_13_audit_fixes_e2e` (19e) |
| **R3-P1-5** | `load_xmetrics` (`ingest.py`) pops `player_xm_contrib[(sid_, vmid_, vpid_)]` when a later duplicate has NULL/unmapped `vtid_`. | `test_r4_final_13_audit_fixes_e2e` (19f) |
| **R3-P1-6** | `_drain_shots_agg_pending` (`ingest.py`) sets `all_ok = False` (preserving `_shots_agg_pending` journal rows) when `latest_model is None` while another `agg.xg_models` version exists. | `test_r2_p0_5_*` + `test_pn80` |
| **R3-P1-7** | `sources/uefa.py:reconcile_teams` restricts compact Mig-188 updates to `x.match_id = ANY(%s)` (`locked_mids`, skipping if empty). | `test_r2_p0_8_*` + `test_sources` (35/35) |
| **R3-P1-8** | `sync._materialize_ephemeral` rejects empty/malformed `"sha256:..."` before both local & remote paths; `_asset_is_current` rejects malformed `"sha256:..."`. | `test_r4_final_13_audit_fixes_e2e` (19g) |
| **R3-P1-9** | `purge_orphan_match_forecasts` (`reconcile.py`) keyset-paginates (`match_id > last_mid` / `id > last_fm_id`) instead of breaking on `cnt == 0`. | `test_pn77_pn78` |
| **R3-P1-10** | Case 3 `match_actions` fallback (`ownership.py`) skips both `used_ordinals` AND `reserved_ordinals` when allocating `max_ord`. | `test_r3_p0_1_*` (16f) |

---

## 3B. Round 2 Audit Resolution Matrix (`4 P0 + 10 P1 + 3 P2` = 17/17 Resolved)

| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **R2-P0-1** | `purge_phantom_pms` (`ownership.py`) adds `omid` to `present_omids` ONLY inside `if opid and mins_v is not None and mins_v > 0:` (all-NULL `minsPlayed` rows never attest a match). | `test_r3_p0_1_p0_3_p0_4_*` (16a) |
| **R2-P0-2** | Added shared `filter_safe_rebuild_editions(conn, eds, agg_conn=None)` in `reconcile.py` (using `has_schema_privilege(oid, 'USAGE')` so `vega_collect` never hits `InsufficientPrivilege`) checking `season_id >= 2021 AND archive_key IS NULL` and `count(finished matches) >= greatest(1, coalesce(s.played, 1))`; wired into `purge_merged_team_agg`, `sources/identity.py:merge_teams`, and `sources/uefa.py:reconcile_teams`. | `test_r3_p0_2_p1_1_*` (17a) + `test_identity_corrections` (11/11) |
| **R2-P0-3** | `repair_stranded_merged_pfo` (`ownership.py`) gates TM conflict & pre-career cleanup strictly on `is_tm_src`, locks intermediate `merged_into` hops & verifies live chain resolves to `surv_pid`, fixes relock loop (`continue` instead of `break`!), and closes `pfo_conflict:{dup_pid}` ONLY when no stranded observations remain on `dup_pid`. | `test_r3_p0_1_p0_3_p0_4_*` (16b) |
| **R2-P0-4** | `_cleanup_wrong_homonym_tm_history_tx` coalesces matching `source_key` transfer columns, gates natural-key transfer dedupe strictly on `(f.source_key IS NULL OR t.source_key IS NULL)`, and moves/deletes `core.player_suspensions` (`source='transfermarkt'`); `repair_stranded_merged_pfo` also deletes pre-career `core.player_suspensions` `< cutoff`. | `test_r3_p0_1_p0_3_p0_4_*` (16b, 16c) |
| **R2-P1-1** | `Store.save_matches` (`store.py`) enables `allow_live_scores` ONLY when `incoming_status in ("in_play", "finished")` (never on `not_started -> postponed`) and never lets explicit `None` overwrite non-NULL Opta scores. | `test_r3_p0_2_p1_1_*` (17b) |
| **R2-P1-2** | `reconcile_matches` locks BOTH incoming and existing match editions (sorted `fixture_ed:<id>`) and enforces the monotonic status/score/source guard inside SQL `UPDATE core.matches` `CASE` expressions; `unfreeze_unplayed_dual_matches` re-verifies current `pitchapi` match key under lock. | `test_r2_p0_6_*` + `test_r3_p0_2_*` |
| **R2-P1-3** | Case 3 `_scan_opta_shots_for_omids` (`ownership.py`) uses `_norm_shot_event_id`; `repair_shot_coords` (`ingest.py`) groups retired-only entries per `(sid, vmid)` atomically and quarantines conflicting multi-retired coords via `CONFLICTING_RETIRED_SHOT_COORD` review. | `test_r3_p0_1_*` (16f) + `test_r3_p1_3b_*` (18a) |
| **R2-P1-4** | `repair_zeroed_team_xmetrics` (`reconcile.py`) gates strictly on `EXISTS (core.opta_player_xmetrics)` (never touching PitchAPI-only matches); `load_xmetrics` (`ingest.py`) keys `player_xm_contrib` by `(sid, vmid, vpid)` so team-switch duplicates never double-credit team A. | `test_r3_p0_2_*` (17c) + `test_r3_p1_3b_*` (18b) |
| **R2-P1-5** | `_collect_player_sid_mids` (`ownership.py`) includes `match_events.related_player_id`, `fbref_shots.player_id`, `understat_shots.player_id`; `merge_reep_zero_fact_stubs` re-checks `live_mids <= lock_mids` under lock and relocks if a concurrent match arrived. | `test_r3_p0_1_*` (16d) + `test_r2_p0_4_*` |
| **R2-P1-6** | Pass 2 `_pass2_pitch_overlap_blocks` receives `pm_kh_indep` (`pm_ov2[2]`) alongside `pm_kv_all`; Mode C DOB clear requires strict `abs((dob - tm_dob).days) <= 1`. | `test_panna_phase2b_e2e` (9/9) + `test_r2_p1_3_*` |
| **R2-P1-7** | `_drain_shots_agg_pending` (`ingest.py`) locks `agg.shot_xg` PK-ordered `FOR UPDATE` FIRST inside each chunk tx, then reads `_xg_mod._latest` and checks staleness under held locks (skipping if `latest_model is None` while `agg.xg_models` is non-empty). | `test_r2_p0_5_*` + `test_pn80` |
| **R2-P1-8** | `load_lineups` (`ingest.py`) cross-batch SQL symmetrically sets `is_starter` (promoting valid `formation_place` `1..11` non-subs); `repair_opta_over11_starters` (`reconcile.py`) re-verifies sub/`>11` under lock and adds `NOT EXISTS (... fp.family='lineups' AND fp.provider<>'opta')`. | `test_r3_p0_2_*` (17d) + `test_r3_p1_3b_*` (18c) |
| **R2-P1-9** | `sources/uefa.py:reconcile_teams` locks affected `core.matches` ascending `FOR NO KEY UPDATE` before Mig-188 updates; `reconcile.py` Stage 2 propagates isolated-amateur `team_elo` retry failure to `status="incomplete"`. | `test_r2_p0_8_*` + `test_sources` (35/35) |
| **R2-P1-10** | `sync._materialize_ephemeral` fails closed with `PannaIntegrityError` on explicit malformed `"sha256:..."` local digests while preserving legacy bare cache-buster test labels (`"pn36_..."`). | `test_r3_p1_3b_*` (18d) + `test_pannadata_native_e2e` (15/15) |
| **R2-P2-1** | `_sweep_residual_unindexed_refs` (`ownership.py`) walks `db_merged` to lock all intermediate hops `B` in `A -> B -> C`. | `test_r3_p0_1_*` (16e) |
| **R2-P2-2** | `repair_shot_coords` dry-run includes orphan-zero matches in `matches_updated`; `xg.prune_orphan_shot_xg` and `reconcile.purge_orphan_match_forecasts` use bounded `while True` `LIMIT chunk_size` loops. | `test_r3_p1_3b_*` (18a, 18e) |
| **R2-P2-3** | Case 3 `match_actions` selects freed ordinal slots strictly within the chronological `(lo_ord, hi_ord)` bracket of surrounding 3rd-party/matched anchors. | `test_r3_p0_1_*` (16f) |

---

## 3. Round 1 Audit Resolution Matrix (`9 P0 + 12 P1 + 5 P2` = 26/26 Resolved)

### P0 Fixes (9/9)
| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **P0-1** | All 4 `ReepIndex.resolve_1to1_detailed(...)` callers in `ownership.py` unpack real 3-tuple `(reep_id, tm_key, err)` without swallowing `ValueError`/`TypeError`; added `_is_reep_pair_quarantined` to `_pass3_same_reep`. | `test_pn75`, `test_pn76`, `test_r2_p0_4_and_p1_1` (genuine `ReepIndex`) |
| **P0-2** | `SET LOCAL vega.allow_history_delete = 'on'` inside `_cleanup_wrong_homonym_tm_history_tx` and `repair_stranded_merged_pfo` before Transfermarkt `player_transfers`/`player_contracts` deletes; deduplicate `core.player_transfers` on BOTH `(source_key)` (`player_transfers_transfermarkt_key`) and natural columns before moving. | `test_r2_p0_2_and_p0_3` (live `core.player_contracts`, duplicate `source_key` with differing `transfer_date`) |
| **P0-3** | `_cleanup_wrong_homonym_tm_history_tx` requires `source ILIKE '%%transfermarkt%%' AND source_player_id = ANY(%s)`; `repair_stranded_merged_pfo` re-verifies active TM holder of `stale_spid` under sorted `core.players FOR UPDATE` lock (with relock loop), tightens pre-career cutoff to `(surv_dob - stale_dob).days > 730` & `< date(surv_dob.year + 10, 1, 1)` (preserving youth academy age 10-14), and scopes `CONFLICTING_HISTORY_VALUE` closure to observation conflicts only. | `test_r2_p0_2_and_p0_3` + `test_pn73_pn74` |
| **P0-4** | `purge_phantom_pms` validates required Parquet columns `{"match_id", "player_id", "minsPlayed"}` up front (fails closed with `ValueError`), restricts `omids_by_mid` to `is_current = true`, re-verifies current Opta match key + `old.minutes_played = 0 AND pms.minutes_played > 0` under `core.matches FOR NO KEY UPDATE`, and gates deletions per family (`player_stats`, `advanced_players`, `player_halves`). | `test_r2_p0_4_and_p1_1` + `test_pn75` |
| **P0-5** | `repair_shot_coords` validates required columns `{"match_id", "event_id", "x", "y", "goalmouth_y", "goalmouth_z"}` up front (fails closed with `ValueError`), normalizes float-encoded integer `event_id` (`1001.0` -> `"1001"`) via `_norm_shot_event_id`, strictly separates current vs retired-only Opta match keys, and verifies `is_current` under `core.matches FOR NO KEY UPDATE`. | `test_r2_p0_5_p1_4_p1_5_p1_7_p1_8` + `test_pn79` |
| **P0-6** | Monotonic lifecycle rewind guard in `reconcile_matches` refuses rewinding `finished`/`in_play` PitchAPI dual matches; `unfreeze_unplayed_dual_matches` rechecks live unplayed status under lock before deleting `ops.family_provenance`, uses `jobs.enqueue_or_revive` (no `23505` on `'failed'`), detects all-NULL-metric `player_match_advanced` rows, and resets `match_coverage.advanced_players = 'pending'` + `family_state.fingerprint = NULL`. | `test_r2_p0_6_p0_7_p0_9_p1_6` + `test_pn81` |
| **P0-7** | `repair_zeroed_team_xmetrics` recomputes per-cell under `core.matches FOR NO KEY UPDATE` using `coalesce(nullif(pm.pm_*, 0), sh.sh_*)` and updates ONLY individual columns still `= 0`. | `test_r2_p0_6_p0_7_p0_9_p1_6` + `test_pn82` |
| **P0-8** | `identity.py`, `uefa.py`, and `reconcile.py` NEVER commit `calc_conn` inside an uncommitted `conn` tx (`TransactionStatus.IDLE` gate); `purge_merged_team_agg` restricts targets strictly to committed `merged_into IS NOT NULL` teams and protects `<2021`/archive/partial editions by rekeying `agg.standings` & `agg.team_season_stats` to active root survivor instead of wiping unaffected clubs via `STANDINGS_STALE_SQL`. | `test_r2_p0_8_p1_2_p1_9_p1_10_p1_11` + `test_pn77_pn78` |
| **P0-9** | `Store.save_family` forces rewrite ONLY on `not prior or prior[0] is None or bytes(prior[0]) != fingerprint or (self._has_provenance and batch.coverage == "ok" and prior_prov == "opta")`, preserving legacy pre-Panna NULL-provenance matches (`protect_attested_archive_goals`) while still backfilling `ops.family_provenance = 'pitchapi'`. | `test_r2_p0_6_p0_7_p0_9_p1_6` + `test_pn83` |

### P1 Fixes (12/12)
| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **P1-1** | `merge_reep_zero_fact_stubs` locks `o_pid`'s `core.matches` ascending BEFORE `core.players`, and migrates/deduplicates `agg.round_teams`, `agg.round_season_race`, and `first_z`-preserving `agg.player_match_grades` before clearing `pending_assets`. | `test_r2_p0_4_and_p1_1` |
| **P1-2** | `_rebind_reep_links_safe` / `_supersede_reep_links_safe` / `identity.py` / `uefa.py` propagate DB errors (only skipping on `ImportError`/missing attr); `_execute_match_merges` rebinds (`rebind_reep_links_on_merge`) onto survivor `c_mid`. | `test_r2_p0_8_p1_2_p1_9_p1_10_p1_11` |
| **P1-3** | Pass 2 separates conservative safety-belt veto (`pitch_mids_all`, preserving all Phase 2b negative controls) from independent positive corroboration (`pitch_mids_all - opta_owned_lu_mids` for Bucket 4C wrong-TM override), rejects contradictory anchors on normal path, and requires strong unabbreviated names for Jan-1 DOB tolerance; Mode C aligns `_dobs_compatible(..., strong_name=...)` and clears disproved TM DOB when `bio_v.dob is None`; Pass 3 deletes single stale `pa_name` (`Mariano Moreno`) before `_merge_player_full` on both normal & sub-case (i) paths. | `test_r2_p1_3_p2_1` + `test_panna_phase2b_e2e` (9/9) |
| **P1-4** | `sync.run_sync(..., calc_conn=None)` drains `_shots_agg_pending` at startup before skipping unchanged assets and passes `calc_conn` to `load_shot_events`; `__main__.py` wires `calc_conn`; `_drain_shots_agg_pending` checks stored `agg.shot_xg` against latest `xg._latest` formula so delayed drains NEVER delete freshly rescored `agg.shot_xg`. | `test_r2_p0_5_p1_4_p1_5_p1_7_p1_8` |
| **P1-5** | Shared `infer_opta_shot_period` includes penalty-score check in Case 3 (`ownership.py`); both `ingest.py` and `ownership.py` set `is_on_target = None if outcome is None else (outcome in ("goal", "saved"))`. | `test_r2_p0_5_p1_4_p1_5_p1_7_p1_8` |
| **P1-6** | `Store.save_matches` handles explicit `None` in `home_score_90`/`away_score_90`, protects `home_score_90`/`away_score_90` in `OPTA_MATCH_CELLS`, adds `("not_started", "postponed")` to `_LIFECYCLE_FORWARD`, and backfills 90-min baseline on equal `1-1` AET + penalties. | `test_r2_p0_6_p0_7_p0_9_p1_6` |
| **P1-7** | `load_xmetrics` deduplicates `(sid, vmid, vtid, vpid)` (last row wins, `_stage_ord DESC` in `_panna_xm_pms`) BEFORE aggregating `team_xg`. | `test_r2_p0_5_p1_4_p1_5_p1_7_p1_8` |
| **P1-8** | `load_lineups` requires 11 distinct non-substitute `formation_place` values (`1..11`) and never promotes substitutes/sub-ons, plus post-upsert SQL check under lock for cross-batch teams; `repair_opta_over11_starters` enforces 11 distinct non-sub `formation_place` values and re-verifies Opta `lineups` provenance under lock. | `test_r2_p0_5_p1_4_p1_5_p1_7_p1_8` + `test_pn76` |
| **P1-9** | `identity.correct_sides` idempotently repairs Mig-188 children even when `core.matches` side is already `right`; `uefa.reconcile_teams` restricts Mig-188 updates to matches where `target` participates in `core.matches`. | `test_r2_p0_8_p1_2_p1_9_p1_10_p1_11` |
| **P1-10** | `purge_merged_team_agg` enqueues affected `competition_season_id`s in `ops.dirty_scopes` BEFORE deleting `agg.*`, marks `status="incomplete"` on rebuild failure, and propagates status in Stage 2. | `test_r2_p0_8_p1_2_p1_9_p1_10_p1_11` |
| **P1-11** | `forecast.refresh` stages forecasts in `pg_temp._mf_stage` and `INSERT ... SELECT ... JOIN core.matches` inside publication tx so mid-run deleted/merged fixtures cannot resurrect as orphans. | `test_r2_p0_8_p1_2_p1_9_p1_10_p1_11` |
| **P1-12** | Preserves `_ownership_agg_pending` rows carrying `purged_witness_dobs` if Pass 5 fails (`ownership.py`); locks all affected `agg.player_match_grades` and `agg.round_teams` rows for the entire chunk in one sorted query (`reconcile.py:_drain_fixture_agg_pending`); unique `uuid4().hex[:8]` temp suffixes + `sha256:` normalization + re-raise `PannaIntegrityError` in `_ensure_bio_map()` (`sync.py`); `repair_phase3_cleanup` always invokes `purge_phantom_pms` (unless disabled), explicitly reports `{"status": "skipped"}` when `reep_index is None`, and calls `xg.prune_orphan_shot_xg`. | `test_pn83` + `test_r2_p0_8_p1_2_p1_9_p1_10_p1_11` |

### P2 Fixes (5/5)
| ID | Summary of Fix | E2E Proof |
| :--- | :--- | :--- |
| **P2-1** | Case 3 `_apply_joint_opta_parquet_tx` preserves original chronological `ordinal` per matched `event_id` and reuses freed ordinals before incrementing `max_ord`. | `test_r2_p1_3_p2_1` |
| **P2-2** | `_materialize_asset_if_needed` reuses local `scratch` before GitHub API; lazy `mkdtemp` + `shutil.rmtree(ephemeral_scratch, ignore_errors=True)` in `finally:` in `_repair_player_ownership_impl`, `purge_phantom_pms`, and `repair_shot_coords` (verified `0` newly leaked `vega-panna-*` dirs across all runs). | Verified `0` leaked dirs in `$TMPDIR` |
| **P2-3** | Copies `valid_from, valid_to` in `_merge_player_full` & `_sweep_residual_unindexed_refs`, and re-verifies each loser's live `merged_into` chain resolves to `canon_pid` under lock in `_sweep_residual_unindexed_refs`. | `test_pn73_pn74` + `test_panna_phase2_ownership_r2_e2e` |
| **P2-4** | `repair_shot_coords` avoids dry-run double-count of `(0,0)`, nulls goalmouth `(0,0)` in chunk + fallback sweeps, restricts in-memory map to matches with Opta shots, deduplicates per-chunk keys, and pops processed chunk entries to keep RAM bounded. | `test_r2_p0_5_p1_4_p1_5_p1_7_p1_8` |
| **P2-5** | Single-season `xg.refresh(conn, season)` stays season-scoped; added bounded PK-ordered `xg.prune_orphan_shot_xg(conn, chunk_size=200)`; chunked dead `agg.forecast_models` deletion in `purge_orphan_match_forecasts`. | `test_r2_p0_5_p1_4_p1_5_p1_7_p1_8` + `test_pn77_pn78` |

---

## 4. Exact Rerun Commands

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

run_suite("p3", ["backend.tests.test_panna_phase3_and_track3_e2e"])
run_suite("reep", ["backend.tests.test_reep_bridge_e2e"])
run_suite("own_r2", ["backend.tests.test_panna_phase2_ownership_r2_e2e"])
run_suite("rec_r2", ["backend.tests.test_panna_phase2_reconcile_r2_e2e"])
run_suite("p2c", ["backend.tests.test_panna_phase2c_e2e"])
run_suite("p2b", ["backend.tests.test_panna_phase2b_e2e"])
run_suite("native", ["backend.tests.test_pannadata_native_e2e"])
PY
```

### B. Core Python Regression Suites (`xg`, `forecast`, `ci_zones`, `source_identity`, `identity_corrections`, `store`, `sources`)

```bash
VEGA_V2_SOURCES_TEST_DSN=postgresql://postgres@127.0.0.1:55483/vega_v2_sources_test \
VEGA_V2_IDENTITY_TEST_DSN=postgresql://postgres@127.0.0.1:55483/vega_v2_identity_test \
VEGA_V2_STORE_TEST_DSN=postgresql://postgres@127.0.0.1:55483/vega_v2_store_test \
PYTHONPATH=backend:backend/tests \
/Library/Frameworks/Python.framework/Versions/3.14/bin/python3 -m unittest -v \
  backend.tests.test_xg backend.tests.test_forecast backend.tests.test_ci_zones \
  backend.tests.test_source_identity backend.tests.test_identity_corrections \
  backend.tests.test_store backend.tests.test_sources
```

### C. Node Read API Suites (`shots-etag`, `match-families`, `data-versions`, `versioned-reads`)

```bash
PATH="/Library/Frameworks/Python.framework/Versions/3.14/bin:$PATH" \
VEGA_V2_API_NODE_TEST_DSN=postgresql://postgres@127.0.0.1:55483/vega_v2_api_node_test \
VEGA_V2_SHOTS_ETAG_TEST_DSN=postgresql://postgres@127.0.0.1:55483/vega_v2_api_node_test \
node --test --test-concurrency=1 \
  backend/api/test/shots-etag.test.mjs \
  backend/api/test/match-families.test.mjs \
  backend/api/test/data-versions.test.mjs \
  backend/api/test/versioned-reads.test.mjs
```

---

## 5. Actual Round 15 Verification Results (`332 / 332` PASS, `0` Failures, `0` Errors, `0` Skips)

| Suite | Expected | Actual | Duration | Skipped |
| :--- | :--- | :--- | ---: | ---: |
| `py_compile` (all modified Python files) | `OK` | **`OK`** | `<1s` | `0` |
| `test_panna_phase3_and_track3_e2e` (30) + `test_panna_phase2c_e2e` (8) + `test_panna_phase2b_e2e` (9) + `test_panna_phase2_ownership_r2_e2e` (20) + `test_panna_phase2_reconcile_r2_e2e` (22) | `89/89 OK` | **`89/89 OK`** | `742.5s` | `0` |
| `test_pannadata_native_e2e` (15) | `15/15 OK` | **`15/15 OK`** | `104.5s` | `0` |
| `test_reep_bridge_e2e` (30) | `30/30 OK` | **`30/30 OK`** | `12.6s` | `0` |
| `test_xg` (5) + `test_forecast` (48) + `test_ci_zones` (31) + `test_source_identity` (25) + `test_identity_corrections` (11) + `test_store` (1) + `test_sources` (35) | `156/156 OK` | **`156/156 OK`** | `42.1s` | `0` |
| Node API (`shots-etag`, `match-families`, `data-versions`, `versioned-reads`, incl. `GH137A-n` closure & trigger audit) | `42/42 pass` | **`42/42 pass`** | `24.7s` | `0` |
| **Total** | **`332/332`** | **`332/332 OK`** | — | **`0`** |

---

## 6. Database & Worktree Hygiene Verified

1. **Disposable DBs cleaned:** `SELECT datname FROM pg_database WHERE datname LIKE 'vega_v2_tb_%'` -> `[]` (`0` leftover DBs on `127.0.0.1:55483`).
2. **Temp directory leak check (`P2-2`):** `find "${TMPDIR:-/tmp}" -maxdepth 1 -name 'vega-panna-*' -mmin -15` -> `0`.
3. **Worktree cleanliness:** `backend/api/node_modules` symlink unlinked; `0` SQL migrations added; `0` files modified outside Track B ownership boundary; `.claude/` untracked/excluded from git commits.
