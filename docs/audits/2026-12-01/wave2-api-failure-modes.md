# Wave 2 Track A — Read API Multi-Query Batching & Connection Instrumentation Failure Modes

Branch: `perf/wave2-api-batching` (branched from `origin/main` @ `d3ba9ea1`)
Scope:
1. Collapse remaining sequential `Promise.all` and multi-round-trip reads on the Lambda `max: 1` PostgreSQL pool across `match-details.mjs`, `profiles.mjs`, `rankings.mjs`, `worldcup.mjs`, and `cups.mjs`.
2. Adopt approved takeover of stale Draft PR `#287` (`#140` / `VI-80` Step 1 per-request DB opening/reopening instrumentation in `db.mjs`, `handler.mjs`, `test_alerts.py`; `#141` / `VI-81` batching of `/api/dashboard/manifest` in `system.mjs`, `/api/matches/{id}/advanced/network` in `match-details.mjs`, and `/api/forecasts/live` in `rankings.mjs`), preserving all PR `#344` & `d3ba9ea1` invariants (`ttl: 60` on `/api/dashboard/manifest`, `ttl: [3600, 120, 15]` on `DISPLAY_SPEC`/`LINEUPS_SPEC`/`PLAYERS_SPEC`, `idleSessionMs=120_000`).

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
| GH141-SY1 | `system.mjs` | `GET /api/dashboard/manifest` (plain / stale ETag / HEAD or 304) | 4 / 4 / 1 | **1 / 2 / 1** | Single snapshot `MANIFEST_SQL`; HEAD/304 runs `PUBLICATION_SQL` only; **preserves `ttl: 60` from PR `#344`** |
| GH141-MD7 | `match-details.mjs` | `GET /api/matches/{id}/advanced/network` | 4 (`f` + 3) | **2** (`f` + 1) | Single `NETWORK_SQL` + `float()` coercion for non-finite reals; HEAD/304/404 stay 1 SQL |
| GH141-RK11 | `rankings.mjs` | `GET /api/forecasts/live` | 7 (`dv` + 6) | **2** (`dv` + 1) | Single `LIVE_SQL` (`LEFT JOIN LATERAL`); 304 stays 1 SQL, malformed 400 stays 0 SQL, unknown/ineligible skips body scans |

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

7. **FM-7: Preservation of `d3ba9ea1` (`PLAYERS_SPEC`) & PR `#344` TTL / `idleSessionMs` Invariants**
   - *Risk*: Adopting Draft PR `#287` (authored Nov 28, before PR `#344` and `#346`) could accidentally regress `/api/dashboard/manifest` back from `ttl: 60` to `ttl: 15`, regress `DISPLAY_SPEC`/`PLAYERS_SPEC` TTLs from `[3600, 120, 15]` to `[60, 15]`, drop `PLAYERS_SPEC`, or alter `idleSessionMs=120_000`.
   - *Mitigation & Expected Outcome*: Keep `ttl: 60` on BOTH the `HEAD`/304 fast-path and full 200 response of `/api/dashboard/manifest` (`optimisations.test.mjs` + `read-api.test.mjs`), preserve `PLAYERS_SPEC` / `VERSIONED_FAMILIES` (`d3ba9ea1`), leave `infra/aws/api-index.mjs` (`idleSessionMs: 120_000`) untouched, and leave `infra/aws/README.md`, `FAILURE_MODES_OPTIMISATIONS.md`, and `tests/preference-render-matches.test.mjs` untouched.

8. **FM-8: `cups.mjs` `cupBody` format/kind gating**
   - *Risk*: `cupBody` serves 4 formats (`table-v1`, `matches-v1`, `rounds-v1`, `results-v1`) and 4 kinds (`open-cups`, `openligadb`, `nations-results`, `open-matchday`), where `international_goals` only applies to `nations-results` and `cup_table_rows` only applies to `table-v1`.
   - *Mitigation & Expected Outcome*: SQL subqueries gate `cup_table_rows` on `e.format = 'table-v1'`, `cup_matches` on `e.format <> 'table-v1'`, `match_forecasts` on unfinished rows only, and `international_goals` on `e.kind = 'nations-results'`, preserving exact body and `support-v1`/`catalog-v2` ETags across all formats and kinds.

