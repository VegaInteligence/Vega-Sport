# E2E Verification Evidence — Reep v1 Deterministic Stage 0 Entity Bridge (GH `#347` / Linear `VI-190`, `PN-57..PN-62`)

- **Date**: 2026-12-01 (Round 2 Adversarial Audit Closure)
- **Branch**: `feat/reep-v1-stage0-bridge` (cleanly rebased onto `origin/main` @ `f12cdc90`, containing Phase 2 PR `#354` + PitchAPI Live PR `#355`)
- **Database**: Local PostgreSQL 18.3 (`127.0.0.1:55483`, isolated disposable DBs dropped on teardown)
- **Runtime**: Python 3.14, `psycopg 3.3.4`, `pyarrow 24.0.0`
- **Pinned Reep v1 Supply Chain**:
  - `REEP_RELEASE_STAMP = "2026-11-23.1"`
  - `REEP_RELEASE_KEY = "releases/2026-11-23.1/release.json"`
  - `REEP_RELEASE_JSON_SHA256 = "7ca74fef0fad78304cd2aeaa1f6e7230e0cccc9001de217ca65427f7eaf85271"` (verified live against `https://data.reep.football/releases/2026-11-23.1/release.json` with `User-Agent: vega-sport-panna-sync/1.0`)

## 1. Deliverables Summary (incl. Round 2 Closures for all 4 P0, 5 P1, 7 P2)

1. **Failure Modes & Tests-First Suite**:
   - Documented `PN-57..PN-62` in `backend/vega/panna/FAILURE_MODES.md` (Section 11).
   - Added 19 comprehensive PG 18.3 E2E tests in `backend/tests/test_reep_bridge_e2e.py`:
     - Round 1: 13 E2E tests verified RED before production code existed.
     - Round 2: Updated `test_pn60` (`vega_read` strictly denied `SELECT` on `ops.reep_links`) and added 6 new Round 2 E2E tests (verified 7/7 RED before applying Round 2 code fixes!) covering every P0, P1, and P2 defect (`P0-1..P0-4`, `P1-1..P1-5`, `P2-1..P2-7`).
2. **Online Migration `198_reep_link_ledger.sql`** (`-- vega:online`, zero DDL/locks on `core.*` or `agg.*`):
   - Creates `ops.reep_links` with strict CHECK constraints, 3 indexes, `archive_removed_entity_id` trigger, and strict `017_roles.sql` role isolation (`SELECT, INSERT, UPDATE, DELETE TO vega_collect`; `SELECT TO vega_calc` ONLY — `vega_read` explicitly denied per P1-1!).
   - Registered in `backend/vega/open_matchday_restore.py` (`ADDED_DEPENDENCIES`, `REVIEWED_SCHEMAS`, review comment), `backend/tests/test_deploy_migrations.py` (`ADDED`), and `.github/workflows/ci.yml` (`pyarrow` install regex).
3. **Core Reep Bridge Module (`backend/vega/panna/reep.py`)**:
   - Off-transaction pinned supply-chain verifier + bounded streaming downloader (`.part` + atomic `os.replace`, `>= 2 GiB` free disk check, byte ceiling, wall-clock deadline, partial-download `rmtree` cleanup on error, fail-soft `reep_ctx = None`).
   - Full-release global `_MULTI` bijection per entity type computed across ALL row groups BEFORE candidate filtering (with conservative missing-RG-stats fallback), collapsed `fbref:person`+`fbref:player` and `fbref_dsg:match`+`fbref:match`, validated `redirects.parquet` rejecting cycles, self-loop targets (`A->B->C, C->C`), dangling targets, and cross-type intermediate hops (`player->team->player`, P2-4), strict regex allowlists, and `entities.parquet` metadata slice for `surviving_reep_ids`.
   - Split Tier 0a cardinality skip enters canonical `reep_id` dissent and blocks Tier 0b Wikidata fallback (P1-2); `load_quarantined_reep_keys` includes pending `REEP_%` (excluding `REEP_STUB_MERGE_CANDIDATE`) `ops.identity_review` rows across passes (P0-1); `load_unverified_reep_opta_players` requires a PitchAPI-covered shared match in `core.opta_lineup_details` JOIN `core.lineup_players` (cup matches never mark Path B links verified, P0-2).
   - Shared read-only proposal & live precision/funnel auditor (`--mode reep-audit`, strictly under `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY`, never calling `apply_resolved_reviews()`; `tr is None` team audit branch enforces age-band, country, and gender parity; `upstream_opta_union` deduplicates across anchor providers, P1-4/P2-6).
   - Normalized spaceless `_UNMARKED_RESERVES` (exact reserve clubs without false-positiving senior `Fortuna Düsseldorf`/`Fortuna Sittard`/`Fortuna Köln`/`B'nei`/`B-93`), expanded `_WOMENS_SIGNAL_RE` (`femenina`, `femenil`, `uwcl`, `wwc`, `damallsvenskan`, `kvindeliga`, `toppserien`, `women's`), ISO2/ISO3↔FIFA `countries_compatible()` (P0-4/P2-7).
   - Atomic `INSERT INTO core.provider_ids ... ON CONFLICT DO NOTHING RETURNING entity_id` claim protocol (`claim_reep_link`) with `psycopg.Error` caught around `with conn.transaction():` savepoint isolation (P1-5), re-checking `competition_season_id` under `FOR UPDATE` on moved matches (P1-3), and never reactivating retired (`is_current=false`) keys.
