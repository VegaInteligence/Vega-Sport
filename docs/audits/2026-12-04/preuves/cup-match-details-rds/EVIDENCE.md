# Evidence — GH #376 / VI-198: Clickable Cup & International Match Detail Pages from RDS

- **Date**: 2026-12-04
- **Branch**: `feat/cup-match-details-rds`
- **Issue**: GitHub `#376` / Linear `VI-198`
- **Failure modes**: [cup-match-details-failure-modes.md](../../cup-match-details-failure-modes.md) (`CMD-01`..`CMD-09`)

## 1. Production Coverage Baseline (Read-Only Probe)

Probed production RDS via ephemeral ECS diagnostic task (`vega-v2-diagnose`, deregistered after run):
- **6,692** cup / national-cup / international tournament matches across **62** `cup_key IS NOT NULL` editions already hold `core.match_coverage = 'ok'` (`6,650` lineups, `6,236` player stats, `5,115` shots/xG, `6,692` events), including:
  - Euro 2024 (`51/51`), CAN 2021 (`49/52`), CAN 2023 (`48/52`), CAN 2025 (`51/52`), Copa América 2024 (`32/32`), Asian Cup 2023 (`51/51`), Gold Cup 2023 (`30/31`) & 2025 (`31/31`), FIFA Club World Cup 2025 (`63/64`), UEFA Nations League 2026/27 (`156`), Copa Libertadores (`824`), Copa Sudamericana (`705`), CONCACAF Champions (`187`), CAF Champions League (`190`), Coupe de France, FA Cup, EFL Cup, Copa del Rey, DFB-Pokal, Coppa Italia, Internationals.
- CSV-only `open-matchday` leagues (e.g. `ENG_5_national-league` with 235 CSV `team_match_stats` rows) hold `0` `core.match_coverage` rows and remain strictly non-clickable.

## 2. Exact Verification Commands & Observed Results

### Setup
- Local PostgreSQL 18.3 (`127.0.0.1:55483`) with disposable DBs: `vega_v2_api_node_test`, `vega_v2_deploy_test`, `vega_v2_data_versions_test`, `vega_v2_sources_test`, `vega_v2_snapshots_test`.
- Built Next.js 16.4.6 production app (`NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build`).

### 2.1 New Regression Suites (Red -> Green)
```bash
VEGA_V2_API_NODE_TEST_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_api_node_test \
  node --test backend/api/test/cup-match-details.test.mjs
node --test tests/cup-match-details.test.mjs
```
- **Before implementation (RED)**: `cup-match-details.test.mjs` 4 fail / 1 pass (`CMD-04` isolation); `tests/cup-match-details.test.mjs` failed importing `cupMatchHref`.
- **After implementation & audit fixes (GREEN)**:
  - `backend/api/test/cup-match-details.test.mjs`: **5/5 pass** (`CMD-01..CMD-06`, including `P1-1` canonical `shots[0].teamId`, `P1-4` kept-nation & mixed canonical/merged dedup on both England and Spain `t_v0009501`, `CMD-05` `Euro 2024` vs `Euro 2028`, `CMD-06` `match_coverage` ETag `304 -> 200`).
  - `tests/cup-match-details.test.mjs`: **4/4 pass** (`CMD-08a..CMD-08d`, including two-legged `combineCupLegs` zero nested `<a>`, archived World Cup `?cdm=` coexistence, null `href` guard).

### 2.2 Full Affected Read API Contract Suites (PG 18.3, `vega_read`, strict `data-versions`)
```bash
cd backend/api
VEGA_V2_API_NODE_TEST_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_api_node_test \
  node --test --test-concurrency=1 \
  test/cup-match-details.test.mjs test/cup-sides.test.mjs test/cups.test.mjs \
  test/data-versions.test.mjs test/matches.test.mjs test/match-families.test.mjs \
  test/match-absences.test.mjs test/nations.test.mjs test/probable-lineups.test.mjs \
  test/rankings.test.mjs test/shots-etag.test.mjs test/worldcup.test.mjs \
  test/wave2-api-batching.test.mjs
```
- Plus `fixtures-season`, `home-cups`, `home-internationals`, `read-api`, `versioned-reads`, `optimisations`, `perf-read-api`, `public-cold-reads`, `smoke-public-reads`, `site-routes`.
- **Actual**: **100% pass** (0 failures across all 23 test files; strict `GH137A-n` base-table closure verified).

