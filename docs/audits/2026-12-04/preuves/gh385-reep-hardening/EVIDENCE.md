# Evidence — GH #385 / VI-203 (Lot 3: Reep v1 Write-Path, Ledger Continuity, Delta-Cache & Transfermarkt/Sync Hardening)

- **Branch**: `fix/audit-reep-hardening`
- **Issue**: `VegaInteligence/Vega-Sport#385` / Linear `VI-203`
- **Date**: 2026-12-04
- **Audit reference**: `vega-data-stack-audit-2026-12-04.md` (items `P1-10`, `P1-11`, `P1-12`, and Reep/Transfermarkt/sync `P2`s)
- **Failure-mode catalog**: `backend/vega/panna/FAILURE_MODES.md` (`PN-99`..`PN-103`)

## Scope Delivered

- **PN-99 (`P1-10` — Reep Stub-Merge, Pass 1 Adoption & Pass 3 Ledger + Guard Parity)**:
  - `backend/vega/panna/reep.py`: Added `verify_reep_player_pair_guards()` enforcing `ops.reep_links` presence, entity-level and key-level quarantine/conflict/pending-review blocks on both players, `PN-57` non-circularity, full `_evaluate_entity_anchors` multi-anchor dissent on `entity_id` plus tuple-unpacked `resolve_reep_id()` anchor dissent on `opta_entity_id`, and tri-state gender compatibility (`_match_ids_gender_signal_from_db` for `kh_mids`, honest `corroborated` flag, and agreeing-DB-gender corroboration when `reep_gender is None`).
  - `backend/vega/panna/reep.py`: Added atomic, savepoint-rolled-back `record_reep_derived_link()` following universal `ops.provider_links -> ops.reep_links` lock order, updating stale non-quarantined `ops.provider_links.entity_id`, superseding retired/deleted-ghost active `ops.reep_links` rows on `entity_id`, and recording `rule='reep_bridge'` so `F08` precision audits never self-agree.
  - `backend/vega/panna/ownership.py`: Wired `verify_reep_player_pair_guards()` and fail-closed `record_reep_derived_link()` into `merge_reep_zero_fact_stubs`, Pass 1 `_adoption_reep_compatible` + adoption transaction (catching per-pair `_AbortPass1Pair` so concurrent quarantines never crash remaining pairs or Passes 2–6), and Pass 3 `_pass3_same_reep`.
- **PN-100 (`P1-11` — `rebind_reep_links_on_merge` Demotion Inversion & Split/Unmerge/Delete Hooks)**:
  - `backend/vega/panna/reep.py`: Fixed `rebind_reep_links_on_merge()` to inspect and supersede demoted/replaced survivor `active` rows FIRST (even when `loser_rows` is empty) before evaluating `loser_rows`; added `rebind_reep_link_key()` superseding retired/deleted-ghost active rows on `new_entity_id` first and supporting `new_entity_id=None` key deletions without moving quarantined rows; aligned universal `ops.provider_links -> ops.reep_links` lock order across `rebind_reep_links_on_merge`, `rebind_reep_link_key`, `record_reep_derived_link`, `claim_reep_link`, and `transfermarkt.Reader.quarantine()`.
  - `backend/vega/panna/ownership.py`, `backend/vega/panna/reconcile.py`, `backend/vega/sources/snapshot.py`: Wired `rebind_reep_link_key()` / `supersede_reep_links_on_delete()` across Pass 1 `k_h` split, Mode C `wrong_tm_homonym` TM detach, Pass 3 wrong TM detach (`dual_pitch_wrong_tm_detached`), `repair_false_dob_merges`, orphan player deletes, `repair_duplicate_opta_players` unhijack & `transfermarkt`/`wikidata` key deletes, `unmerge_incompatible_merges`, `repair_duplicate_entities` team unhijack move/delete, and snapshot match deletes (defense-in-depth).
- **PN-101 (`P1-12` — `_build_reep_index_impl()` Delta-Cache `subset_hit` & Copy-on-Write)**:
  - `backend/vega/panna/reep.py`: Evaluated `if known and not (known <= kset): subset_hit = True` independently of `if diff:`; built copy-on-write `ReepEntitySlice`, `cands`, `entities`, and `ReepIndex` snapshots before swapping `_REEP_INDEX_CACHE`.
- **PN-102 (`P2` — Sync Degraded Status/Exit, 14 Country Mappings & Stage 0 Lock Order)**:
  - `backend/vega/panna/sync.py` & `backend/vega/panna/__main__.py`: Computed `use_reep`, reset load state on Stage 0 entry, recorded `"degraded"` on unwrapped Stage-0 errors, computed `reep_status`/`status` BEFORE logging `sync_complete` (and on locked early return), prevented `__main__.py` from clobbering `"degraded"` back to `"ok"`, and exited `1` when `eff_with_reep` and degraded (preserving `test_tc_p1_9` mocked-sync exit `0` and `locked` exit `0`).
  - `backend/vega/panna/reep.py` & `backend/vega/panna/ownership.py`: Added 14 missing FIFA/ISO-3/legacy mappings (`XKX`, `KVX`, `ROM`, `NGR`, `INA`, `IRI`, `LAT`, `LBA`, `SUD`, `LIB`, `ESA`, `MAW`, `BUR`, `BAR`) to `_ISO_TO_FIFA` and delegated all `ownership.py` country checks (`_countries_compatible_safe`, Pass 3, `repair_pitchapi_lineup_duplicates`) to `reep.countries_compatible`.
  - `backend/vega/panna/reconcile.py`: Deduplicated and sorted `reconcile_teams` Stage 0 claims by strictly ascending `vega_tid` before calling `claim_reep_link`.