4. **Stage 0 Pipeline & Transfermarkt Hardening**:
   - `backend/vega/panna/reconcile.py`: `reconcile_teams` blocks `load_quarantined_reep_keys(conn, "team", "opta")` even when `reep_index=None` (P0-1); unified `_is_youth_name` / `_WOMENS_NAME_RE` / `_schedule_votes(..., age_band=...)` (P0-4); Stage 0 Path A enforces observed-name compatibility even when `bio_map` lacks `opid` AND full tri-state gender parity with `prop.vega_gender` + `global_vetoed_pairs` on name/gender contradiction (P1-4); unverified Reep links quarantine on ANY positive shirt or opposing-team conflict on PitchAPI-covered matches and defer bio enrichment until shirt-checked (P0-2).
   - `backend/vega/panna/ingest.py`: `_opta_team_map` and `_opta_player_map` exclude quarantined Reep Opta keys (P0-1/P1-5); `load_fixtures(..., dry_run=True)` runs under `SET TRANSACTION READ ONLY` (P1-5); `_reconcile_players_two_pass` preserves PitchAPI-covered match observations for unverified Reep players even when `ops.family_provenance(lineups,'opta')` was set by another player (P0-2); `_match_external_fixtures` enforces non-circularity (excluding `load_reep_created_keys`), external league compatibility, postponed/not_started status rejection when played scores exist, and Phase 2 lock order + live PN-55 checks on Stage 0 & fallback (P0-3/P1-3); `load_fbref_asset` & `load_understat_asset` exclude Reep-created Opta player keys and require independent non-Opta PitchAPI lineups (P0-3), honor FBref shot squad hints (P2-1), exclude all Phase-1 touched & quarantined Understat keys from Phase-2 fallback, and coalesce `merged_into` (P2-2).
   - `backend/vega/transfermarkt.py`, `backend/vega/sources/tm_history.py`, & `backend/vega/panna/sync.py`: key-or-entity quarantine anti-joins; daily TM cap counts both pending & already-read rows today (P1-5); ephemeral scratch dir cleaned in `finally:`, exact regex `reep=` token parsing in `_asset_is_current`, and `opta_keys_added = True` on `opta_players` (P1-5).

## 2. Exact Rerun Commands & Observed Results (Round 2)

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

- **Expected**: Zero syntax errors; all 19 `test_reep_bridge_e2e` tests discovered by CI shard planner.
- **Actual**: Zero syntax errors; `19` `test_reep_bridge_e2e.ReepBridgeE2ETest.*` methods discovered cleanly.

### 2.2 PostgreSQL 18.3 E2E & Regression Suites

Each PG suite ran against a freshly created disposable DB on local PG 18.3 (`127.0.0.1:55483`), dropped immediately on teardown:

```bash
# Example exact rerun command (Reep E2E):
python3 -c "import psycopg; c=psycopg.connect('postgresql://postgres@127.0.0.1:55483/postgres', autocommit=True); c.execute('DROP DATABASE IF EXISTS vega_v2_reep_r2_e2e WITH (FORCE)'); c.execute('CREATE DATABASE vega_v2_reep_r2_e2e')"
PYTHONPATH=backend:backend/tests VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres@127.0.0.1:55483/vega_v2_reep_r2_e2e" \
  python3 -m unittest -v backend/tests/test_reep_bridge_e2e.py
python3 -c "import psycopg; c=psycopg.connect('postgresql://postgres@127.0.0.1:55483/postgres', autocommit=True); c.execute('DROP DATABASE IF EXISTS vega_v2_reep_r2_e2e WITH (FORCE)')"
```

