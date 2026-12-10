# GH #374 / VI-197 — E2E Verification Evidence

- **Date**: 2026-12-04
- **Branch**: `fix/deploy-home-dependabot-codex`
- **Issue**: GitHub [#374](https://github.com/VegaInteligence/Vega-Sport/issues/374) / Linear [VI-197](https://linear.app/vegainteligence/issue/VI-197/fixapisecuritypanna-eliminate-apireadhome-503-deploy-timeouts-upgrade)
- **Failure-mode specs**:
  - `docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md` (`GH374-1..GH374-4`)
  - `backend/vega/panna/FAILURE_MODES.md` (`PN-93`)
  - `backend/vega/live/FAILURE_MODES.md` (`PL-52..PL-54`)

## 1. Setup & Environment

- **PostgreSQL**: 18.3 (`postgres:18.3` container on `127.0.0.1:55483`, `jit=off` matching RDS `vega-football-db-postgres` parameter group `vega-v2-database-parameters-ax12lfwh1rgd`).
- **Runtimes**: Node.js `v26.4.0`, Python `3.14.6` (`psycopg`, `pyarrow`, `urllib3`).
- **Roles exercised**: `vega_read` (Read API & `EXPLAIN`), split production roles `vega_collect` + `vega_calc` (Panna E2E & migration tests).

## 2. Production Root-Cause Evidence (Deploy 503 Failures)

- **Failing Deploy runs**: `47337325542`, `47246188214`, `47141451201`, `47009590216`, `47007828077`, `46891464043` (`components=all`) all failed at Step 12 (`infra/aws/smoke-favourites.mjs`) with:
  `favourites: FAILED the home of 2026/2027: status 503 DATA_UNAVAILABLE`
  (followed by `47337120878` `components=worker` blocked by incomplete live config state, and `47334779605`/`46793412725` rejected by `check_deploy_ci.py` while CI was still `in_progress`).
- **Real user use case**: `GET /api/read/home?season=2026/2027&leagues=all` (and `2025/2026&leagues=all`), triggered by `dashboard/frontend/src/server/home-bootstrap.js` whenever a visitor selects « Toutes les compétitions » (`focus === "all"`), as well as Deploy Step 12 smoke verification.
- **RDS Performance Insights (`db-BZEMZGMYZCMRVAHFFRURTVG4MQ`, `vega_v2_read`)**: `/*vega:v2:home*/` accounted for >80% of read DB load, with 67% `IO:DataFileRead` wait and 32% CPU, repeatedly exceeding the 8,000 ms `statement_timeout` (`57014`) on cold cache after `2026/2027` grew to 115 editions / 22,238 matches.
- **Local PG 18.3 115-edition / 22,080-match before vs after benchmark (`jit=off`)**:
  - **Before (`ee0d3de2`)**:
    - `archive=false`: `Planning=43.8ms`, `Execution=519.6ms`, `shared_bufs=42,547`, **`temp_bufs=7,023`** (56 MB temp disk spills from full-season `fixture_source`/`fixtures`/`matches` materialization; `week_apps` 27,513 buffers; `player_grade_editions` full-table Seq Scan across seasons; `Planning Buffers=4,004` cold).
    - `archive=true`: `Execution=386.9ms`, `shared_bufs=42,547`, **`temp_bufs=7,023`**.
  - **After (`GH374` + `199_home_read_performance.sql`)**:
    - `archive=false`: `Planning=42.8ms`, **`Execution=167.1ms` (`3.1×` faster)**, `shared_bufs=27,202`, **`temp_bufs=0` (100% eliminated)**, `diffs=0` (bit-for-bit identical across every column of the snapshot).
    - `archive=true`: **`Execution=150.6ms` (`2.6×` faster)**, `shared_bufs=27,102`, **`temp_bufs=0`**, `diffs=0`.
    - Key plan changes verified via `EXPLAIN (ANALYZE, BUFFERS)`:
      - `window_match_ids`: `Index Scan` on `matches_season_utc_day` (`72 buffers`, `1.7ms`).
      - `next_change_kickoffs`: lean `api.home_match_meta` (`35 buffers`, `0.8ms`).
      - `agg.player_grade_editions`: `Bitmap Index Scan` on `player_grade_editions_pkey` (zero cross-season Seq Scan).
      - `week_apps`: lean `api.home_graded_appearances` (`27,513` → `4,033` buffers, `6.8×` reduction; zero `core.players`/`core.teams`/`core.assets`/`agg.match_zeros` joins on all weekly appearances; `api.home_player_names` probed only for the `potw_rank=1 OR other_rank<=10` shortlist).
      - `records` + `featured`: plan-time season partition pruning (`5×` fewer cold planning buffers: `4,004` → `814`).

## 3. Red-Before-Code Verification

All three workstreams failed RED before implementation:

1. `GH374-1` (`backend/api/test/gh374-home-scale.test.mjs`):
   - Failed structural check: `AssertionError: homeReadQuery must not materialize all season api.fixtures`
   - Failed EXPLAIN scale check: `AssertionError: homeReadQuery must use matches_season_utc_day index for windowed match lookup`
2. `GH374-3` (`test_VAGUE2_6_urllib3_pooling_and_requirements`):
   - Failed: `AssertionError: (2, 7, 0) not greater than or equal to (2, 8, 0) : urllib3 must be >= 2.8.0 to patch CVE-2026-97687/88/89, found (2, 7, 0)`
3. `PN-93` (`test_pn93_pr373_codex_followups`):
   - Failed: `AssertionError: unexpectedly None : PN-93a: current-alias unresolved match_action player must NOT be deleted`
4. `PL-52` (PR #370 Codex P2 `4793606436`, `test_pl52_pr370_codex_flush_pending_embargo_enforces_shared_deadline`):
   - Failed: `AssertionError: 10 != 0 : PL-52: max_wall_seconds=0 must not perform writes, got 10`
5. `PL-53` + `PL-54` (PR #362 Codex P2s `4769795782` & `4769983357` + PR #375 Codex P1 `4801513049` & P2 `4801731170`, `test_pl53_pl54_pr362_codex_missing_core_audit_and_funnel_retry`):
   - Failed: `AssertionError: None != ['no_core_view']` (missing core audit skipped); funnel retry + idempotent `check_seq` / `resolved_by_seq` recovery verified GREEN.
   - PR #375 Codex P1 (`4801513049`): Failed RED (`AssertionError: 1796504700.0 is not an instance of <class 'int'>`) before switching `pending_handoff_funnel["now"]` to `int(now.timestamp())` and adding recursive `_ddb_value()` float→`Decimal` normalization in `DynamoStore._item()` and `touch_watermarks()`, then verified GREEN with real boto3 `TypeSerializer` round-trip.
   - PR #375 Codex P2 (`4801731170`): Failed RED (`AssertionError: '2026-12-05' not found in {'utc_day': '2026-12-06', ..., 'resolved_by_seq': {'5': 1}}`) before keying `pending_handoff_funnel` per `utc_day` (`_pending_funnel_by_day()`), then verified GREEN (Day 1 and Day 2 stored and flushed independently with zero cross-day leak).
   - PR #375 Codex P2 (`4801731147`, `gh374-home-scale.test.mjs`): Failed RED (`199_home_read_performance.sql builds a blocking core.matches index and must not be marked -- vega:online`) before removing `-- vega:online`, then verified GREEN (`gh374-home-scale` 3/3, `test_deploy_migrations` 6/6).
6. `GH374-4` (PR #361 Codex P1 `4769791956`, `test_C6_pr361_codex_disposable_db_guard_rejects_local_dev_db` + `CloneTest.test_C6_only_a_suite_s_own_base_on_a_local_server`):
   - Failed: `template_base.clone()` accepted and dropped/recreated `vega_v2_local`, `vega_v2_dev`, `vega_v2_prod`, `vega_v2_staging`, and `vega_v2_custom` (stray DBs dropped before GREEN re-run).

## 4. Exact Rerun Commands & Observed Results (All Green)

```bash
# 1. Full Node Read API suite (489 tests including gh374-home-scale, home*, site-speed-max, public-cold-reads, perf-read-api, smoke-favourites)
PYTHONPATH=backend VEGA_V2_API_NODE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_api_node_test" npm test --prefix backend/api

# 2. Deployment migration replay from production baseline (including 199_home_read_performance.sql, non-online so deploy.sh stops collection services)
PYTHONPATH=backend VEGA_V2_DEPLOY_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_deploy_test" python3 -m unittest backend.tests.test_deploy_migrations

# 3. Worker, urllib3==2.8.0 floor, site-speed, and forecast suites
PYTHONPATH=backend VEGA_V2_AGG_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_worker_test" python3 -m unittest backend.tests.test_vague2_worker_optimisations backend.tests.test_site_speed_optimisations backend.tests.test_forecast

# 4. CI zone mapping guard
PYTHONPATH=backend python3 -m unittest backend.tests.test_ci_zones

# 5. Panna PN-86..PN-93 E2E suites (real PG 18.3 + vega_collect / vega_calc split roles)
PYTHONPATH=backend VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_panna_res_pn93" python3 -m unittest backend.tests.test_panna_tricky_closure_pn89_e2e backend.tests.test_panna_residuals_pn86_pn88_e2e backend.tests.test_panna_phase2c_e2e

# 6. Calculator api.* view inventory check (201 views after 199_home_read_performance.sql)
PYTHONPATH=backend:backend/tests VEGA_V2_AGG_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_agg_test" python3 -m unittest test_calculator.ApiViewTest

# 7. PR #370 (PL-52), PR #362 (PL-53/PL-54), and PR #361 (GH374-4) full regression suites
VEGA_V2_LIVE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_live_test" PYTHONPATH=backend:backend/tests python3 -m unittest test_live test_live_pitchapi_e2e
VEGA_V2_LIVE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_td_stream" PYTHONPATH=backend:backend/tests python3 -m unittest test_live_pitchapi_stream_e2e
VEGA_V2_CLONE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_clone_test" PYTHONPATH=backend:backend/tests python3 -m unittest test_template_base
VEGA_V2_SOURCES_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_sources_test" PYTHONPATH=backend:backend/tests python3 -m unittest test_transfermarkt test_transfermarkt_history
VEGA_V2_TM_HISTORY_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_tm_history_test" PYTHONPATH=backend:backend/tests python3 -m unittest test_tm_history
```

| Suite | Result | Duration | Notes |
|---|---|---|---|
| `npm test --prefix backend/api` | **489/489 PASS** | 263.0 s | Includes `gh374-home-scale.test.mjs` (3/3), `home.test.mjs`, `site-speed-max.test.mjs`, `public-cold-reads.test.mjs`, `perf-read-api.test.mjs`, `smoke-favourites.test.mjs` |
| `test_deploy_migrations` | **6/6 PASS** | 6.5 s | `199_home_read_performance.sql` applies idempotently on production baseline (without `-- vega:online`) |
| `test_vague2_worker_optimisations` + `test_site_speed_optimisations` + `test_forecast` | **68/68 PASS** | 17.1 s | Confirms `urllib3==2.8.0` floor, `PoolManager` usage, and site-speed contracts |
| `test_ci_zones` | **31/31 PASS** | 6.0 s | All changed paths map cleanly to CI zones |
| `test_calculator.ApiViewTest` | **6/6 PASS** | 1.9 s | Confirms `201` `api.*` views and grants |
| `test_panna_tricky_closure_pn89_e2e` + `test_panna_residuals_pn86_pn88_e2e` | **13/13 PASS** | 98.9 s | Verifies `PN-93a/b/c` (PR #373 Codex follow-ups) |
| `test_panna_phase2c_e2e` | **8/8 PASS** | 60.0 s | Regression check on Phase 2c ownership & replay |
| `test_live` + `test_live_pitchapi_e2e` | **30/30 PASS** | 8.2 s | Includes `PL-53`/`PL-54` (`test_pl53_pl54_pr362_codex_missing_core_audit_and_funnel_retry`: missing/unsettled core audit, 30 s throttle bypass, restart recovery, zero double-count via `check_seq`/`resolved_by_seq`) |
| `test_live_pitchapi_stream_e2e` | **169/169 PASS** | 36.1 s | Includes `PL-52` (`test_pl52_pr370_codex_flush_pending_embargo_enforces_shared_deadline`) |
| `test_template_base` | **14/14 PASS** | 21.9 s | Includes `GH374-4` (`test_C6_pr361_codex_disposable_db_guard_rejects_local_dev_db` + `CloneTest.test_C6`) |
| `test_transfermarkt` + `test_transfermarkt_history` | **58/58 PASS** | 14.7 s | Confirms tightened disposable local DB guards still accept `vega_v2_sources_test` |
| `test_tm_history` | **8/8 PASS** | 0.7 s | Confirms tightened disposable local DB guard still accepts `vega_v2_tm_history_test` |

**Total verified local runs**: **900 / 900 PASS** (0 failures, 0 skipped; excluding duplicate `test_ci_zones` re-run). Temporary benchmark DB `vega_v2_home_bench` and the 5 stray RED DBs (`vega_v2_local`, `vega_v2_dev`, `vega_v2_prod`, `vega_v2_staging`, `vega_v2_custom`) dropped cleanly.

## 5. Follow-up Optimization `GH374-5` (Post-Deploy `47369538005` Cold-Cache Remediation, Branch `perf/home-read-cold-cache`)

- **Post-deploy production observation (`main@3c8d5076`, Deploy run `47369538005`)**:
  - PR #375 landed cleanly (Steps 1–11c succeeded; Dependabot Alerts #1–#3 automatically marked `fixed`), but Step 12 (`smoke-favourites.mjs`) still hit `503 DATA_UNAVAILABLE` on cold cache immediately after deploy (`2026/2027&leagues=all`: `3,405 ms` warm; `2025/2026&leagues=all`: `6,591 ms` warm; `smoke-favourites.mjs` passed once CloudFront warmed).
  - Root cause: unpartitioned 400-column `agg.player_season_stats` lacked a covering `(season_id, competition_season_id, player_id)` index (random heap fetches across multi-season rows), `agg.player_grade_editions` & `agg.player_match_grades` lacked covering indexes, and `homeReadQuery` still scanned 15-join `api.fixtures` across all window matches and dirty editions, probed `core.provider_ids` per window team (~1,380 probes), and looped `best_featured` across all `week_apps`.
- **Implementation (`backend/sql/201_home_read_ultra.sql` without `-- vega:online` + `backend/api/src/routes/home.mjs`)**:
  - 4 covering indexes (`player_season_stats_home_leaders`, `player_grade_editions_home_leaders`, `player_match_grades_home_week` `WHERE z IS NOT NULL`, `player_match_stats_home_weekly` `WHERE minutes_played >= 60`) + 5 lean views (`api.home_match_dates`, `api.home_window_matches`, `api.home_team_names`, `api.home_team_profiles`, `api.home_weekly_grades` joining `core.player_match_stats.minutes_played >= 60` with `agg.player_match_grades.z IS NOT NULL` via covering IOS; `207` total `api.*` views after PR #377's `200_cup_match_details.sql`).
  - **PR #378 Codex P2 (`4803225610`)**: reproduced RED (`CODEX_RED_EXIT=1`, `bestOfFeatured` returned `p_aaaab2` instead of `p_aaaab4` when `minutes_played` was corrected `59→60` while `g.minutes` stayed `59`), fixed via partial covering index `player_match_stats_home_weekly` + `api.home_weekly_grades` live `s.minutes_played >= 60` join before deduplication & shortlist ranking (verified GREEN for both `59→60` inclusion and `60→59` exclusion preserving the player's other eligible weekly appearance).
  - `scope_editions` + pure `api.home_match_dates` 2-branch `window_raw`, `featured_club_keys` resolving only `lists.clubs` (~20 clubs via `api.internal_id`) + `window_team_names` via `api.home_team_names`, `ranks`/`streak` joined on `team_internal_id`, `best_featured` pinned to `ga.match_id = (SELECT match_id FROM featured)`, `display_fixtures` restricted to final ~25–35 displayed matches, `week_apps` on `api.home_weekly_grades`, `season_stats` on `player_season_stats_home_leaders` without upfront `player_grade_editions` join, `importance` only on `billboard_window ∪ upcoming_picked`, and `dirty` filtered to `simpleLeagues ∪ uefa` via `api.home_window_matches`.
- **115-edition / 22,080-match / 180,000-appearance / 3-season (103,500 `player_season_stats`) PG 18.3 benchmark (`jit=off`, `vega_read`)**:
  - `CLEAN (archive=false)`: `39,003` → **`17,102` shared buffers (`2.28×` fewer)**, `176.3 ms` → **`144.3 ms`**, `Temp=0`, **`player_season_stats_home_leaders` Index-Only Scan (`Heap Fetches=0`)**, **`PARITY: IDENTICAL (diffs=0)`**.
  - `CLEAN (archive=true)`: `39,003` → **`17,102` shared buffers (`2.28×` fewer)**, `171.1 ms` → **`147.0 ms`**, `Temp=0`, **`PARITY: IDENTICAL (diffs=0)`**.
  - `ALL 115 DIRTY (archive=false)`: `61,314` → **`17,968` shared buffers (`3.41×` fewer)**, `243.8 ms` → **`159.1 ms`**, `Temp=0`, **`PARITY: IDENTICAL (diffs=0)`**.
  - `gh374-home-scale.test.mjs` 40-edition DB: `1,310` shared buffers (`42.8 ms` exec), verified RED before code (`RED_EXIT=1`) and GREEN after.
- **Exact rerun commands & results (`perf/home-read-cold-cache`)**:
  - `PYTHONPATH=backend VEGA_V2_API_NODE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_api_node_test" npm test --prefix backend/api` → **489/489 PASS** (`229.5 s`, 0 fail, 0 skip).
  - `PYTHONPATH=backend:backend/tests VEGA_V2_DEPLOY_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_deploy_test" VEGA_V2_AGG_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_agg_test" VEGA_V2_CLONE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_clone_test" python3 -m unittest test_deploy_migrations test_calculator.ApiViewTest test_ci_zones test_template_base -v` → **57/57 PASS** (`34.1 s`).
- **Remaining unverified until merge & Deploy**:
  - Live AWS Deploy (`deploy.yml` `components=all`) applying `201_home_read_ultra.sql` and passing Step 12 (`smoke-favourites.mjs`) on cold production cache + live `Server-Timing` confirmation on `2026/2027&leagues=all` and `2025/2026&leagues=all`.

