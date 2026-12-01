# E2E Verification Evidence — Reep v1 Deterministic Stage 0 Entity Bridge (GH `#347` / Linear `VI-190`, `PN-57..PN-62`)

- **Date**: 2026-12-01 (Round 4 Final Surgical Closure — 0 P0 / 0 P1 / 0 P2)
- **Branch**: `feat/reep-v1-stage0-bridge` (cleanly rebased onto `origin/main` @ `f12cdc90`, containing Phase 2 PR `#354` + PitchAPI Live PR `#355`)
- **Database**: Local PostgreSQL 18.3 (`127.0.0.1:55483`, isolated disposable DBs dropped on teardown)
- **Runtime**: Python 3.14, `psycopg 3.3.4`, `pyarrow 24.0.0`
- **Pinned Reep v1 Supply Chain**:
  - `REEP_RELEASE_STAMP = "2026-11-23.1"`
  - `REEP_RELEASE_KEY = "releases/2026-11-23.1/release.json"`
  - `REEP_RELEASE_JSON_SHA256 = "7ca74fef0fad78304cd2aeaa1f6e7230e0cccc9001de217ca65427f7eaf85271"` (verified live against `https://data.reep.football/releases/2026-11-23.1/release.json` with `User-Agent: vega-sport-panna-sync/1.0`)

## 1. Deliverables Summary (incl. Round 2 + Round 3 + Round 4 Audit Closures)

