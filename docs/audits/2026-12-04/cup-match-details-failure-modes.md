# Failure Modes — Clickable Cup & Tournament Match Details (`CMD-01..CMD-09`, GH #376 / VI-198)

Documented **before** writing tests and code (`AGENTS.md` testing contract).

## Context

Production RDS already holds **6,692+** collected Opta matches (`core.match_coverage` `'ok'`) across **62** `cup_key IS NOT NULL` editions (Euro 2024 `51/51`, CAN 2021 `49/52`, CAN 2023 `48/52`, CAN 2025 `51/52`, Copa América 2024 `32/32`, Asian Cup 2023 `51/51`, Gold Cup 2023 `30/31` & 2025 `31/31`, FIFA Club World Cup 2025 `63/64`, Nations League 2026/27 `156`, Copa Libertadores `824`, Copa Sudamericana `705`, CONCACAF Champions `187`, CAF Champions League `190`, Coupe de France, FA Cup, EFL Cup, Copa del Rey, DFB-Pokal, Coppa Italia, internationals, etc.).

Currently these matches are non-clickable on `/competitions/` and `/nations/`, and direct `/api/matches/{id}/summary` / detail reads return `404` because `api.fixtures` and `api.nation_matches` exclude `cup_key IS NOT NULL`.

## Failure Modes & Expected Outcomes

- **CMD-01 — Uncollected & CSV-only cup matches must stay non-clickable (zero false links)**:
  - Failure mode: Emitting a clickable match `id` for a historical pre-2021 cup match, an unplayed future match (`Euro 2028`), or an `open-matchday` CSV-only match (`ENG_5_national-league` which has `core.team_match_stats` rows from CSV but NO `core.match_coverage` `'ok'` row) would send visitors to an empty/404 match page and break existing contract tests (`cups.test.mjs`, `cup-sides.test.mjs`).
  - Expected outcome: `api.cup_matches` and `api.cup_table_rows` expose `detail_collected` strictly from `core.match_coverage` (`'ok' IN (player_stats, team_stats, events, shots, lineups)`). `cups.mjs` omits `id` completely whenever `detail_collected` is `false` across all 4 cup formats (`matches-v1`, `results-v1`, `rounds-v1`, `table-v1`), keeping byte-for-byte parity on uncollected rows.

- **CMD-02 — Collected cup matches must expose `id` across all 4 cup formats AND `/api/nations/{id}`**:
  - Failure mode: Supporting only `open-cups` (`matches-v1`) would miss CAN / Copa América / Asian Cup / Gold Cup / Nations League B–D (`results-v1`), DFB-Pokal / Nations League A (`rounds-v1`), and FA Cup / EFL Cup / Copa del Rey / Coppa Italia (`table-v1`), or leave `/nations/{id}` non-clickable because `api.nation_matches` hardcoded `collected = (cup_key IS NULL AND archive_key IS NULL)`.
  - Expected outcome: All 4 cup formats (`/api/cups/edition`, `/api/cup-snapshot?kind=edition`, `/api/cup-table`) emit `id: "m_v..."` (or PitchAPI `m_...` if present) when `detail_collected = true`, and `api.nation_matches` returns `collected = true` for `cup_key IS NOT NULL` matches with `core.match_coverage` `'ok'` (while keeping `archive_key IS NOT NULL` and uncollected cup matches `collected = false`).

- **CMD-03 — Single-match detail endpoints must resolve collected cup matches and refuse uncollected/archive ones**:
  - Failure mode: Clicking `/matchs/?id=m_v...` calls `/api/matches/{id}/summary`, `/api/matches/{id}`, `/lineups`, `/events`, `/shots`, `/stats`, `/players`, `/players/display`, `/absences`, and `/api/rankings/match`. Reading from `api.fixtures` returns `404 Match introuvable`. Conversely, removing the `cup_key` guard unconditionally would expose empty/uncollected cup stubs or `archive_key` matches.
  - Expected outcome: New additive view `api.match_detail_fixtures` exposes native matches (`archive_key IS NULL AND cup_key IS NULL`) PLUS `cup_key IS NOT NULL` matches that satisfy `core.match_coverage` `'ok'`. All single-match detail endpoints read `api.match_detail_fixtures`; uncollected cup matches and `archive_key` matches still return `404`.

