# WORKLOG — GH #409 / VI-213 (Frontend Bug-Hunt Sweep: Live/Provisional Consistency, UEFA/Native Schedules, Dates & Knockout Brackets)

- **Issue**: [GH #409](https://github.com/VegaInteligence/Vega-Sport/issues/409) / [VI-213](https://linear.app/vegainteligence/issue/VI-213)
- **Branch / Worktree**: `fix/gh409-live-schedule-brackets-sweep` in `/tmp/vega-gh409` (off `origin/main` `18ac0cf3`).
- **Scope (verified via live 145-competition audit, 6-page prod crawl, Claude Fable 5.2 High, and Codex Astra 6.2 High)**:
  1. **BH-01**: Retain finished/abandoned provisional scores past `KO + 4.5 h` on Calendar & MatchNav neighbour tiles; stop showing permanent red `● En direct` on core `in_play` neighbour tiles past `KO + 4.5 h` while keeping `currentLive` and terminal entries accurate.
  2. **BH-02**: Never render static pre-match probabilities under `● EN DIRECT` + live score on Home Ticker (`ComingTick`); exclude `postponed`/`canceled`/`abandoned`/`awarded` from Home `ahead()` billboard/ticker; exclude `scheduled` from Calendar `isEntryLive` (without demoting core `in_play`) and align `.calendar-mid` `data-state`.
  3. **BH-03**: Proper status, score, KPI, and tab rendering for `postponed`/`canceled`/`awarded`/scoreless `abandoned` across `MatchDetail`, `MatchLink`, `MatchNav`, `match-tabs.js`, and `liveFeed`; include core `in_play` in `MatchDetail` `liveProbePending` (including `lineups` tab); sync corrected scores (including explicit `null`) onto the active `MatchNav` tile.
  4. **BH-04**: Live/provisional score & forecast sync in Competition `MatchdaySchedule` / `MatchLink` and Club Upcoming (`ClubScoutTabs`, `club-analysis.js`) with T-30m wake-up timers, plus Paris date alignment from `timeUtc || date` (fixing late UTC kickoffs and provider-rescheduled matches like LaLiga J16 Espanyol–Celta).
  5. **BH-05**: Mixed-stage `inferRounds()` supporting UEFA Champions League / Europa League / Conference League (`Qualifying` + League Phase `J1..J8` / `J1..J6`), anti-swap guard with shifted-window tighter-span check, preserved `"Phase de ligue · "` prefixes, and localized `"Qualifications"` label.
  6. **BH-06**: Guard `defaultMatchday` against sparse advance rounds (`J23`) hijacking either an active round (`J15`, strictly `not_started`/`in_play`) or the latest completed round (`J14`), and preserve already-known `round_name` / `value.rounds` in `MatchdaySchedule` on `/api/matchdays` 503.
  7. **BH-07**: Normalize hyphenated native seasons (`2026-2027` → `2026/2027`) in `fixture-pages.js` / `MatchNav` so all 76 `l_v*` competitions stop returning double HTTP 400 on `/api/fixtures/season`.
  8. **BH-08**: Fix `knockout-bracket.js` stage fallback (`knockoutStage(roundName) || knockoutStage(round)`) + `CupCompetition.jsx` `combineCupLegs` wiring for all open-cups (restoring Copa Libertadores 2024 bracket & champion `Botafogo`), and preserve penalty shootout scores in `nativeKnockoutMatches` & `nativeSingleKnockoutMatches`.
  9. **BH-09**: Populate Calendar active week-strip day count from `dayRead` when the week is truncated (>400 matches), and fix French `1re journée` ordinal.
- **Constraints**:
  - Do NOT touch `#186`, `VI-209`, `VI-210` (`inplay.js` / backend engine), or `VI-211` (`ClubScoutUI` / `standings-zones` / `PlayerNeighbours`).
  - Zero visual/layout redesign; preserve all existing tests and `TOTAL_JS_GZ_KB <= 1,280 KB`.
- **Progress**:
  - [x] Linear checked; GH `#409` / `VI-213` created, labeled `repo:vega-sport`, set `In Progress`.
  - [x] Wrote `docs/FAILURE_MODES_GH409_BUG_HUNT_SWEEP.md` & failing-first tests (`0/8` red before code).
  - [x] Implemented `BH-01`..`BH-09` + completed boss-led dual adversarial review (Claude Fable 5.2 High + Codex Astra 6.2 High) + Round-2 fixes.
  - [x] Verified `1,314/1,314` frontend tests, Next.js build (`166/166`, `1190.1 KB gz`), `6/6` Playwright E2E checks + visual screenshot review, and wrote `docs/audits/2026-12-05/preuves/gh409-bug-hunt/EVIDENCE.md`.
  - [ ] Commit, push, merge green PR (`Fixes #409`), clean up branch/worktree, verify live in prod, close `VI-213`.
- **Next action**: Stage, commit (`Fixes #409`), push `fix/gh409-live-schedule-brackets-sweep`, open PR, wait for green CI + Vercel Preview, merge, clean up, and verify live on `https://vegasport.vercel.app/`.
