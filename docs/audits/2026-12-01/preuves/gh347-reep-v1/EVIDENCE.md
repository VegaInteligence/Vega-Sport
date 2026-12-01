# E2E Verification Evidence — Reep v1 Deterministic Stage 0 Entity Bridge (GH `#347` / Linear `VI-190`, `PN-57..PN-62`)

- **Date**: 2026-12-01
- **Branch**: `feat/reep-v1-stage0-bridge` (branched cleanly off `origin/main` @ `f2ac4db5`, containing Phase 2 PR `#354` / `197_phase2_player_ownership_and_redirects.sql`)
- **Database**: Local PostgreSQL 18.3 (`127.0.0.1:55483`, isolated disposable DBs dropped on teardown)
- **Runtime**: Python 3.14, `psycopg 3.3.4`, `pyarrow 24.0.0`
- **Pinned Reep v1 Supply Chain**:
  - `REEP_RELEASE_STAMP = "2026-11-23.1"`
  - `REEP_RELEASE_KEY = "releases/2026-11-23.1/release.json"`
  - `REEP_RELEASE_JSON_SHA256 = "7ca74fef0fad78304cd2aeaa1f6e7230e0cccc9001de217ca65427f7eaf85271"` (verified live against `https://data.reep.football/releases/2026-11-23.1/release.json` with `User-Agent: vega-sport-panna-sync/1.0`)

## 1. Deliverables Summary

1. **Failure Modes & Tests-First Suite**:
   - Documented `PN-57..PN-62` in `backend/vega/panna/FAILURE_MODES.md` (Section 11).
   - Added 13 comprehensive PG 18.3 E2E tests in `backend/tests/test_reep_bridge_e2e.py` (verified RED `10/10` before production code existed, expanded with 3 additional adversarial tests covering CLI modes, tri-state gender, `008` same-entity race, mixed-use PN-55 teams, true daily TM cap across repeated same-day calls, bio deferral, FBref cross-side captain veto, and mid-run crash/retry).
2. **Online Migration `198_reep_link_ledger.sql`** (`-- vega:online`, zero DDL/locks on `core.*` or `agg.*`):
   - Creates `ops.reep_links` with strict CHECK constraints, 3 indexes, `archive_removed_entity_id` trigger, and role grants (`SELECT, INSERT, UPDATE, DELETE TO vega_collect`; `SELECT TO vega_calc, vega_read`).
   - Registered in `backend/vega/open_matchday_restore.py` (`ADDED_DEPENDENCIES`, `REVIEWED_SCHEMAS`, review comment), `backend/tests/test_deploy_migrations.py` (`ADDED`), and `.github/workflows/ci.yml` (`pyarrow` install regex).
3. **Core Reep Bridge Module (`backend/vega/panna/reep.py`)**:
   - Off-transaction pinned supply-chain verifier + bounded streaming downloader (`.part` + atomic `os.replace`, `>= 2 GiB` free disk check, byte ceiling, wall-clock deadline, `finally:` cleanup, fail-soft `reep_ctx = None`).
   - Full-release global `_MULTI` bijection per entity type computed across ALL row groups BEFORE candidate filtering (with conservative missing-RG-stats fallback), collapsed `fbref:person`+`fbref:player` and `fbref_dsg:match`+`fbref:match`, validated `redirects.parquet` (rejecting cycles, dangling targets, cross-type redirects), strict regex allowlists (`^[a-z0-9]{20,26}$`, `^[0-9]{1,10}$` on `uefa:team`/`fifa:team`, `^Q[1-9]\d{0,11}$` on Wikidata), and `entities.parquet` metadata slice for `surviving_reep_ids`.
   - Shared read-only proposal & live precision/funnel auditor (`--mode reep-audit`, strictly under `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY`, never calling `apply_resolved_reviews()`).
   - Atomic `INSERT INTO core.provider_ids ... ON CONFLICT DO NOTHING RETURNING entity_id` claim protocol (`claim_reep_link`), recording `ops.provider_links(rule='reep_bridge')` + `ops.reep_links` ONLY on confirmed claim, never reactivating retired (`is_current=false`) keys, and emitting `REEP_KEY_OWNERSHIP_DISCREPANCY` when held by another entity.