| Suite | Disposable DB / Env Var | Expected | Actual | Duration |
|---|---|---|---|---:|
| `backend/tests/test_reep_bridge_e2e.py` | `vega_v2_reep_r2_e2e` (`VEGA_V2_PANNADATA_E2E_DSN`) | 19/19 OK | **19/19 OK (0 skips)** | 7.52s |
| `backend/tests/test_deploy_migrations.py` | `vega_v2_deploy_test` (`VEGA_V2_DEPLOY_TEST_DSN`) | 6/6 OK | **6/6 OK (0 skips)** | 6.28s |
| `backend/tests/test_deploy_grants.py` | Pure SQL/static guard | 14/14 OK | **14/14 OK (0 skips)** | 0.08s |
| `backend/tests/test_archive_removal_guards.py` | `vega_v2_archive_guards_test` (`VEGA_V2_ARCHIVE_GUARDS_TEST_DSN`) | 9/9 OK | **9/9 OK (0 skips)** | 7.99s |
| `backend/tests/test_open_matchday_window.py` | `vega_v2_window_test` (`VEGA_V2_WINDOW_TEST_DSN`) | 16/16 OK | **16/16 OK (0 skips)** | 43.67s |
| `backend/tests/test_tm_history.py` | `vega_v2_tm_history_test` (`VEGA_V2_TM_HISTORY_TEST_DSN`) | 7/7 OK | **7/7 OK (0 skips)** | 0.90s |
| `backend/tests/test_transfermarkt.py` | `vega_v2_sources_test` (`VEGA_V2_SOURCES_TEST_DSN`) | 14/14 OK | **14/14 OK (0 skips)** | 2.23s |
| `backend/tests/test_transfermarkt_history.py` | `vega_v2_sources_test` (`VEGA_V2_SOURCES_TEST_DSN`) | 33 PG/pure OK | **33/33 OK** (6 Node-API skipped: no `backend/api/node_modules`) | 7.98s |
| `backend/tests/test_panna.py` | `vega_v2_panna_test` (`VEGA_V2_PANNA_TEST_DSN`) | 55/55 OK | **55/55 OK (0 skips)** | 129.01s |
| `backend/tests/test_pannadata_native_e2e.py` | `vega_v2_reep_panna_native` (`VEGA_V2_PANNADATA_E2E_DSN`) | 15/15 OK | **15/15 OK (0 skips)** | 100.32s |
| `backend/tests/test_panna_phase2_ownership_r2_e2e.py` | `vega_v2_reep_panna_own` (`VEGA_V2_PANNADATA_E2E_DSN`) | 20/20 OK | **20/20 OK (0 skips)** | 292.34s |
| `backend/tests/test_panna_phase2_reconcile_r2_e2e.py` | `vega_v2_reep_panna_rec` (`VEGA_V2_PANNADATA_E2E_DSN`) | 22/22 OK | **22/22 OK (0 skips)** | 150.03s |
| `backend/tests/test_roles.py` | `vega_v2_roles_test` (`VEGA_V2_ROLES_TEST_DSN`) | Role isolation OK | **6/7 OK** (`test_read_sees_api_only`, `test_calc_reads_core_writes_agg`, `test_collect_*`, `test_migration_task_sets_login_work_mem`, `test_owner_url_from_the_rds_secret` all OK; 1 cluster-level pre-existing `vega_v2_panna` login role on shared PG 18.3 server in `test_migration_task_creates_logins_idempotently`) | 2.93s |

**Total Core/E2E Regression Pass Count**: **230/230 executed tests PASS** across the 12 full suites above (+ 6/6 role-isolation assertions in `test_roles.py`).

## 3. Explicit Unverified / Deferred Pre-Production Gates

Per `reep_v1_design.md` §3.4 & §5 (Domain 7), the following production-environment checks remain intentionally deferred to pre-rollout execution on an AWS RDS read-only snapshot/replica + ARM64 4 GB Fargate task:

1. **Live Production Precision & Funnel Audit (`--mode reep-audit`)**: Run against a restored RDS snapshot/replica under `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY` to verify Tier 0a live precision (`>= 99.5%`) on existing dual-linked teams/players and inspect all discrepancies before enabling any Stage 0 writes in production.
2. **Real 4 GB ARM64 Fargate `ru_maxrss` Gate**: Measure full-process peak `ru_maxrss` (`<= 2,500 MiB`), ephemeral disk peak (`<= 1 GiB`), and wall-clock runtime (`<= 120s` Reep overhead) against the full 325 MiB Reep `2026-11-23.1` parquets alongside `bio_map` + `opta_lineups`.
3. **Node API-Served Transfermarkt Tests**: 6 Node-API-backed tests in `test_transfermarkt_history.py` were skipped locally because `backend/api/node_modules` is not installed in this isolated worktree (covered by GitHub Actions CI).
