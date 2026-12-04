# Evidence — GH #384 / VI-202 (Lot 2: PannaData Events Polarity, `calc_conn` Headroom & CI/Deploy Hardening)

- **Branch**: `fix/audit-panna-events-and-calc`
- **Issue**: `VegaInteligence/Vega-Sport#384` / Linear `VI-202`
- **Date**: 2026-12-04
- **Audit reference**: `vega-data-stack-audit-2026-12-04.md` (items `P1-5`..`P1-9`, `P2` PannaData/worker/CI/deploy/sources)
- **Failure-mode catalog**: `backend/vega/panna/FAILURE_MODES.md` (`PN-94`..`PN-98`)

## Scope Delivered

- **PN-94 (P1-5 — Opta Events Polarity, `second_yellow`, ET/NULL `period`, `PN-92B`, & Backfill)**:
  - `backend/vega/panna/ingest.py` & `backend/vega/panna/ownership.py`: Fixed Opta substitution polarity across all 3 writers (`load_events`, `_scan_opta_events_for_omids`, `_replay_opta_match_facts_from_parquets`) to canonical `player_id = player_off_id`, `related_player_id = player_on_id`; cleared non-substitution `related_player_id` to `None` (preventing goal `assist_player_id` from rendering as `sub_in_player`); fixed Pass 1 `_apply_joint_opta_parquet_tx` to clear legacy non-sub `related_player_id = NULL` on 3rd-party rows instead of deleting 3rd-party goals; mapped `second_yellow`/`2nd_yellow` -> `"second_yellow"` before yellow/red in `_map_event_type`; applied `infer_opta_shot_period(minute, has_et=...)` for NULL-minute & ET `period`.
  - `backend/vega/panna/ingest.py` & `backend/vega/panna/reconcile.py`: Aligned all 6 `PN-92B` substitution-on checks to `e.related_player_id`.
  - `backend/vega/panna/ingest.py` & `backend/vega/panna/__main__.py`: Added advisory-locked, chunked, wave-bounded (30k-match), partition-pruned, schema-validated, idempotent `--mode repair-opta-events` (`repair_opta_events`) with strict Opta ownership guard (protects current & retired PitchAPI keys, `core.archive_match_attestations`, and non-Opta `source` rows), `_mark_family_opta`, old+new player `ops.resource_versions` bumps, and catalog+sync `_materialize_ephemeral` 4-tuple handling.
- **PN-95 (P1-6 — `merge_reep_zero_fact_stubs` Complete `agg.*` Purge & `FOR UPDATE` Locking)**:
  - `backend/vega/panna/ownership.py`: Upgraded `core.players` lock to `ORDER BY id FOR UPDATE`; dynamically discovered ALL `agg.*` base tables referencing `core.players` via `_load_player_fks(agg_target)` union naming fallback (including `replaces_player_id`); cascade-deleted parent `agg.match_probable_lineups` (zero 10-man probable sides); marked `summary["status"] = "incomplete"` whenever `_can_delete_agg(agg_target)` is `False`.
- **PN-96 (P1-7 & P1-8 — `vega_v2_calc` 4-Connection Headroom)**:
  - `backend/vega/panna/__main__.py`, `ingest.py`, `ownership.py`, `reconcile.py`: Added `_LazyCalcConn` & `_check_calc_privilege_ephemeral()` so dry-run / no-agg CLI runs open **zero** `vega_v2_calc` connections; reordered `_drain_shots_agg_pending`, `repair_player_ownership` (`_can_del_agg_lazy`, preserving Pass 6 pre-existing `merged_root_map` sweep), `_repair_duplicate_entities_impl`, and `repair_duplicate_players` to defer `calc_conn` access until actual agg work exists.
  - `backend/vega/worker.py`: Under `--side-work ecs --calc-work process`, parent `WorkerTask` holds **0** persistent `vega_v2_calc` connections and uses transient `_scoped_calc_conn()` (shared across `lineup_forecasts()` + `match_grades()` per 60 s tick, and backing off gracefully on transient `53300` in `EcsDailyDispatcher.tick()` while still propagating persistent `worker.conn` disconnects).