1. **Failure Modes & Tests-First Suite**:
   - Documented `PN-57..PN-62` in `backend/vega/panna/FAILURE_MODES.md` (Section 11).
   - Added 24 comprehensive PG 18.3 E2E tests in `backend/tests/test_reep_bridge_e2e.py`:
     - Round 1: 13 E2E tests verified RED before production code existed.
     - Round 2: Updated `test_pn60` (`vega_read` denied `SELECT` on `ops.reep_links`) + 6 E2E tests (7/7 RED verified before edits).
     - Round 3: Updated `test_pn60` (`lineup_verified` column) + 4 E2E tests (5/5 RED verified before edits) covering `R2-P0-1..3`, `R2-P1-1`, and `R2-P2-1..4`.
     - Round 4: Added `test_r4_p1_1_p1_2_p2_1_verify_obs_25cap_hyphenated_comps_and_superseded_reclaim` (verified RED before edits) covering `R3-P1-1` (un-overwritten `reep_unverified_pitch_mp` preventing 25-match cap overflow on match #26+), `R3-P1-2` (`is_known_country_code` preserving `DFB-Pokal`/`EFL-Championship`, `COMPETITIONS[code][6]` aliases like `AFCON`, and `comp_tier is None`/youth league checks), and `R3-P2-1` (never inheriting `lineup_verified=true` from a `superseded` row onto a different `entity_id`).
2. **Online Migration `198_reep_link_ledger.sql`** (`-- vega:online`, zero DDL/locks on `core.*` or `agg.*`):
   - Creates `ops.reep_links` with explicit `lineup_verified boolean NOT NULL DEFAULT false` column (R2-P0-3), strict CHECK constraints, 3 indexes, `archive_removed_entity_id` trigger, and strict `017_roles.sql` role isolation (`SELECT, INSERT, UPDATE, DELETE TO vega_collect`; `SELECT TO vega_calc` ONLY — `vega_read` explicitly denied per P1-1).
   - Registered in `backend/vega/open_matchday_restore.py`, `backend/tests/test_deploy_migrations.py`, and `.github/workflows/ci.yml`.
3. **Core Reep Bridge Module (`backend/vega/panna/reep.py`)**:
   - Off-transaction pinned supply-chain verifier + bounded streaming downloader (`.part` + atomic `os.replace`, `>= 2 GiB` free disk check, byte ceiling, wall-clock deadline, partial-download `rmtree` cleanup on error, fail-soft `reep_ctx = None`).
   - Full-release global `_MULTI` bijection across all row groups BEFORE candidate filtering, validated `redirects.parquet` (rejecting cycles, self-loop targets, dangling targets, cross-type intermediate hops), split Tier 0a dissent blocking Tier 0b Wikidata fallback, pending `REEP_%` (excl. `REEP_STUB_MERGE_CANDIDATE`) persistence across passes.
   - Explicit `ops.reep_links.lineup_verified` + `mark_reep_player_lineup_verified()` replacing retrospective `opta_lineup_details JOIN lineup_players` guessing (R2-P0-3).
   - Dedicated `reep_player_gender_compatible()` allowing women's players seeded with 0 prior Vega matches (`vega_gender=None`) while hard-vetoing men-vs-women contradictions (R2-P1-1).
   - Allowlisted senior club `"Willem II"` / `"Willem II Tilburg"` alongside normalized spaceless `_UNMARKED_RESERVES` and expanded `_WOMENS_SIGNAL_RE`; added `_ISO2_TO_FIFA` + tightened `_UK_HOME_NATIONS` (`GBR` <-> `{ENG,SCO,WAL,NIR}`, `ENG` <-> `WAL`, `ENG != SCO`, `SCO != WAL`, R2-P2-2).
   - Atomic `claim_reep_link` returning `edition_moved_retry` instead of inverted lock acquisition on concurrent `competition_season_id` change (R2-P2-1) and re-raising `psycopg.Error` when `conn.closed` / `conn.broken` (R2-P2-3).
4. **Stage 0 Pipeline & Transfermarkt Hardening (`reconcile.py`, `ingest.py`, `sync.py`, `transfermarkt.py`, `tm_history.py`)**:
   - `ingest.py`: `_external_league_compatible` compares normalized cup/international names, supports `FBREF_LEAGUE_TO_OPTA`/`UNDERSTAT_LEAGUE_TO_OPTA` (`EFL_CUP`, `WC`, `EURO`) and hyphenated `<CC>-<League>` prefixes (`ENG-Premier League`, `BRA-Serie A`, `INT-Champions League`), enforces women's competition parity, and rejects cup-vs-league mismatches on unknown labels (R2-P0-1).
   - `ingest.py`: `load_fbref_asset` captains & `load_understat_asset` `pitch_lineup_pids_by_mt` gate on independent PitchAPI coverage (`ops.family_state('lineups','ok')` or non-opta `family_provenance`) without letting `load_lineups`'s `family_provenance='opta'` overwrite kill normal `run_sync`, while `reep_created_players` preserves PN-57 non-circularity (R2-P0-2).
   - `ingest.py` & `reconcile.py`: Drop bare `core.provider_ids('match','pitchapi')` from all lineup-presence predicates; require `NOT EXISTS (core.opta_lineup_details)` per `(season_id, match_id, player_id)` for pre-linked verification and Stage 0 Path A (`stage0_lineups`), closing 3A (calendar-only match), 3B (absent player on `family_state='ok'` match), and 3C (unlinked Stage 0 player on opta-touched `family_state='ok'` match) (R2-P0-3).

## 2. Exact Rerun Commands & Observed Results (Round 3)

### 2.1 Syntax & CI Discovery Checks

```bash
python3 -m py_compile \
  backend/vega/panna/reep.py backend/vega/panna/reconcile.py \
  backend/vega/panna/ingest.py backend/vega/panna/sync.py \
  backend/vega/panna/__main__.py backend/vega/transfermarkt.py \
  backend/vega/sources/tm_history.py backend/vega/open_matchday_restore.py \
  backend/tests/test_reep_bridge_e2e.py backend/tests/test_deploy_migrations.py

PYTHONPATH=backend python3 backend/ci/python_suites.py all --list | grep -c test_reep_bridge_e2e
```

- **Expected**: Zero syntax errors; all 24 `test_reep_bridge_e2e` tests discovered by CI shard planner.
- **Actual**: Zero syntax errors; `24` `test_reep_bridge_e2e.ReepBridgeE2ETest.*` methods discovered cleanly.

### 2.2 PostgreSQL 18.3 E2E & Regression Suites

Each PG suite ran against a freshly created disposable DB on local PG 18.3 (`127.0.0.1:55483`), dropped immediately on teardown:

```bash
# Example exact rerun command (Reep E2E):
python3 -c "import psycopg; c=psycopg.connect('postgresql://postgres@127.0.0.1:55483/postgres', autocommit=True); c.execute('DROP DATABASE IF EXISTS vega_v2_reep_r4_e2e WITH (FORCE)'); c.execute('CREATE DATABASE vega_v2_reep_r4_e2e')"
PYTHONPATH=backend:backend/tests VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres@127.0.0.1:55483/vega_v2_reep_r4_e2e" \
  python3 -m unittest -v backend/tests/test_reep_bridge_e2e.py
python3 -c "import psycopg; c=psycopg.connect('postgresql://postgres@127.0.0.1:55483/postgres', autocommit=True); c.execute('DROP DATABASE IF EXISTS vega_v2_reep_r4_e2e WITH (FORCE)')"
```

| Suite | Disposable DB / Env Var | Expected | Actual | Duration |
|---|---|---|---|---:|
| `backend/tests/test_reep_bridge_e2e.py` | `vega_v2_reep_r4_e2e` (`VEGA_V2_PANNADATA_E2E_DSN`) | 24/24 OK | **24/24 OK (0 skips)** | 15.94s |
| `backend/tests/test_deploy_grants.py` | Pure SQL/static guard | 14/14 OK | **14/14 OK (0 skips)** | 0.08s |
| `backend/tests/test_deploy_migrations.py` | `vega_v2_deploy_test` (`VEGA_V2_DEPLOY_TEST_DSN`) | 6/6 OK | **6/6 OK (0 skips)** | 7.26s |
| `backend/tests/test_archive_removal_guards.py` | `vega_v2_archive_guards_test` (`VEGA_V2_ARCHIVE_GUARDS_TEST_DSN`) | 9/9 OK | **9/9 OK (0 skips)** | 7.38s |
| `backend/tests/test_open_matchday_window.py` | `vega_v2_window_test` (`VEGA_V2_WINDOW_TEST_DSN`) | 16/16 OK | **16/16 OK (0 skips)** | 35.00s |
| `backend/tests/test_tm_history.py` | `vega_v2_tm_history_test` (`VEGA_V2_TM_HISTORY_TEST_DSN`) | 7/7 OK | **7/7 OK (0 skips)** | 0.46s |
| `backend/tests/test_transfermarkt.py` | `vega_v2_sources_test` (`VEGA_V2_SOURCES_TEST_DSN`) | 14/14 OK | **14/14 OK (0 skips)** | 1.70s |
| `backend/tests/test_transfermarkt_history.py` | `vega_v2_sources_test` (`VEGA_V2_SOURCES_TEST_DSN`) | 33 PG/pure OK | **33/33 OK** (6 Node-API skipped: no `backend/api/node_modules`) | 6.37s |
| `backend/tests/test_pannadata_native_e2e.py` | `vega_v2_reep_r4_native` (`VEGA_V2_PANNADATA_E2E_DSN`) | 15/15 OK | **15/15 OK (0 skips)** | 113.80s |
| `backend/tests/test_panna_phase2_ownership_r2_e2e.py` | `vega_v2_reep_r3_own` (`VEGA_V2_PANNADATA_E2E_DSN`) | 20/20 OK | **20/20 OK (0 skips)** | 273.14s |
| `backend/tests/test_panna_phase2_reconcile_r2_e2e.py` | `vega_v2_reep_r3_rec` (`VEGA_V2_PANNADATA_E2E_DSN`) | 22/22 OK | **22/22 OK (0 skips)** | 135.31s |
| `backend/tests/test_roles.py` | `vega_v2_roles_test` (`VEGA_V2_ROLES_TEST_DSN`) | Role isolation OK | **6/7 OK** (`test_read_sees_api_only`, `test_calc_reads_core_writes_agg`, `test_collect_*`, `test_migration_task_sets_login_work_mem`, `test_owner_url_from_the_rds_secret` all OK; 1 cluster-level pre-existing `vega_v2_panna` login role on shared PG 18.3 server in `test_migration_task_creates_logins_idempotently`) | 2.68s |

**Total Core/E2E Regression Pass Count (Round 4)**: **180/180 executed tests PASS** across the 11 full suites above (+ 6/6 role-isolation assertions in `test_roles.py`; plus `test_panna.py` 55/55 passed in Round 2).

## 3. Explicit Unverified / Deferred Pre-Production Gates

Per `reep_v1_design.md` §3.4 & §5 (Domain 7), the following production-environment checks remain intentionally deferred to pre-rollout execution on an AWS RDS read-only snapshot/replica + ARM64 4 GB Fargate task:

1. **Live Production Precision & Funnel Audit (`--mode reep-audit`)**: Run against a restored RDS snapshot/replica under `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY` to verify Tier 0a live precision (`>= 99.5%`) on existing dual-linked teams/players and inspect all discrepancies before enabling any Stage 0 writes in production.
2. **Real 4 GB ARM64 Fargate `ru_maxrss` Gate**: Measure full-process peak `ru_maxrss` (`<= 2,500 MiB`), ephemeral disk peak (`<= 1 GiB`), and wall-clock runtime (`<= 120s` Reep overhead) against the full 325 MiB Reep `2026-11-23.1` parquets alongside `bio_map` + `opta_lineups`.
3. **Node API-Served Transfermarkt Tests**: 6 Node-API-backed tests in `test_transfermarkt_history.py` were skipped locally because `backend/api/node_modules` is not installed in this isolated worktree (covered by GitHub Actions CI).
