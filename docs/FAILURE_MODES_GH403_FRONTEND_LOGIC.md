# Failure Modes — GH #403 / VI-211 (P0-3 Frontend Pure Logic & Math Bug Fixes)

> Documented **before** implementation per repository TDD policy (`AGENTS.md`).
> Scope: 11 pure frontend logic and mathematical defects identified in the 2026-12-05 calculations audit (`audit-calculs-vega-sport.md`). No visual redesign or layout change is in scope.

## FE-1 — PPDA 180° axis label polarity inversion (`ClubScoutUI.jsx:StyleSpectrum`)
- **Failure mode**: `STYLE_AXES` declares `ppda` with `invert: true`, `low: "Pressing haut et agressif"`, `high: "Bloc qui attend"`. `StyleSpectrum` reverses both the coordinate mapping (`x(v)`) and the numeric ticks (`18` on the left, `6` on the right), but prints `← {localizedAxis.low}` on the left and `{localizedAxis.high} →` on the right. Thus high PPDA (`18`) is labelled *Pressing haut* and low PPDA (`6`) is labelled *Bloc qui attend* (180° inverted on both Club Profile and Player Profile `PlayerStyleCards`).
- **Expected outcome**: When `axis.invert` is true, the left endpoint displays `← {localizedAxis.high}` and the right endpoint displays `{localizedAxis.low} →`. Non-inverted axes remain unchanged (`← low` left, `high →` right).

## FE-2 — UEFA EPS slot ordering & CompactOverview Ballon d'Or wiring (`standings-zones.js`, `OverviewPage.jsx`, `ballon-dor.js`)
- **Failure modes**:
  1. `europeanPlaces(rank, { eps: true })` appends `"cl"` after `qualifying` (`"cl-q"`). For association rank 5 (`direct = 3, qualifying = 1`), it emits `["cl", "cl", "cl", "cl-q", "cl", "el", "ecl"]`, giving 5th place a direct Champions League spot ahead of 4th place's qualifying spot.
  2. `CompactOverview` in `OverviewPage.jsx` hardcodes `ranking: null`, so even when `data.raceOpen === true` (after UCL quarter-finals) or `?ballondor=ouvert`, `BallonDorRace` can never render in compact mode.
- **Expected outcomes**:
  1. `europeanPlaces(5, { eps: true })` returns `["cl", "cl", "cl", "cl", "cl-q", "el", "ecl"]`; ranks 1–4 with `eps: true` remain `["cl", "cl", "cl", "cl", "cl", "el", "ecl"]`; ranks 6–10 with `eps: true` place the extra `"cl"` directly after `direct` and before `"cl-q"`.
  2. `useBallonDorRanking(season, enabled)` supports gating network fetches via `enabled` (default `true`). `CompactOverview` passes `enabled = Boolean(summary.value?.data?.raceOpen) || override === "ouvert"`, issuing zero extra requests when the race is closed and passing the ranking to `OverviewContent` when open (or overridden).

## FE-3 — Extra-time 120' appearances breaking season playing-time percentage (`player-playing-time.js`)
- **Failure mode**: `playerPlayingTime()` skips `covered++` whenever `played > 90`, which wipes out a player's entire season playing-time `percentage` to `null` as soon as they play more than 90 minutes in a single extra-time cup match (`91..120` minutes), and always uses `90 * matches` as `totalMinutes`.
- **Expected outcome**:
  - Matches with `game.extraTime === true` or an observed duration `90 < played <= 120` (or recovered halves `90 < fromHalves <= 120`) use a 120-minute match capacity (`totalMinutes += 120`), keeping `covered === matches` and yielding an exact `percentage <= 100`.
  - Impossible durations (`played > 120`, e.g., `135`) and conflicting duplicate match records (`[45, 90]`) remain excluded from `covered` and yield `percentage: null`.

## FE-4 — Dead property `answer?.neighbours` in `PlayerNeighbours.jsx`
- **Failure mode**: `PlayerNeighbours.jsx` builds `rawById` from `answer?.neighbours` instead of `answer?.similar` (the field returned by `/api/rankings/similar` and read by `neighbourRows()`), causing the localized context metadata (`raw.team`, localized position, index tag) to never match and silently fall back.
- **Expected outcome**: `PlayerNeighbours.jsx` indexes `answer?.similar`, rendering the localized club, position, and index tag for each similar player.

## FE-5 — Uninverted `lowerIsBetter` percentiles in `PlayerSeasonProfile.jsx`
- **Failure mode**: `rankMetric()` in `scouting.js` returns raw ascending percentiles (not inverted for `lowerIsBetter` metrics such as `goalsConceded` or `foulsCommitted`). `PlayerScoutOverview.jsx` inverts `100 - p`, whereas the full stats table in `PlayerSeasonProfile.jsx` prints `rank.percentile` raw, showing contradictory percentiles for the same metric on the same player page.
- **Expected outcome**: `PlayerSeasonProfile.jsx` displays `100 - rank.percentile` whenever `SCOUT_METRICS[key].lowerIsBetter` is true and `rank.percentile != null`, matching `PlayerScoutOverview.jsx`.

## FE-6 — Missing centiles coerced to `0` in Club Comparison (`ClubScoutProfile.jsx`, `PlayerScoutCharts.jsx`)
- **Failure mode**: `Gaps` computes `(self.centiles[key] ?? 0) - (other.centiles[key] ?? 0)`, fabricating phantom `+80` advantages on axes where one club lacks data (`null`). Similarly, `Comparison` coerces missing centiles to `0` before passing them to `RadarChart`, pulling the polygon to the origin and showing `0` instead of `—` in tooltips.
- **Expected outcome**:
  - `Gaps` compares only axes where both clubs have finite centiles (`Number.isFinite(self.centiles[key]) && Number.isFinite(other.centiles[key])`).
  - `Comparison` passes `club.centiles[key] ?? null` (never fabricated `0`) and builds radar axes from jointly available axes (when `>= 3` exist), while `RadarChart` skips vertices/dots on null values and formats missing values as `—` (never `Pnull` or `NaN`).