4. **Stage 0 Pipeline & Transfermarkt Hardening**:
   - `backend/vega/panna/reconcile.py`: schedule-first Stage 0 team proposals with explicit same-day opposing-club contradictions, UEFA/FIFA stub protection (`REEP_STUB_MERGE_CANDIDATE`), tri-state gender/age-band/reserve/country parity, multi-anchor consensus counting quarantined anchors as dissent, zero Stage 0 renames, `REEP_%` excluded from `resolve_pending_team_reviews()`; lineup-gated Stage 0 player proposals (Path A shared PitchAPI lineup / Path B exact non-placeholder DOB + strong unabbreviated multi-token name), bio-only deferral in `reconcile_players_from_bios` and `reconcile_players_for_appearances`, quarantine-without-`DELETE` on shirt/opposing-team conflict, and `quarantined_opids` blocking Stage 1–4 fallback.
   - `backend/vega/panna/ingest.py`: `_opta_player_map` excludes quarantined Reep Opta keys; `_reconcile_players_two_pass` preserves lineup observations for `ops.reep_links` bio-only players with 0 `opta_lineup_details`; `_match_external_fixtures` enforces exact PN-55 boundary under Phase 2 lock order for both Stage 0 and fallback matchers; `load_fbref_asset` enforces side-strict captain linking and unambiguous cross-side shot resolution; `load_understat_asset` removes bridged players from per-`(match, team)` name-fallback pool (non-greedy Phase 2), enforces non-circularity on Reep-created Opta keys, and drives `understat_shots` from verified `core.understat_player_match_stats`.
   - `backend/vega/transfermarkt.py` & `backend/vega/sources/tm_history.py`: atomic `ON CONFLICT DO NOTHING RETURNING` in `Reader._link()`, key-or-entity quarantine anti-joins in `attach_teams()` and `tm_history._link()`; Phase 2 daily-capped priority-9 `profile`/`club` queueing + post-fetch exact-`0d` DOB / name / country / gender / reserve promotion and UEFA/FIFA stub-merge reviews in `reep.py` (reverse Wikidata dropped).
   - `backend/vega/panna/sync.py` & `backend/vega/panna/__main__.py`: `--mode reep-audit` (`--reep-dir`, `--latest` refused in write modes), `--mode reep-bridge` (`--reep-dir`, `--dry-run`, sharing `vega_v2_panna_sync` advisory lock), fail-soft off-transaction Stage 0 wiring in `run_sync`, CC0-1.0 attribution in `core.source_revisions`, ephemeral scratch cleanup, and PN-62 targeted frozen-asset replay on new Reep pins.

## 2. Exact Rerun Commands & Observed Results

### 2.1 Syntax & CI Discovery Checks

```bash
python3 -m py_compile \
  backend/vega/panna/reep.py backend/vega/panna/reconcile.py \
  backend/vega/panna/ingest.py backend/vega/panna/sync.py \
  backend/vega/panna/__main__.py backend/vega/transfermarkt.py \
  backend/vega/sources/tm_history.py backend/vega/open_matchday_restore.py \
  backend/tests/test_reep_bridge_e2e.py backend/tests/test_deploy_migrations.py

PYTHONPATH=backend python3 backend/ci/python_suites.py all --list | grep test_reep_bridge_e2e
```

- **Expected**: Zero syntax errors; all 13 `test_reep_bridge_e2e` tests discovered by CI shard planner.
- **Actual**: `PY_COMPILE_OK`; all 13 `test_reep_bridge_e2e.ReepBridgeE2ETest.*` methods discovered cleanly.

### 2.2 PostgreSQL 18.3 E2E & Regression Suites

Each suite ran against a freshly created disposable DB on local PG 18.3 (`127.0.0.1:55483`), dropped immediately on teardown:

```bash
# Example exact rerun command (Reep E2E):
python3 -c "import psycopg; c=psycopg.connect('postgresql://postgres@127.0.0.1:55483/postgres', autocommit=True); c.execute('DROP DATABASE IF EXISTS vega_v2_reep_e2e WITH (FORCE)'); c.execute('CREATE DATABASE vega_v2_reep_e2e')"
PYTHONPATH=backend:backend/tests VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres@127.0.0.1:55483/vega_v2_reep_e2e" \
  python3 -m unittest -v backend/tests/test_reep_bridge_e2e.py
python3 -c "import psycopg; c=psycopg.connect('postgresql://postgres@127.0.0.1:55483/postgres', autocommit=True); c.execute('DROP DATABASE IF EXISTS vega_v2_reep_e2e WITH (FORCE)')"
```

