# Backend & Database Engineering Guardrails

Production runs PostgreSQL 18 on AWS RDS **`db.t4g.medium`** (2 vCPU, 4 GB RAM, ~2 GB OS page cache, gp3/EBS burst balance). A single unscoped scan, temp-file spill, or no-op write storm can evict the working set, drain `EBSByteBalance%`, and trigger Read API `503` timeouts (`statement_timeout = 8000ms`, `work_mem`: `read=4MB`, `collect=16MB`, `calc=32MB`).

Run **`python3 backend/ci/db_guardrails.py`** (also enforced on every PR in CI job `Static lint and repo hygiene`) before opening or updating any PR that touches SQL, worker code, or Read API routes.

---

## 1. SQL Migrations (`backend/sql/`, `backend/account/sql/`, `backend/panna/sql/`)

- **Immutable history**: Never edit an already-deployed migration file (checksums are verified by `ops.schema_migrations` / `*.applied`). Always add a new numbered migration.
- **Lock timeout required (`M1`)**: Every new migration containing DDL (`CREATE`, `ALTER`, `DROP`, `TRUNCATE`, `REINDEX`) MUST declare `SET LOCAL lock_timeout = '3s';` (or `SET lock_timeout`) before its first DDL statement.
- **Strict `-- vega:online` contract (`M2`)**:
  - Only mark a migration `-- vega:online` if it is 100% additive and acquires **zero blocking locks on pre-existing tables** (e.g. `CREATE OR REPLACE VIEW/FUNCTION`, `GRANT`/`REVOKE`, or creating brand-new tables + indexes on those new tables only, using triggers instead of `REFERENCES` foreign keys onto live `core.*` tables).
  - If a migration runs `ALTER TABLE`, `CREATE INDEX` (without `CONCURRENTLY`), `DROP TABLE`, `TRUNCATE`, or adds a `REFERENCES` FK targeting a pre-existing table, **omit `-- vega:online`** so `deploy.sh` quiesces the worker and backfill cleanly before applying it.
- **`SECURITY DEFINER` hygiene (`M3`)**: Every `SECURITY DEFINER` function MUST declare `SET search_path = pg_catalog` (or an explicit safe `search_path`) AND include `REVOKE ALL ON FUNCTION ... FROM PUBLIC;` + explicit `GRANT EXECUTE ... TO <role>;`.
- **No optimization fences in `api.*` views (`M4`)**: Never put `WITH ... AS MATERIALIZED` inside `CREATE [OR REPLACE] VIEW api.*` over partitioned `core.*` tables — PostgreSQL cannot push caller `season_id` predicates past a materialized CTE (see `222_perf_and_role_fixes.sql` / `api.keeper_shot_totals`).
- **Split-role boundary (`M5`)**: Never `GRANT SELECT ON core.* TO vega_read`. Public Read API reads go strictly through `api.*` views or `SECURITY DEFINER` functions with `SET search_path = pg_catalog`. Any non-`IMMUTABLE` helper function invoked by an `api.*` view that reads `core.*`/`agg.*`/`ops.*` MUST be `SECURITY DEFINER` with `EXECUTE` granted to `vega_read` (verified automatically by `test_db_guardrails.py`).

---

## 2. Worker, Calculator & Model SQL (`backend/vega/`)