- **CMD-04 — PitchAPI-era catalog, home, directory, and calendar reads must remain 100% isolated**:
  - Failure mode: Modifying `api.fixtures` directly would leak 62 cup editions into `/api/fixtures`, `/api/fixtures/season`, `/api/dashboard/manifest`, `/api/read/home`, `/api/read/clubs`, `/api/read/players`, and break `cups.test.mjs` ("cup editions stay out of the PitchAPI-era reads").
  - Expected outcome: `api.fixtures` is NOT modified. `/api/dashboard/manifest`, `/api/fixtures`, and `/api/fixtures/season` return the exact same rows as before.

- **CMD-05 — Merged teams and edition-specific cup titles on `api.match_detail_fixtures`**:
  - Failure mode: (a) A cup match whose `home_team_id` or `away_team_id` points to a merged team would emit a stale team ID or missing crest; (b) `c.name` for `open-cups:euro:2024` is `"Euro 2028"` (latest edition's title on the shared competition row), misleadingly labeling a 2024 match as `"Euro 2028"`; (c) raw slug `cs.cup_name = 'nations-league'` shouldn't override a real competition name.
  - Expected outcome: `api.match_detail_fixtures` resolves public team ID, name, and crest via `coalesce(ht.merged_into, ht.id)` (keeping `m.home_team_id` as `home_internal_id` for `team_match_stats`/`lineups` FK parity), falls back to `m.home_team_name` if team FK is NULL, and uses `cs.cup_name` when non-null and distinct from the raw cup slug `split_part(cs.cup_key, ':', 2)`.

- **CMD-06 — Strict ETag / `api.data_version` closure & invalidation on coverage updates**:
  - Failure mode: Switching SQL to `api.match_detail_fixtures` without updating `reads` in `match-details.mjs`, `rankings.mjs`, and `profiles.mjs` breaks strict `data-versions.mjs` validation. Missing `core.match_coverage` in `ops.data_sources` would serve stale 304s after Opta data arrives for a cup match.
  - Expected outcome: All versioned routes declare `"api.match_detail_fixtures"`; `store.migrate()` runs `ops.track_data_changes()` so `api.match_detail_fixtures`, `api.cup_matches`, `api.cup_table_rows`, and `api.nation_matches` track `core.match_coverage` automatically; mutating `core.match_coverage` invalidates ETags and upgrades `304 -> 200`.

- **CMD-07 — Online additive migration & zero-downtime rollout (`200_cup_match_details.sql`)**:
  - Failure mode: Non-additive view changes (reordering/removing columns) break the previous Lambda release during rollout; missing registration in `test_deploy_migrations.py` or `open_matchday_restore.py` fails CI/deploy checks.
  - Expected outcome: `200_cup_match_details.sql` carries `-- vega:online`, appends `match_public_id` & `detail_collected` at the end of `api.cup_matches` & `api.cup_table_rows`, creates `api.match_detail_fixtures` with `GRANT SELECT ... TO vega_read`, updates `api.nation_matches` with identical signature, and passes `test_deploy_migrations.py`.

- **CMD-08 — Frontend cup links, World Cup archive coexistence, and two-legged brackets (zero nested `<a>`)**:
  - Failure mode: (a) `resultsAsOpenCup` and `normalizeSupplementalCup` drop `match.id`; (b) `CupCompetition.jsx` only enables `hrefForMatch` for `world-cup-history` (`?cdm=`), ignoring `/^m_/` RDS IDs; (c) `NationsCompetition.jsx` passes no `hrefForMatch`; (d) `combineCupLegs` spreads `...first` (leaving `id` on the parent card) while omitting `id` on individual `legs`, which would render invalid nested `<a>` tags or break clicking the second leg!
  - Expected outcome: `resultsAsOpenCup` and `normalizeSupplementalCup` preserve `id`; `combineCupLegs` puts `id` on each leg and sets parent `id: null`; `CupCompetition.jsx` routes `/^m_/` IDs to `/matchs/?id=...` and preserves `/matchs/?cdm=...` for Fjelstul `world-cup-history` keys; `NationsCompetition.jsx` routes `/^m_/` IDs to `/matchs/?id=...`; uncollected matches stay plain `<div>` rows with zero visual/CSS change.

- **CMD-09 — Match detail page rendering for a cup match (`MatchDetail.jsx`, desktop & mobile)**:
  - Failure mode: Opening `/matchs/?id=m_v...` for a cup match whose `leagueId` is absent from `manifest.competitions` could trigger an uncaught exception or broken layout in `MatchDetail`, `MatchNav`, `MatchTable`, or `MatchContext`.
  - Expected outcome: Opening a collected cup match in a real browser (desktop & mobile) renders scoreboard, team names/crests, events timeline, shot map/xG, lineups/player stats, and team stats with zero console/page errors and zero failed non-404 requests.