- **PN-97 (P1-9 — CI & Deploy Workflows)**:
  - `.github/workflows/deploy.yml`: Added `panna_schedule_state` (`keep`/`ENABLED`/`DISABLED`) mapping `'keep'` -> `''` (preserving deployed schedule and never breaking partial/auto deploys).
  - `.github/workflows/ci.yml`: Expanded line 129 pyarrow grep regex to `^(test_panna(_s1|data_native_e2e|_phase.*|.*_e2e)?|test_reep.*)\.`.
- **PN-98 (P2s — Residual Ownership, Lifecycle & Identity Cleanup)**:
  - `reconcile.py`: `PN-87` Case B surviving-PMS protection (demotes `is_starter=false` instead of deleting `lineup_players` in both dry-run and apply); deferred `ops.dirty_scopes` until post-`agg.*` purge; session-reentrant `vega_v2_panna_sync` advisory lock in `repair_phase3_cleanup`; closed-conn guard on `pg_advisory_unlock` in `finally:` across `reconcile.py`, `ownership.py`, and `ingest.py`.
  - `ownership.py`: `PN-88` Upgrade B bumps `core.matches.revision` on actions-only separation; deferred `dirty_scopes` in `purge_phantom_pms`.
  - `store.py`: `OP-04` `_LIFECYCLE_FORWARD` transitions to `awarded`/`canceled` and `allow_live_scores` includes `awarded`.
  - `sources/identity.py` & `worker.py:run_sources`: Fixed `_merge(..., calc_conn=...)` 4-tuple unpacking (`[row[0] for row in found]`), forwarded `calc_conn` into `merge_teams(...)`, moved post-commit `purge_merged_team_agg` outside bisection retry, and ran post-tx `purge_merged_team_agg` after `uefa.reconcile_teams`.

## Reproducible Verification Commands & Observed Results

### 1. Lot 2 E2E & Static Contract Suite (PG 18.3)

```bash
VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_panna_r2p0" \
PYTHONPATH="backend:backend/tests" python3 -m unittest -v test_panna_audit_lot2_e2e
```

- **Result**: **13/13 PASS** (`0` fail, `0` errors, `3.95 s`).

### 2. Full PannaData Regression Suites (PG 18.3)

```bash
VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_panna_res_lot2" \
CI=true PYTHONPATH="backend:backend/tests" python3 -m unittest \
  test_panna_audit_lot2_e2e \
  test_panna_residuals_pn86_pn88_e2e \
  test_panna_tricky_closure_pn89_e2e \
  test_panna_phase2c_e2e \
  test_panna_phase2_ownership_r2_e2e \
  test_panna_phase2_reconcile_r2_e2e \
  test_panna_phase3_and_track3_e2e \
  test_panna_hotfix_pn84_pn85_e2e
```

- **Result**: **ALL PASS** (`0` fail, `0` errors across all 8 PannaData suites).

### 3. Worker, Store, Sources, Vague 2 & CI Zones Suites (PG 18.3)

```bash
VEGA_V2_WORKER_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_worker_test" \
VEGA_V2_STORE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_store_test" \
VEGA_V2_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_vague2_test" \
CI=true PYTHONPATH="backend:backend/tests" python3 -m unittest \
  test_worker test_store test_sources test_vague2_worker_optimisations test_ci_zones
```

- **Result**: **146/146 PASS** (`0` fail, `0` errors, `18` optional skips, `38.80 s`).

### 4. Independent Adversarial Audit

- **Round 1**: Caught `3 × P0` (`repair_opta_events` `.github_release` import, `deploy.yml:203` `PANNA_SCHEDULE_STATE` `'keep'` leak, `identity.py:599` 4-tuple unpack), `7 × P1`, and `5 × P2`. All fixed tests-first (RED -> GREEN).
- **Round 2**: Verified all Areas 2–5 clean (`0 × P1, 0 × P2`), caught `1 × P0` (`_materialize_ephemeral` 4-tuple unpack at `ingest.py:5006`). Fixed tests-first exercising real `_materialize_ephemeral`.
- **Round 3**: **0 × P0, 0 × P1, 0 × P2** — **CLEAN / APPROVED**.