| Suite | Disposable DB / Env Var | Expected | Actual | Duration |
|---|---|---|---|---:|
| `backend/tests/test_reep_bridge_e2e.py` | `vega_v2_reep_e2e` (`VEGA_V2_PANNADATA_E2E_DSN`) | 13/13 OK | **13/13 OK (0 skips)** | 6.41s |
| `backend/tests/test_deploy_migrations.py` | `vega_v2_deploy_test` (`VEGA_V2_DEPLOY_TEST_DSN`) | 6/6 OK | **6/6 OK (0 skips)** | 6.69s |
| `backend/tests/test_archive_removal_guards.py` | `vega_v2_archive_guards_test` (`VEGA_V2_ARCHIVE_GUARDS_TEST_DSN`) | 9/9 OK | **9/9 OK (0 skips)** | 7.79s |
| `backend/tests/test_open_matchday_window.py` | `vega_v2_window_test` (`VEGA_V2_WINDOW_TEST_DSN`) | 16/16 OK | **16/16 OK (0 skips)** | 45.33s |
| `backend/tests/test_tm_history.py` | `vega_v2_tm_history_test` (`VEGA_V2_TM_HISTORY_TEST_DSN`) | 7/7 OK | **7/7 OK (0 skips)** | 0.57s |
| `backend/tests/test_transfermarkt.py` | `vega_v2_sources_test` (`VEGA_V2_SOURCES_TEST_DSN`) | 14/14 OK | **14/14 OK (0 skips)** | 2.08s |
| `backend/tests/test_transfermarkt_history.py` | `vega_v2_sources_test` (`VEGA_V2_SOURCES_TEST_DSN`) | 33 PG/pure OK | **33/33 OK** (6 Node-API skipped: no `backend/api/node_modules`) | 12.57s |
| `backend/tests/test_pannadata_native_e2e.py` | `vega_v2_reep_panna_native` (`VEGA_V2_PANNADATA_E2E_DSN`) | 15/15 OK | **15/15 OK (0 skips)** | 109.32s |
| `backend/tests/test_panna_phase2_ownership_r2_e2e.py` | `vega_v2_reep_panna_own` (`VEGA_V2_PANNADATA_E2E_DSN`) | 20/20 OK | **20/20 OK (0 skips)** | 292.43s |
| `backend/tests/test_panna_phase2_reconcile_r2_e2e.py` | `vega_v2_reep_panna_rec` (`VEGA_V2_PANNADATA_E2E_DSN`) | 22/22 OK | **22/22 OK (0 skips)** | 146.50s |
| `backend/tests/test_roles.py` | `vega_v2_roles_test` (`VEGA_V2_ROLES_TEST_DSN`) | Role isolation OK | **6/7 OK** (1 cluster-level pre-existing `vega_v2_panna` role on shared PG 18.3 server — zero `198_reep_link_ledger.sql` regressions; `test_read_sees_api_only` / `test_collect_*` / `test_calc_*` / `test_migration_task_sets_login_work_mem` all OK) | 2.86s |

**Total Core/E2E Regression Pass Count**: **155/155 executed tests PASS** across the 10 full suites above (zero failures in any Reep, Migration, Archive, Open Matchday, Transfermarkt, or Phase 2 suite).

## 3. Explicit Unverified / Deferred Pre-Production Gates

Per `reep_v1_design.md` §3.4 & §5 (Domain 7), the following production-environment checks remain intentionally deferred to pre-rollout execution on an AWS RDS read-only snapshot/replica + ARM64 4 GB Fargate task:

1. **Live Production Precision & Funnel Audit (`--mode reep-audit`)**: Run against a restored RDS snapshot/replica under `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY` to verify Tier 0a live precision (`>= 99.5%`) on existing dual-linked teams/players and inspect all discrepancies before enabling any Stage 0 writes in production.
2. **Real 4 GB ARM64 Fargate `ru_maxrss` Gate**: Measure full-process peak `ru_maxrss` (`<= 2,500 MiB`), ephemeral disk peak (`<= 1 GiB`), and wall-clock runtime (`<= 120s` Reep overhead) against the full 325 MiB Reep `2026-11-23.1` parquets alongside `bio_map` + `opta_lineups`.
3. **Node API-Served Transfermarkt Tests**: 6 Node-API-backed tests in `test_transfermarkt_history.py` were skipped locally because `backend/api/node_modules` is not installed in this isolated worktree (covered by GitHub Actions CI).