9. **FM-9 (GH140-a..l): Per-request PostgreSQL connection opening/reopening attribution (`#140` / `VI-80`)**
   - *Risk*: Counting openings via `AsyncLocalStorage` on `pool.on("connect")` misattributes a queued request B's newly opened connection to request A when A's failure callback triggers B's checkout. Unhandled `client` `"error"` events on a checked-out planned connection can crash the process; a failing diagnostic callback or log writer could break responses; sensitive DB/query text could leak into JSON logs; CloudWatch alert filter patterns (`DatabaseRefused`, `Responses5xx`, Contributor Insights `GH204-b`) could stop matching.
   - *Mitigation & Expected Outcome*: Mark newly opened clients in a `WeakMap` on `pool.on("connect")` (`first = openings++ === 0`), delete on `release`, and consume the mark in the checkout callback (`taken(client, opened)`) for both ordinary and planned statements (`db.mjs`). Attach `client.on("error", ...)` during checkout, wrap `opened?.(first)` in `try/catch`, wire `request.opened` in `handler.mjs` only when `log` is provided, and emit booleans/integers only (`connect`, `reconnect`, `dbOpens`, `dbReopens`) without leaking SQL/credentials/error text. Guard `test_alerts.py` `FilterPatternTest` on `(ROOT / "backend/api/node_modules/pg").is_dir()` (runs in CI `python-4` where `npm ci --prefix backend/api` runs; skips cleanly outside CI when `node_modules` is absent).

10. **FM-10 (GH141-a..n): Manifest snapshot consistency, network non-finite reals, and live forecast `LATERAL` short-circuit (`#141` / `VI-81`)**
    - *Risk*: (a) A publication advancing between `/api/dashboard/manifest` stale-ETag check and full snapshot read could mismatch ETag vs body (`GH141-d`), or JSON `retrieved_at` text could drift under non-UTC session timezones (`GH141-f`); (b) `/advanced/network` real columns (`NaN`/`±Infinity`) serialize as strings inside `json_agg` (`GH141-j`); (c) `/forecasts/live` batching could scan `forecast_models`/`inplay_models`/`match_lineup_forecasts`/`match_events`/`match_momentum` even for unknown/ineligible matches or scan multiple partitions (`GH141-m`).
    - *Mitigation & Expected Outcome*: (a) Compute `manifestTag` from `MANIFEST_SQL`'s `state.version` and parse `retrieved_at::text` via `db.mjs` `timestamp()` (`pg.types.getTypeParser(1184, "text")`); (b) coerce network real columns via `db.mjs` `float()`; (c) filter `api.match_strengths` in `LIVE_SQL` `WHERE` before `LEFT JOIN LATERAL` so `EXPLAIN (ANALYZE, FORMAT JSON)` proves 0 loops on body relations for unknown/ineligible matches and 1 partition scan per partitioned table for eligible matches.

11. **FM-11 (GH140 Step 2): Raising Read API `idleSessionMs` from 2 min to 5 min without risking `53300` login exhaustion (`VI-33`) or breaking pool-vs-server reclamation**
    - *Risk*: (a) Raising `idleSessionMs` to `300_000` (5 min) while leaving `pg.Pool`'s `idleTimeoutMillis` at `300_000` violates `idleSessionMs < idleTimeoutMillis` (a warm non-frozen copy and PostgreSQL would race on the exact same 300s boundary); (b) raising `idleSessionMs` too high (e.g. > 5 min) without bumping `vega_v2_read`'s `CONNECTION LIMIT 68` could let >2 deploy generations hold idle connections simultaneously on `db.t4g.medium`.
    - *Mitigation & Expected Outcome*: Set `infra/aws/api-index.mjs` `idleSessionMs: 300_000` (5 min — eliminates off-peak `57P05` + `30–75 ms` TCP/TLS/SCRAM reconnects across the full 5-min CloudFront/Vercel browsing & revalidation window at `$0/mo` vs `$22/mo` RDS Proxy) and raise `backend/api/src/db.mjs` `idleTimeoutMillis: 360_000` (6 min) so PostgreSQL always reclaims frozen Lambda sessions strictly before `pg-pool`'s timer (`300_000 < 360_000`). Keep `ReservedConcurrency: 32`, `max: 1`, `CONNECTION_LIMITS["read"] = 2 * 32 + 4 = 68` (sum `100 <= 200` on `db.t4g.medium`; serialized deploys behind `#196`'s green-CI gate stay spaced >= 5 min so at most 2 generations overlap), and leave `account/lambda/store-index.mjs` unchanged at `120_000`.
