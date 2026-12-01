# Wave 2 Track A — Read API Multi-Query Batching Failure Modes & Verification Matrix

Branch: `perf/wave2-api-batching` (branched from `origin/main` @ `d3ba9ea1`)
Scope: Collapse remaining sequential `Promise.all` and multi-round-trip reads on the Lambda `max: 1` PostgreSQL pool across `match-details.mjs`, `profiles.mjs`, `rankings.mjs`, `worldcup.mjs`, and `cups.mjs`, while leaving Draft PR `#287` files/routes (`db.mjs`, `handler.mjs`, `system.mjs`, `/advanced/network`, `/forecasts/live`, `test_alerts.py`) untouched.

## Query-Count Budgets (Including `api.data_version()` When Versioned)

| ID | File | Route / Handler | Before (total SQL) | Target (total SQL) | Notes |
|---|---|---|---:|---:|---|
| W2A-MD1 | `match-details.mjs` | `GET /api/matches/{id}/lineups` | 4 (`dv` + `f` + 2) | **3** (`dv` + `f` + 1) | Keeps `LINEUPS_SPEC`, `FIXTURE_SQL`, 304 in 1 SQL |
| W2A-MD2 | `match-details.mjs` | `GET /api/matches/{id}/stats` | 3 (`f` + 2) | **2** (`f` + 1) | Non-versioned `match-v1`; HEAD/304 stays 1 SQL |
| W2A-MD3 | `match-details.mjs` | `GET /api/matches/{id}/players` | 4 (`dv` + `f` + 2) | **3** (`dv` + `f` + 1) | Preserves `d3ba9ea1` `PLAYERS_SPEC` (grade-change invalidation) |
| W2A-MD4 | `match-details.mjs` | `GET /api/matches/{id}/players/halves` | 3 (`f` + 2) | **2** (`f` + 1) | Non-versioned `match-v1`; HEAD/304 stays 1 SQL |
| W2A-MD5 | `match-details.mjs` | `GET /api/matches/{id}/players/display` | 6 (`dv` + `f` + 4) | **3** (`dv` + `f` + 1) | Collapses stats + lineup + appearances + advanced carries into 1 SQL |
| W2A-MD6 | `match-details.mjs` | `GET /api/matches/{id}/h2h` | 3 (`f` + 2) | **2** (`f` + 1) | Normalizes JSON `meetings[].kickoff_at` to exact `Date.toISOString()` |
| W2A-PR1 | `profiles.mjs` | `GET /api/players/{id}/style` | 4 (`dv` + 3) | **2** (`dv` + 1) | Single CTE resolving `(season_id, player_id)` once |
| W2A-PR2 | `profiles.mjs` | `GET /api/players/{id}/injuries` | 3 (`dv` + 2) | **2** (`dv` + 1) | Preserves 404 when `known=false`, empty list when `known=true` |
| W2A-PR3 | `profiles.mjs` | `GET /api/players/{id}/transfers` | 2 (non-versioned) | **1** | Preserves `profile-v1` ETag, `known=false` 404, source-key tie-break order |
| W2A-PR4 | `profiles.mjs` | `GET /api/players/{id}/physical` | `2 + K` (`dv` + 1 + `K` comps) | **2** (`dv` + 1) | Eliminates N+1 per-competition `competition_physical_peers` loop |
| W2A-PR5 | `profiles.mjs` | `GET /api/teams/{id}/absences` | 4 (`dv` + 3) | **2** (`dv` + 1) | Preserves `clock: "day"` (`current_date - 45`), unknown team 404 |
| W2A-PR6 | `profiles.mjs` | `GET /api/matches/{id}/absences` | 4 (`dv` + 3) | **2** (`dv` + 1) | Evaluates `started` in JS against wall clock (zero SQL `now()`!) |
| W2A-PR7 | `profiles.mjs` | `GET /api/teams/{id}/substitutions` | 3 (`dv` + 2) | **2** (`dv` + 1) | Combines `team_change_matches` + top decisive `team_substitute_matches` |
| W2A-RK1 | `rankings.mjs` | `GET /api/rankings/leagues` | 4 (`dv` + 3) | **2** (`dv` + 1) | Combines `league_levels`, `league_level_seasons`, `REFERENCE_LEVEL` |
| W2A-RK2 | `rankings.mjs` | `GET /api/forecasts/match` | 4 (`dv` + 3) | **2** (`dv` + 1) | Top-level `f.*` keeps `fitted_at` microsecond SQL join + JS Date |
| W2A-RK3 | `rankings.mjs` | `GET /api/forecasts/odds` | 3 (`dv` + 2) | **2** (`dv` + 1) | Normalizes JSON `updated_at`/`fetched_at` timestamps |
| W2A-RK4 | `rankings.mjs` | `GET /api/forecasts/swap` | 7 (`dv` + 6) | **3** (`dv` + 2; **2** when reason short-circuits) | Batch 1: `forecast` + `model` + `player_own_totals`; Batch 2: `club` + `league` + `level` |
| W2A-RK5 | `rankings.mjs` | `GET /api/rankings/power/player` | 5 (`dv` + 4) | **2** (`dv` + 1) | Combines `power_players`, `power_player_roles`, `player_breakouts`, `power_role_counts` |
| W2A-RK6 | `rankings.mjs` | `GET /api/rankings/level/player` | 3 (`dv` + 2) | **2** (`dv` + 1) | Top-level `player_levels` + `json_agg` `player_level_positions` |
| W2A-RK7 | `rankings.mjs` | `GET /api/rankings/award/player` | 3 (`dv` + 2) | **2** (`dv` + 1) | Top-level `award_race` + `json_agg` `award_honours` |
| W2A-RK8 | `rankings.mjs` | `GET /api/rankings/round` | 5 (`dv` + 4) | **2** (`dv` + 1) | Combines `edition_keys`, `league_rounds`, `round_teams`, `round_season_race` |
| W2A-RK9 | `rankings.mjs` | `GET /api/rankings/index` | 3 (`dv` + 2) | **2** (`dv` + 1) | Combines `ranking_editions` + `count(*)` of `club_links` |
| W2A-RK10 | `rankings.mjs` | `GET /api/rankings/edition` & `/associations` | 4 (`dv` + 3) | **2** (`dv` + 1) | Combines `ranking_editions` + `ranking_entries` + `ranking_season_points` |
| W2A-WC1 | `worldcup.mjs` | `GET /api/worldcup/matches/{key}` | 6 (`dv` + 5) | **2** (`dv` + 1) | Top-level `worldcup_match_heads` + `people`, `events`, `kicks`, `credit` |
| W2A-CP1 | `cups.mjs` | `GET /api/cups/edition` & `/api/cup-snapshot?kind=edition` | 3–5 (`[dv]` + 3–4) | **1** (`/edition`) / **2** (`snapshot`) | Top-level `cup_editions` + gated `cup_table_rows`/`cup_matches`, `match_forecasts`, `international_goals` |
| W2A-CP2 | `cups.mjs` | `GET /api/cup-index`, `/api/cup-table`, `/api/cup-snapshot?kind=native` | 3 (`dv` + 2) | **2** (`dv` + 1) | Removes remaining sequential second queries in `cups.mjs` |

