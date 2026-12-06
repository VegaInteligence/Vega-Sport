# Failure Modes — Final Frontend Cutover to Score Vega (v10) & Ballon d'Or / Trophée Saison (v2) (#426 / VI-220)

Every failure mode is verified by a dedicated automated test written **before** implementation.

## API Contract Failure Modes (`backend/api/test/v10-cutover.test.mjs`)

- **CUT-1 — `/api/rankings/level/player` missing `positionCount` and `breakout`:**
  - *Failure mode:* Switching the player page from `/api/rankings/power/player` to `/api/rankings/level/player` drops `"1er / N"` position totals (`positionCount`) and drops U23 breakout banners (or returns 404 for a breakout player who has no `api.player_levels` row).
  - *Expected outcome:* `/api/rankings/level/player` queries `positionCount` (total ranked players in `(season_id, universe, position)`) and `breakout` (from `api.player_breakouts` + `api.breakout_runs`) in the single batched CTE query; returns `{ season, player: { id, breakout } }` when a breakout player lacks a `player_levels` row, and `positionCount` + `breakout` on normal rows; `RANKING_SPECS["/api/rankings/level/player"]` declares `api.player_breakouts` and `api.breakout_runs`.

- **CUT-2 — `/api/rankings/level/history` missing for career evolution chart:**
  - *Failure mode:* Career evolution (`usePowerHistory`) reads legacy `api.power_players` via `/api/rankings/power/history`, causing a score discontinuity between the season rail (Score Vega) and the multi-season evolution chart.
  - *Expected outcome:* New endpoint `GET /api/rankings/level/history?player=<id>` reads `api.player_levels` ordered by `season ASC`, returning `{ id, seasons: [{ season, score, rank, positionRank, roleRank, position, positionKey, team, minutes, provisional, provisionalReason }] }`, 400 on invalid/missing `player`, 404 when absent; declared in `RANKING_SPECS` (`["api.player_levels", ID]`). Legacy `/api/rankings/power/history` stays backwards-compatible.

- **CUT-3 — `/api/read/players` directory showing legacy v8 scores:**
  - *Failure mode:* `/joueurs` table displays & sorts by `api.power_players.score` while `/power-ranking` and player pages display `api.player_levels.score`, showing two contradictory "Score Vega" numbers for the same player.
  - *Expected outcome:* `/api/read/players` prefers `api.player_levels` (`coalesce(lv.score, pp.score)` for sorting/ranking and inlined `power` object) and falls back to `api.power_players` only when `api.player_levels` has no row for that player/season; `resolveDirectoryState` tracks both `api.player_levels` and `api.power_players` `computed_at` and bumps `DIR_SHAPE`.

## Frontend & i18n Failure Modes (`tests/frontend-v10-cutover.test.mjs`)

- **CUT-4 — `/power-ranking` stuck on v8 `/api/rankings/power?kind=players&scope=all` and 7 roles:**
  - *Failure mode:* `useWholeRanking` queries v8 `/api/rankings/power?kind=players&scope=all&role=...` and omits `attacking_midfielder`, `wide_midfielder`, and `keeper_data` provisional reason.
  - *Expected outcome:* `useWholeRanking` queries `/api/rankings/level` (passing `position` when filtered), normalizes `role: r.positionKey` and `roleRank: r.positionRank`, exposes all 9 positions in `RANKING_ROLES` and `ROLE_LABEL`, and includes `keeper_data` in `PROVISIONAL_SHORT`.

- **CUT-5 — Ballon d'Or & Player power hooks stuck on v8 `/api/rankings/power`:**
  - *Failure mode:* `useBallonDorRanking` queries `/api/rankings/power?kind=players&limit=30`, and `playerPowerResource` / `usePlayerPower` query `/api/rankings/power/player`.
  - *Expected outcome:* `useBallonDorRanking` queries `/api/rankings/award?season=...&limit=30` (falling back to `/api/rankings/level?season=...&universe=men&limit=30` on 404); `playerPowerResource` / `usePlayerPower` query `/api/rankings/level/player` and normalize `role`, `roleRank`, `roleCount`, `ownContribution`, `clubLevel`; `vegaParts` and `localizeVegaParts` accept both `{ own, club }` and `{ ownContribution, clubLevel }`.

- **CUT-6 — Silent client-side `roleAssessments` fallback disguised as `Score Vega`:**
  - *Failure mode:* In `PlayerSeasonProfile.jsx`, when `power?.score == null`, the component silently computes client-side `roleAssessments(profile, cohorts)` and renders it in the `Score Vega` rail with a fake cohort rank.
  - *Expected outcome:* When `power?.score == null`, `PlayerSeasonProfile.jsx` returns `signal ? { signal } : null` (never synthesizing a `Score Vega` from `roleAssessments`), and `PROVISIONAL_KEYS` maps `keeper_data` to `player.provisional.keeper_data`.

- **CUT-7 — SSR bootstrap, reports, onboarding, and history still hitting v8 player endpoints:**
  - *Failure mode:* `entity-bootstrap.js`, `report-data.js`, `AccountOnboardingDialog.jsx`, and `player-availability.js` still query `/api/rankings/power/player`, `/api/rankings/power?kind=players`, and `/api/rankings/power/history`.
  - *Expected outcome:* All four switch to `/api/rankings/level/player`, `/api/rankings/level`, and `/api/rankings/level/history` (with 404 fallback to `/api/rankings/power/history` for legacy seasons), while keeping club Elo reads on `/api/rankings/power?kind=clubs`. `buildPlayerReport` maps `positionRank`/`positionCount` and guards non-object `p.blocks`.

- **CUT-8 — 8-locale i18n parity & zero internal version/algorithm leakage:**
  - *Failure mode:* Missing translations for `attacking_midfielder`, `wide_midfielder`, or `keeper_data` in any of the 8 locales (`fr`, `en`, `es`, `de`, `it`, `nl`, `pt`, `ru`), or leaking internal strings (`v2`, `v8`, `v9`, `v10`, `VOR`, `CTMC`, `Dixon-Coles`, `Shin`) into user-facing labels.
  - *Expected outcome:* All 8 message catalogs (`src/i18n/messages/*.js`) have `ranking.role.{attacking_midfielder,wide_midfielder}`, `ranking.position.{attacking_midfielder,wide_midfielder}`, clean `ranking.position.winger`, and `ranking.provisional.keeper_data`; `details-fr.js` and all 7 `public/i18n/details/*.json` have `player.provisional.keeper_data`; ZERO version tags or internal algorithm names appear in any of these strings.