## FE-7 — Own goals not excluded in `goalsBesideXg()` (`club-supported.js`)
- **Failure mode**: `goalsBesideXg()` sums raw `row.gf` and `row.ga`, whereas `club-scout.js` excludes opponent own goals (`row.match[row.side].ownGoalsFor`) and club own goals (`row.match[oppSide].ownGoalsFor`) when comparing goals against xG (own goals generate 0 xG).
- **Expected outcome**: When `ownGoalsFor` is a known non-negative integer on the relevant match side (`row.match?.[row.side]?.ownGoalsFor` for `for`; opponent side's `ownGoalsFor` for `against`), `goalsBesideXg()` subtracts it (clamped `>= 0`). When absent, behavior stays identical to raw `gf`/`ga`.

## FE-8 — Shoot-out, extra-time, and Opta stoppage-time clock errors in `club-game-states.js`
- **Failure mode**:
  1. Shoot-out goals (`period === "penalties" || period === "Penalties"`) were included in `goals`, causing score mismatches against `row.gf`/`row.ga` and dropping matches.
  2. Stoppage time was encoded as `minute + added / 100` (shrinking 90+6 to 90.06 and compressing stoppage duration), Opta first-half stoppage goals (`minute: 47, period: "first_half"`) sorted *after* 46' second-half goals (inverting chronology and creating negative spans), and extra-time matches used `Math.max(93, ...)` instead of 120-minute floor.
- **Expected outcome**:
  1. Shoot-out shots (`penalties`/`Penalties`) are filtered out before counting goals.
  2. Goals are sorted strictly by `(periodOrder, rawMinute, minuteAdded)` so 1H stoppage (`47'`, `first_half`) always precedes 2H (`46'`, `second_half`).
  3. Timeline clock clamps 1H stoppage to `45`, computes 2H stoppage in real minutes (`90 + added` or `rawMinute` when `> 90`, clamped to `90` if match went to extra time), uses real extra-time minutes (`> 90`) when `extra_time`, guarantees non-negative spans (`Math.max(0, clock - last)`), and uses `end = Math.max(wentEt ? 120 : 93, ...)` so extra-time minutes sum cleanly to `>= 120`.

## FE-9 — Double-counted second yellow cards and sub-20' MOTM cameos (`match-tabs.js`)
- **Failure modes**:
  1. When a provider emits both `secondyellow` and `redcard` for the same dismissal, `cardsOf()` keeps both rows and `cardCount()` counts 2 red cards instead of 1.
  2. `leaders(rows)` picks the highest `grade` without enforcing the `GRADE_SEASON_MINUTES` (20-minute) threshold, allowing a sub-20' extreme cameo to win Man of the Match over a 90' starter.
- **Expected outcomes**:
  1. `cardsOf()` deduplicates companion `redcard` + `secondyellow` for the same dismissal (matching by player id or team+minute+added), preserving `"second"` so `cardCount()` reports 1 red card.
  2. `leaders(rows)` requires `r.minutes >= GRADE_SEASON_MINUTES` (20') for the `grade` leader (falling back to all graded rows only if no player meets the threshold).

## FE-10 — Momentum stoppage-time summing and half-time crossing (`momentum.js`)
- **Failure modes**:
  1. Multiple momentum readings sharing `Math.floor(minute)` (e.g., `45.1, 45.2, 45.3` or duplicate minute `45` stoppage samples) are **summed**, inflating minute 45/90 pressure by 3–5×.
  2. Although the code comment explicitly states *"A stretch cut by half-time ... is not a full spell"*, no check prevents a 5-minute window like `43..47` (or `88..92`) from crossing half-time (`45 → 46`) or full-time (`90 → 91`).
- **Expected outcomes**:
  1. Multiple values sharing the same floored minute are **averaged** (mean) rather than summed.
  2. Any spell crossing half-time (`from <= 45 && to >= 46`) or full-time (`from <= 90 && to >= 91`) is rejected.

## FE-11 — Overlapping injury day double-counting & non-linear grade averaging (`player-availability.js`, `grades.js`, `player-recent.js`, `match-preview.js`)
- **Failure modes**:
  1. `availability()` sums each recent absence's clipped duration independently; overlapping absences (e.g., illness during a knee injury) double-count calendar days and can exceed 365 days / 52 weeks in a 12-month window.
  2. `recentForm()` (`player-recent.js`) and `inForm()` (`match-preview.js`) take an arithmetic mean directly in bounded sigmoid grade space `[0, 100]` instead of z-space (`gradeOf(mean(z))`), contradicting `seasonGrade()` (`grades.js`), which notes *"averaging z, not grades: the curve compresses its tails"*.
- **Expected outcomes**:
  1. `availability()` merges overlapping/adjacent clipped intervals inside `[since, today]` before summing total days out, guaranteeing `days <= 366` and exact calendar-day coverage without double-counting.
  2. `grades.js` exports `zOfGrade(grade)` (exact inverse of `gradeOf(z)` clamped away from 0/100) and `weightedMeanGrade(rows, { minMinutes })` (minutes-weighted mean in z-space using `gradeZ` when finite else `zOfGrade(grade)`). Both `recentForm()` and `inForm()` aggregate match grades in z-space via `weightedMeanGrade` (minutes-weighted for `recentForm`, and consistent z-space mean for `inForm`).