- **No unscoped cross-season `agg.*` view joins (`W1`)**: Never join `agg.team_match_stats_enriched`, `agg.match_zonal_ppda`, `agg.match_scoring`, or `agg.match_xpts` directly from scoped `calculator.py` or `preview_insights.py` queries. Always materialize `picked_matches` first, then read partitioned `core.*` tables using `season_id = %(sid)s AND match_id = ANY(ARRAY(SELECT match_id FROM picked_matches))`.
- **Partition pruning required (`W3`)**: Every query touching partitioned `core.*` tables (`match_actions`, `shots`, `player_match_stats`, `lineup_players`, `lineups`, `team_heatmaps`, `opta_lineup_details`, `player_match_advanced`) MUST bind `season_id`. Every partitioned `core.*` table with `match_id` MUST keep an index/PK starting with `(season_id, match_id)`.
- **No-op write discipline (`W2`)**: Every recurring `INSERT INTO agg.* ... ON CONFLICT ... DO UPDATE SET` MUST guard updates with `WHERE (...) IS DISTINCT FROM (...)` (or `_distinct_guard`). Avoid full-season `DELETE` + `INSERT` rebuilds when a diff upsert + targeted stale `DELETE` preserves `xmin` and avoids MVCC/autovacuum churn.
- **Gate provider-specific & tie-only scans (`W5`)**:
  - Gate `core.opta_lineup_details` probes on `match_source = 'opta'` so PitchAPI-only editions perform 0 probes.
  - Deduplicate keys (`slot_map`) before evaluating PL/pgSQL functions (`core.tactical_slot`, `core.opta_position_id`), taking `SELECT DISTINCT` directly over the exact normalized join keys so `0` vs `NULL` can never fan out.
  - Keep `models.refresh_player_index` tie-only on `agg.player_percentiles` (never full-season `GROUP BY`) and skip `refresh_player_index` for `team` cohorts.
- **Zero temp-file disk spills (`W4`)**: Never `GROUP BY` 100k+ rows solely to hash or count inputs (e.g. `probable._refresh_watermarks`); use single-row streaming scalar aggregates (`count(*)`, `count(*) FILTER (...)`, `bit_xor(hashtext(...))`) that run in O(1) memory with 0 `Temp Written Blocks`.
- **Dirty-queue discipline (`W6`)**: Do NOT enqueue `ops.dirty_scopes` (`competition_season`) for non-finished fixture changes (`not_started`, `kickoff_at` reschedules, `postponed`, `in_play` live scores) in `Store.save_matches()`. Still bump `ops.resource_versions` (`match`, `competition_season`, `home`, `team`) so `ops.dirty_editions` and ETags update immediately.

---

## 3. Read API SQL (`backend/api/src/`)

- **No bare `EXISTS` on heavy partitioned views (`A1`)**: Never write `EXISTS(SELECT 1 FROM api.match_shots ...)` or `EXISTS(SELECT 1 FROM api.match_actions ...)` in `backend/api/src/routes/*.mjs` — PostgreSQL can decorrelate `EXISTS` into a full-partition scan. Always use `LEFT JOIN LATERAL (SELECT 1 FROM ... WHERE ... LIMIT 1) ... ON true`.
- **Strict `api.*` boundary (`A2`)**: Read API routes and helpers in `backend/api/src/` must ONLY query `api.*` objects, never `core.*` or `agg.*` directly.
- **Bind `season_id` as `$N::smallint` & cap query counts (`A3`)**: Resolve and pass scalar `season_id::smallint` (and edition `int[]`) for plan-time partition pruning on hot endpoints. Keep `/api/read/home` at `<= 2` queries on cold miss and `1` query on conditional `304`, and never increase the Read API `statement_timeout` or weaken smoke checks to hide a slow query.

---

## 4. Mandatory Verification Checklist for DB/SQL PRs

1. Run `python3 backend/ci/db_guardrails.py` locally (must exit 0).
2. Run offline tests:
   - `PYTHONPATH=backend:backend/tests python3 -m unittest backend/tests/test_db_guardrails.py backend/tests/test_ci_zones.py`
   - `node --test backend/api/test/route-neutrality.test.mjs backend/api/test/perf-read-hotpaths.test.mjs backend/api/test/gh374-home-scale.test.mjs`
   - `uvx ruff check --select E9,F63,F7,F82 backend/ infra/aws/*.py`
3. For any refactored or newly added heavy SQL query, add PG 18 DB tests covering:
   - **Exact parity** (bidirectional `EXCEPT ALL` = empty on refactors — zero silent data or chart loss),
   - **Execution plan** (`EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` asserting 0 `Temp Written Blocks`, 0 cross-season partition scans, and bounded row/index scans),
   - **Idempotence** (no-op second run preserves `xmin` and `updated_at`).