### 2.3 Backend Python Suites (Migrations, Data-Versions, Open-Matchday, Snapshots, CI Zones)
```bash
VEGA_V2_DEPLOY_TEST_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_deploy_test \
  PYTHONPATH=backend:backend/tests python3 -m unittest -v test_deploy_migrations test_ci_zones
VEGA_V2_DATA_VERSIONS_TEST_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_data_versions_test \
  PYTHONPATH=backend:backend/tests python3 -m unittest -v test_data_versions
VEGA_V2_SOURCES_TEST_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_sources_test \
VEGA_V2_SNAPSHOTS_TEST_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_snapshots_test \
  PYTHONPATH=backend:backend/tests python3 -m unittest -v test_open_matchday test_source_snapshots
```
- **Actual**:
  - `test_deploy_migrations` + `test_ci_zones`: **37/37 pass** (incl. `test_48j` production schema replay).
  - `test_data_versions`: **23/23 pass** (0 skipped).
  - `test_open_matchday` + `test_source_snapshots`: **52/52 pass** (0 skipped; `REVIEWED_SCHEMAS` validated).

### 2.4 Full Frontend Site Suite, Next.js Build & Bundle Budgets
```bash
node --test tests/*.test.mjs
cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build
```
- **Actual**:
  - `tests/*.test.mjs`: **1,254/1,254 pass**, 0 fail.
  - Next.js SSG build: **166/166 static pages**, 0 errors.
  - Gzip budgets: total CSS `126,826 / 163,840`, max CSS `18,884 / 32,768`, max JS `72,934 / 112,640`, total JS `1,225,944 / 1,310,720`.

### 2.5 Real Headless Browser E2E (`CMD-09`, Playwright Chromium, Desktop `1440x900` + Mobile `390x844`)
Ran against built Next.js (`next start`) + live Read API (`createHandler`, `vega_read`, `versions: { strict: true }`) backed by local PG 18.3 seeded with Euro 2024 collected Final (`Spain 2-1 England`, merged home FK) + uncollected opener (`Germany 5-1 Scotland`):
- **Expected**:
  1. `/competitions/?id=open-cup:euro&edition=2024&view=matchs` renders collected Final as `<a class="cup-match" href="/matchs?...&id=m_v0000013">` and uncollected opener as `<div class="cup-match">` (non-clickable).
  2. Clicking the Final navigates to `/matchs?season=...&id=m_v0000013` showing `Euro 2024` (not `Euro 2028`), `2 - 1`, `4-3-3` vs `4-2-3-1`, xG `1,84 - 0,72`, non-flat xG cumulative curve with `86'` goal icon, `Compositions` (`/lineups` HTTP 200), and `Statistiques` (`/stats` HTTP 200).
  3. Zero HTTP 5xx, zero uncaught page errors, zero fatal console errors on both viewports.
- **Actual**: **PASS** on both desktop (`1440x900`) and mobile (`390x844`):
  - `summaryStatus: 200`, `/lineups: 200`, `/stats: 200`, `api200Count: 13`, `serverErrors: 0`, `pageErrors: 0`, `fatalConsoleErrors: 0`.
  - Visual screenshot review confirmed zero layout/CSS regressions and visible blue cumulative xG step curve + goal icon at `86'` after `P1-1` fix.

## 3. Independent Adversarial Review (Round 1 -> Round 2)
- **Round 1**: `0 P0`, `4 P1` (merged-team canonical `teamId` in `summarySql` shots/leaders, `/advanced/network`, `/api/rankings/match`; symmetric `aliases` + canonical `lo`/`hi` dedup in `api.nation_matches`), `4 P2` (`remapTeam` NULL guard, `cupMatchHref` `typeof href` guard, `btrim(cs.cup_name) <> ''`, `open_matchday_restore.py` review note).
- **Round 2**: **0 P0, 0 P1, 0 new P2** — all 8 items verified fixed with regression tests.
