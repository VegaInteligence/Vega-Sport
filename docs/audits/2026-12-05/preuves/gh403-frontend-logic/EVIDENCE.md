# Evidence — GH #403 / VI-211 (P0-3 Frontend Pure Logic & Math Bug Fixes)

- **Date**: 2026-12-05
- **Issue**: GH `#403` / Linear `VI-211`
- **Branch**: `fix/p0-frontend-logic`
- **Failure modes spec**: `docs/FAILURE_MODES_GH403_FRONTEND_LOGIC.md`
- **Scope**: 11 pure frontend logic & math defects (`FE-1` through `FE-11`), zero visual redesign or layout change.

## Setup & Inputs
- Node.js `v26.4.0`, Bun `1.4.4`, Next.js `16.4.6` (Turbopack)
- Worktree branched from `main` (`a61e185d`)
- Dependencies installed via `bun install --frozen-lockfile` inside `dashboard/`

## Exact Rerun Commands
```bash
# 1. Targeted TDD suite for GH #403 (FE-1 .. FE-11)
node --test tests/p0-frontend-logic.test.mjs

# 2. Full site test suite (including competition-logos-guard.test.mjs)
node --test tests/*.test.mjs

# 3. Production Next.js build + gzip bundle budget verification
cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build
```

## Expected Outcomes vs Actual Results

| Check | Expected | Actual | Status |
| --- | --- | --- | --- |
| Pre-implementation RED run (`tests/p0-frontend-logic.test.mjs`) | 13/13 fail before fixes | 0 pass, 13 fail | Verified RED |
| Post-implementation targeted TDD (`tests/p0-frontend-logic.test.mjs`) | 13/13 pass | 13 pass, 0 fail (`670ms`) | PASS |
| Full site suite (`node --test tests/*.test.mjs`) | All site tests pass, 0 regressions | **1296 pass, 0 fail, 0 skipped** (`11.8s`) | PASS |
| `tests/competition-logos-guard.test.mjs` | Pass | Included in full suite, PASS | PASS |
| Next.js production build (`bun run build`) | 166/166 static routes built, 0 errors | Compiled in `4.3s`, TS `25ms`, `166/166` pages | PASS |
| Gzip bundle budgets | CSS ≤ 160 / 32 KiB, JS ≤ 1280 / 110 KiB | CSS `125.2` / `18.7` KiB; JS `1175.0` / `73.0` KiB | PASS |

## Verified Changes Summary
- **FE-1** (`ClubScoutUI.jsx`): Flipped left/right axis endpoint labels when `axis.invert` is true so PPDA prints `← Bloc qui attend` on the high-PPDA left and `Pressing haut et agressif →` on the low-PPDA right.
- **FE-2** (`standings-zones.js`, `ballon-dor.js`, `OverviewPage.jsx`): Placed UEFA EPS direct `"cl"` slot before `"cl-q"` for ranks 5+; wired `useBallonDorRanking(season, enabled)` into `CompactOverview` gated strictly on `raceOpen` or `?ballondor=ouvert`.
- **FE-3** (`player-playing-time.js`, `tests/player-playing-time.test.mjs`): Supported 120-minute extra-time matches (`capacity = 120`) without nulling season playing-time percentages while still rejecting `> 120` or conflicting rows.
- **FE-4** (`PlayerNeighbours.jsx`): Replaced dead `answer?.neighbours` lookup with `answer?.similar`.
- **FE-5** (`scouting.js`, `PlayerSeasonProfile.jsx`): Added shared `displayMetricPercentile()` and inverted `lowerIsBetter` percentiles in the full season metrics table to match `PlayerScoutOverview.jsx`.
- **FE-6** (`club-supported.js`, `ClubScoutProfile.jsx`, `PlayerScoutCharts.jsx`): Added `compareGaps()` restricting club gap comparisons to jointly measured axes; removed `?? 0` coercion in `Comparison`; made `RadarChart` null-safe (no origin dots, no `NaN`/`Pnull`).
- **FE-7** (`club-supported.js`): Subtracted known `ownGoalsFor` on both sides in `goalsBesideXg()`.
- **FE-8** (`club-game-states.js`): Excluded shoot-outs (`penalties`/`Penalties`), sorted goals by `(periodRank, rawMinute, added)`, normalized Opta 1H/2H stoppage time in real minutes, and respected 120-minute extra-time floors.
- **FE-9** (`match-tabs.js`): Deduplicated companion `redcard` + `secondyellow` dismissals in `cardsOf()` and enforced `GRADE_SEASON_MINUTES` (20') on `leaders().grade`.
- **FE-10** (`momentum.js`): Averaged duplicate floored-minute momentum samples instead of summing them and rejected spells crossing half-time (`45 → 46`) or full-time (`90 → 91`).
- **FE-11** (`player-availability.js`, `grades.js`, `player-recent.js`, `match-preview.js`): Merged overlapping clipped absence intervals in `availability()`; exported `zOfGrade()` and `weightedMeanGrade()` in `grades.js` and updated `recentForm()` and `inForm()` to average match grades in z-space.