## Documented Failure Modes & Edge Cases

1. **FM-1: `timestamptz` serialization drift inside `row_to_json` / `json_agg`**
   - *Risk*: PostgreSQL's `to_json(timestamptz)` emits `"2025-09-20T08:00:00+00:00"` (offset notation, variable fractional digits) whereas `pg`'s top-level `Date` parser emits `"2025-09-20T08:00:00.000Z"` via `.toISOString()`. Passing a JSON string into `v instanceof Date ? v.toISOString() : v` would alter JSON payloads and break ETag parity (`h2h` `kickoff_at`, `leagueLevels` `computed_at`, `matchForecast` `lineups.computed_at`, `matchOdds` `updated_at`/`fetched_at`, `swap` `model.fitted_at`, `rankingIndex` `retrieved_at`/`source_updated_at`, `cup-index` `retrieved_at`).
   - *Mitigation & Expected Outcome*: Keep parent timestamp columns top-level whenever possible (`FROM parent ...`), AND normalize every JSON-nested timestamp column through `iso(v)` (`v == null ? null : (v instanceof Date ? v : new Date(v)).toISOString()`) or `new Date(v)` before passing to formatters (`F.h2hBody`). Millisecond UTC output matches `pg` `Date.toISOString()` bit-for-bit (including `.999999+00` truncation and non-UTC offsets).

2. **FM-2: Non-finite `real`/`float8` values (`NaN`, `±Infinity`) inside JSON**
   - *Risk*: JSON has no `NaN`/`Infinity`; PostgreSQL serializes non-finite IEEE floats as strings (`"NaN"`, `"Infinity"`), which would silently differ from JS `Number`.
   - *Mitigation & Expected Outcome*: Any float column consumed by arithmetic/formatting that could be non-finite is coerced cleanly via `typeof v === "string" ? Number(v) : v` where applicable, while normal finite values remain JS numbers.