- **PN-103 (`P2` — Transfermarkt & Mode C Hardening)**:
  - `backend/vega/transfermarkt.py`: Cached `Reader._has_reep_links()` ONLY once `True` (detecting online migrations); eliminated duplicate `player_of` lookups in `write_search`/`write_profile` via `observe(..., player=...)`; mirrored both newly-quarantined and pre-existing quarantined `ops.provider_links` rows into `ops.reep_links` in deterministic ascending `(entity_id, target_provider, target_key)` lock order inside `Reader.quarantine()`; cleared stale `row[f"{side}_team_id"]` in `move_changes()` when `team is None and self._is_quarantined_club(club)`.
  - `backend/vega/panna/ownership.py`: Cleared stale Transfermarkt `birth_date_source_url`, `preferred_foot`, and `preferred_foot_source_url` on victim `c_pid` during Mode C `wrong_tm_homonym` detach.
- **Note on `--with-reep` rollout guard**: `infra/aws/worker.yaml:456` intentionally remains **without `--with-reep`** pending clean production baseline `--mode reep-audit` (`>= 99.5%`) and 4 GiB ARM64 Fargate `ru_maxrss` (`<= 2,500 MiB`) evidence and user approval.

## Reproducible Verification Commands & Observed Results

### 1. Lot 3 E2E & Static Contract Suite (PG 18.3)

```bash
VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_reep_r2_g2" \
PYTHONPATH="backend:backend/tests" python3 -m unittest -v test_reep_audit_lot3_e2e
```

- **Result**: **12/12 PASS** (`0` fail, `0` errors; includes AST verification of all 15 `ops.reep_links` `status_reason` call sites against `^[a-z_]{1,40}$`).

### 2. Full Reep & PannaData Regression Suites (PG 18.3)

```bash
VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_panna_res_lot3_final" \
CI=true PYTHONPATH="backend:backend/tests" python3 -m unittest \
  test_reep_audit_lot3_e2e \
  test_reep_bridge_e2e \
  test_panna_audit_lot2_e2e \
  test_panna_residuals_pn86_pn88_e2e \
  test_panna_phase2_ownership_r2_e2e \
  test_panna_phase3_and_track3_e2e
```

- **Result**: **111/111 PASS** (`30/30` `test_reep_bridge_e2e`, `13/13` `test_panna_audit_lot2_e2e`, plus all Phase 2/3 & residual E2E suites; Pass 3 `status_reason` `dual_pitch_wrong_tm_detached` fix verified `2/2` PASS on `test_pn76_residual4...` & `test_r2_p0_2_and_p0_3...`).

### 3. Transfermarkt, History (incl. Node HTTP Route), Sources & CI Zones Suites (PG 18.3)

```bash
VEGA_V2_SOURCES_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_sources_test" \
VEGA_V2_TM_HISTORY_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_tm_history_test" \
PYTHONPATH="backend:backend/tests" python3 -m unittest \
  test_transfermarkt test_transfermarkt_history test_tm_history test_sources test_ci_zones
```

- **Result**: **132/132 PASS** (`0` fail, `0` errors, `32.41 s`).

### 4. Independent Adversarial Audit (`a7e8a51c`)

- **Round 1 (`774a9391`)**: Caught `0 × P0`, `6 × P1` (uncaught `RuntimeError` in Pass 1 adoption, `record_reep_derived_link` stale `ops.provider_links.entity_id` & savepoint atomicity, `kh_mids` gender & hardcoded `corroborated=True`, 4 missed split/unmerge/delete hooks, `sync.py:452` `with_reep` vs `use_reep`, `Reader.quarantine()` pre-existing row mirror), and `4 × P2`. All fixed tests-first (`RED -> GREEN`).
- **Round 2 (`675a4e61`)**: Verified 8/10 R1 fixes closed; caught `0 × P0`, `2 × P1` (`resolve_reep_id()` 2-tuple unpack on `opta_entity_id`, `reep_gender=None` + agreeing DB genders rejected when `corroborated=False`), and `2 × P2` (deleted ghost active rows `ps is None`, universal `ops.provider_links -> ops.reep_links` lock order). All fixed tests-first (`RED -> GREEN`).
- **Round 3 (`f48a05bf`)**: **0 × P0, 0 × P1, 0 × P2** — **CLEAN / APPROVED**. Full regression pass subsequently caught and fixed the single digit in `pass3_wrong_tm_detached` -> `dual_pitch_wrong_tm_detached`, guarded permanently by an AST contract test.
