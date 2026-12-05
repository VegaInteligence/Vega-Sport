# Failure Modes — GH #409 / VI-213 (Live/Provisional Consistency, UEFA/Native Schedules, Dates & Knockout Brackets)

Written strictly **before** implementation (`AGENTS.md` tests-first protocol).

## Failure Modes & Expected Outcomes

### BH-01: Provisional final scores & core `in_play` past KO + 4.5 h (`CalendarPage`, `MatchNav`)
- **Failure mode 1a**: Core still `not_started` at `KO + 5 h`, `/live/scores` holds `{ status: "finished", score: { home: 2, away: 1 } }`. Calendar `fixtureState()` returns `"stale"`, dropping the ID from `liveCandidateIds` and reverting the row to kickoff time (`15:00`), while `MatchNav` neighbour tiles also drop out of `liveTileIds` and revert to kickoff date/time.
- **Failure mode 1b**: Core stuck on `in_play` at `KO + 5 h` with no live feed entry. `MatchNav` drops the ID from `liveTileIds` (`liveData = null`), while `showLive = !isFinished && match.status === "in_play"` stays `true`, permanently painting a red `● En direct` badge over stale core scores.
- **Expected**: Both `CalendarPage` and `MatchNav` include `(KO + 4.5 h .. KO + 72 h]` (`isProvisionalFallbackWindow`) in `useLiveScores` candidates. Outside `isLiveWindow`, rows/tiles render the live entry **only** when `liveData.status === "finished" || liveData.status === "abandoned"`. `MatchNav` also keeps core `in_play` IDs in `liveTileIds` and never paints a red live dot outside `isLiveWindow` when `liveData` is null.

### BH-02: Home Ticker static pre-match odds under `● EN DIRECT`, canceled/postponed promotion, and Calendar `scheduled`
- **Failure mode 2a**: On `HomeMatchday` (`ComingTick`), while `m.tick === "live"` and `/live/scores` is unavailable or `rates`/`minute` are absent, `liveForecast` returns `{ ...base, isLive: false }` and `ComingTick` displays static pre-match percentages underneath `● EN DIRECT` or a live `3–0` score.
- **Failure mode 2b**: `home-upcoming.js` `ahead()` excludes only `finished` and `in_play`, promoting future `postponed`, `canceled`, `abandoned`, and `awarded` fixtures into the Home Billboard and Ticker as upcoming.
- **Failure mode 2c**: `CalendarPage` `isEntryLive` counts a `liveData.status === "scheduled"` entry as live.
- **Expected**: `ComingTick` suppresses static pre-match shares whenever `inplayModel` is active and a live score is displayed (`tickLive.scores !== null`) unless `computedLiveForecast?.isLive === true` (preserving legacy pre-score `F1` fallback before scores arrive). `ahead()` excludes all terminal/off statuses (`finished`, `in_play`, `postponed`, `canceled`, `abandoned`, `awarded`). `CalendarPage` `isEntryLive` excludes `status === "scheduled"` when core is not `in_play`.