3. **FM-3: `data-versions` strict closure & clock violations (`versions: { strict: true }`)**
   - *Risk*: Combining queries might accidentally introduce an undeclared `api.*` relation or a SQL clock function (`now()`, `current_date`) on a route whose spec omits `clock` (specifically `/api/matches/{id}/absences` MUST NOT call SQL `now()`, and `/api/teams/{id}/absences` keeps `clock: "day"`).
   - *Mitigation & Expected Outcome*: Every batched statement references ONLY relations already listed in its route's `spec.reads` and adds zero clock functions. All tests run under `versions: { strict: true }`; conditional `If-None-Match` requests still return `304` in **1 SQL statement** (`api.data_version()` alone for versioned routes, `FIXTURE_SQL` alone for non-versioned match families).

4. **FM-4: Missing / 404 / ineligible entity semantics & unnecessary secondary scans**
   - *Risk*: A scalar subquery returning `NULL` / `[]` can mask whether the parent entity exists (`known=false` vs `known=true` with empty list on `/injuries`, `/transfers`, `/teams/{id}/absences`; missing `h2h` row; missing `cup_editions` row; missing `worldcup_match_heads` row; `not_started` or `NULL`-status future match on `/matches/{id}/absences`; `swap` `reason` short-circuit).
   - *Mitigation & Expected Outcome*: Explicit `EXISTS(...) AS known` or `FROM parent_table` outer row preserves exact 404 vs 200-empty-list behavior; `FROM parent_table` / `WHERE EXISTS (SELECT 1 FROM base)` guarantees secondary views are not scanned for 404s; `swap` short-circuits after Batch 1 when `reason` is non-null (never running Batch 2); `/players/display` omits `player_appearances`/`match_player_advanced_rows` scan when `f.status !== "finished"` or `f.advanced_players !== "ok"`.

5. **FM-5: Multi-competition `/players/{id}/physical` N+1 regression & ordering**
   - *Risk*: A player with tracked physical matches in `K >= 2` competitions previously executed `1 + K` data queries (`1` matches + `K` `competition_physical_peers` calls). Batching peers in one statement must preserve exact competition grouping, `match_date, match_id` ordering inside each competition, and `blocks.sort((a, b) => b.minutes - a.minutes)`.
   - *Mitigation & Expected Outcome*: Single SQL query with `m` CTE + distinct competition `peers_by_comp` executes in **2 total SQL statements** (`data_version` + 1) regardless of `K` (tested with `K = 2` competitions!), matching exact payload & ETag.

6. **FM-6: Ordering & NULL-sort fidelity inside `json_agg`**
   - *Risk*: Aggregating rows without preserving `ORDER BY` (especially `NULLS LAST`, `DESC`, tie-breakers like `length(source_key), source_key` on `/transfers`, `seq` on `/h2h`, `position` on `kicks`/`cup_table_rows`, `row_no, season_year DESC` on `ranking_season_points`) would alter output order and ETags.
   - *Mitigation & Expected Outcome*: Every `json_agg(... ORDER BY ...)` preserves the exact `ORDER BY` clause on typed columns before JSON serialization (e.g. `ORDER BY e.start_date DESC, e.label`, `ORDER BY t.transfer_date, length(t.source_key), t.source_key`).

7. **FM-7: Preservation of `d3ba9ea1` (`PLAYERS_SPEC`) & PR `#287` Boundaries**
   - *Risk*: Refactoring `match-details.mjs` or `rankings.mjs` could regress PR `#346` (`PLAYERS_SPEC` grade-only cache invalidation) or collide with Draft PR `#287` (`db.mjs`, `handler.mjs`, `system.mjs`, `/advanced/network`, `/forecasts/live`, `test_alerts.py`).
   - *Mitigation & Expected Outcome*: `PLAYERS_SPEC` and `VERSIONED_FAMILIES` remain intact (verified by `data-versions.test.mjs` grade-only change test); `/advanced/network` and `/forecasts/live` remain untouched; `git diff --stat origin/main..HEAD` touches strictly owned paths.

8. **FM-8: `cups.mjs` `cupBody` format/kind gating**
   - *Risk*: `cupBody` serves 4 formats (`table-v1`, `matches-v1`, `rounds-v1`, `results-v1`) and 4 kinds (`open-cups`, `openligadb`, `nations-results`, `open-matchday`), where `international_goals` only applies to `nations-results` and `cup_table_rows` only applies to `table-v1`.
   - *Mitigation & Expected Outcome*: SQL subqueries gate `cup_table_rows` on `e.format = 'table-v1'`, `cup_matches` on `e.format <> 'table-v1'`, `match_forecasts` on unfinished rows only, and `international_goals` on `e.kind = 'nations-results'`, preserving exact body and `support-v1`/`catalog-v2` ETags across all formats and kinds.