### BH-03: Off-statuses (`postponed`/`canceled`/`awarded`/`abandoned`), cold-load `in_play` flash & active `MatchNav` corrected score
- **Failure mode 3a**: Opening a `postponed`, `canceled`, or `awarded` match on `MatchDetail` falls through to `"Score en cours de collecte"`, renders `— – —`, and opens full post-match tabs.
- **Failure mode 3b**: Cold-loading a core `in_play` match omits `match.status === "in_play"` from `liveProbePending`, flashing `"Score en cours de collecte"` and `Compositions` before switching to `Direct`.
- **Failure mode 3c**: `liveFeed` emits a `"Coup d’envoi"` row for a live `abandoned` match that has null score, null minute, and zero events (PitchAPI's pre-kickoff postponed/canceled encoding).
- **Failure mode 3d**: `MatchLink` renders `— – —` for `postponed`/`canceled`/`abandoned` fixtures, and `MatchNav` tiles show kickoff time with no off-status cue.
- **Failure mode 3e**: `MatchNav` active-tile sync returns early when `finished(m) && played(m)` even if `MatchDetail`'s authoritative `/summary` carries a corrected score (`2–1` vs cached `1–1`).
- **Expected**: `MatchDetail` renders clear localized status labels (`Reporté`, `Annulé`, `Interrompu`, `Terminé`), avoids fake `— – —` and empty post-match tabs for never-played `postponed`/`canceled` matches, includes core `in_play` in `liveProbePending`, and `liveFeed` omits `"Coup d’envoi"` when an abandoned feed has no score, no minute, and no events. `MatchLink` and `MatchNav` render off-status labels cleanly, and `MatchNav` syncs active tile scores whenever status or either score differs.

### BH-04: Competition & Club schedules live/provisional sync + Paris date alignment
- **Failure mode 4a**: `MatchdaySchedule` passes raw fixtures to `MatchLink` without live scores, showing kickoff `21:00` + pre-match forecast bar + `tab=upcoming` link during live play (`23' 0–0`) or after provisional full-time (`3–0`). `ClubScoutTabs` Upcoming does the same.
- **Failure mode 4b**: `MatchLink` formats UTC `m.date` beside Paris `formatClock(timeUtc)` and `ClubScoutTabs` formats UTC `dateShort(match.date)` beside Paris `formatClock(timeUtc)`, shifting late UTC kickoffs (`23:30Z`) and rescheduled fixtures (`date: "2026-12-14", time_utc: "2026-12-13T14:00:00Z"`) onto the wrong calendar day.
- **Expected**: `MatchdaySchedule` and `ClubScoutTabs` subscribe visible live/provisional candidates via `useLiveScores` and render live/provisional score & clock (with live forecast only when `isLive`, and no `tab=upcoming` once live/finished). Both format the match date in `Europe/Paris` from `timeUtc || date`.

### BH-05: UEFA League Phase upcoming rounds (`J6–J8` / `J5–J6`), postponed/reverse swap guard & `"Qualifications"`
- **Failure mode 5a**: `inferRounds()` bails out when a non-numeric stage (`Qualifying`) coexists with numeric League Phase rounds (`1..5`, 36 clubs × 18 matches), dropping all 54 UCL (`J6–J8`), 54 UEL (`J6–J8`), and 36 UECL (`J5–J6`) upcoming matches from `MatchNav` and dumping `J7–J8` into `Journée non renseignée`.
- **Failure mode 5b**: `fillGroup()` assigns a later reverse fixture (`D–C` from `J4`, scheduled after complete rounds `J2` and `J3`) into partial `J1` when `C–D` was postponed after `J4`, swapping `J1` and `J4`.
- **Failure mode 5c**: `"Qualifying"` displays untranslated in French schedule headers and pickers.
- **Expected**: `inferRounds()` preserves non-numeric stages (e.g., `Qualifying`) while sequentially inferring numeric rounds (`6, 7, 8` / `5, 6`) for fixtures involving exclusively the numeric stage's clubs after earlier non-numeric stages. `fillGroup()` refuses to guess when a pair has >1 unnamed fixture in `rest` and the candidate fixture is scheduled at or after `laterCompleteTime(groupNum)`. `"Qualifying"` localizes to `"Qualifications"` in French.

### BH-06: Competition `defaultMatchday` advance-round jump & `/api/matchdays` error resilience
- **Failure mode 6a**: `defaultMatchday(groups, "finished")` selects a sparse future advance round (`J23` with 2 finished matches on Dec 5 and 8 in Feb) over an actively in-progress round (`J15` with finished matches on Dec 4 and remaining matches on Dec 6).
- **Failure mode 6b**: `MatchdaySchedule` discards fixture `round_name` and `CompetitionEdition`'s `value.rounds` if `/api/matchdays` returns 503, collapsing a labeled cup schedule into `"Journée non renseignée"`.
- **Expected**: `defaultMatchday` prefers an actively in-progress round (or chronologically current round) over an isolated advance future round; `MatchdaySchedule` seeds rounds from `initialRounds` and each fixture's `round_name` before merging `/api/matchdays`.

### BH-07: Native `l_v*` hyphenated season HTTP 400 (`fixture-pages`, `MatchNav`)
- **Failure mode**: Native `l_v*` match summaries return `season: "2026-2027"`; `completeFixtures` / `MatchNav` send `season=2026-2027` to `/api/fixtures/season`, causing HTTP 400 `INVALID_PARAMETER` (while `season=2026/2027` returns HTTP 200).
- **Expected**: Normalize `YYYY-YYYY` → `YYYY/YYYY` in `fixture-pages.js` and `MatchNav.jsx` before season fixture API requests, and handle HTTP 400 cleanly in `readSeason`.

### BH-08: Knockout brackets (`knockout-bracket.js`)
- **Failure mode 8a**: `buildKnockoutBracket` and `combineCupLegs` call `knockoutStage(match.roundName || match.round)`. OpenFootball strings like `"Finals, Final"` are truthy yet unrecognized by `knockoutStage()`, skipping fallback to `match.round` (`"Finale"`) and returning `rounds: []` for Copa Libertadores 2024.
- **Failure mode 8b**: `nativeKnockoutMatches` and `nativeSingleKnockoutMatches` ignore `score_penalty_home` / `score_penalty_away` (and `match.round_name`), leaving shootout-decided finals with `penalties: null` and `champion: null`.
- **Expected**: Resolve stage via `knockoutStage(match.roundName) || knockoutStage(match.round)` and propagate penalty shootout pairs aligned to displayed team order (flipped when the deciding second leg has reversed sides).

### BH-09: Calendar week-strip active day count & French `1re journée`
- **Failure mode 9a**: When a busy week exceeds 400 matches (`WEEK_PAGES = 8`), `coveredDay(d, read)` is `false` for Fri/Sat/Sun so the selected day pill stays blank even after `dayResource` completes with `entries`.
- **Failure mode 9b**: `CalendarPage` renders `1e journée` instead of `1re journée` in French for round 1.
- **Expected**: Populate the selected day pill count from `dayRead` once loaded (`!dayRead.publicationUnsettled && dayRead.complete`), and render `1re journée` for round 1 in French.
