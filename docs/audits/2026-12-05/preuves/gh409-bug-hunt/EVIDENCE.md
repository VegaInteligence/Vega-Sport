# E2E Evidence — GH #409 / VI-213 (Frontend Bug-Hunt Sweep: Live/Provisional Consistency, UEFA/Native Schedules, Dates & Knockout Brackets)

- **Date**: 2026-12-05
- **Branch**: `fix/gh409-live-schedule-brackets-sweep` (base `origin/main` `18ac0cf3`)
- **Failure Modes Documented First**: [docs/FAILURE_MODES_GH409_BUG_HUNT_SWEEP.md](../../../../FAILURE_MODES_GH409_BUG_HUNT_SWEEP.md)

## Setup & Exact Rerun Command

```bash
cd dashboard && npm run build && cd ..
NEXT_TELEMETRY_DISABLED=1 node dashboard/node_modules/next/dist/bin/next start dashboard/frontend -H 127.0.0.1 -p 3097 &
SRV=$!
trap 'kill $SRV 2>/dev/null || true' EXIT
PLAYWRIGHT_CORE="${PLAYWRIGHT_CORE:-playwright-core}" \
  node tests/e2e/gh409-live-schedule-brackets.e2e.mjs \
  "http://127.0.0.1:3097" \
  "docs/audits/2026-12-05/preuves/gh409-bug-hunt"
```

## Expected vs Actual Outcomes

| Scenario | Expected | Actual |
| --- | --- | --- |
| Desktop UCL J6 (`m_ucl600`) MatchNav + Picker | Mixed-stage inference keeps `Qualifying` (`Qualifications`) + League Phase `1..8` (`9` picker groups); `J5` precedes `J6` cleanly in MatchNav strip | PASS — `uclPickerCount: 9`, strip precedes `J6` with `J5 · 24 nov.` (`m_ucl512`..`m_ucl517`), zero errors |
| Desktop Postponed Match (`m_post01`) | Status `Reporté · 5 déc. 2026`, kickoff time `15:30` (no `— – —`, no duplicate time, no empty post-match KPI bar), pre-match tabs only (`Avant-match`, `Compositions`, `Classement`) | PASS — `statusText: "Reporté · 5 déc. 2026"`, `scoreText: "15:30"`, `hasKpis: false`, `tabs: ["Avant-match", "Compositions", "Classement"]` |
| Desktop Calendar Provisional Past 4.5 h + `scheduled` Feed + Truncated Week + French `1re` | Finished provisional (`KO - 5h`) renders `2 – 1` in `over` state; `scheduled` feed entry stays `upcoming` on both row & `.calendar-mid` (no red live pill, no live filter); truncated week pill shows `2 matchs`; ordinal renders `1<sup>re</sup> journée` | PASS — `provState: "over"`, `provMid: "2 – 1"`, `schedState: "upcoming"`, `schedMidState: "upcoming"`, `activeDayCount: "2 matchs"`, `roundMeta: "Angleterre · 1<sup>re</sup> journée"`, `hasLiveFilter: false` |
| Desktop LaLiga Competition Schedule (`/api/matchdays` 503 + Sparse J23 + Live J15 + Rescheduled J16) | Defaults to `15ᵉ journée` despite sparse J23 & `/api/matchdays` 503; live J15 fixture renders `2 – 1 · 28’` with live win-probability bar (`94 % / 5 % / 1 %`) and `tab=results`; rescheduled J16 fixture (`date: 2026-12-14`, `time_utc: 2026-12-13T14:00:00Z`) renders `13 déc. 2026` | PASS — `heading: "15ᵉ journée"`, `nextHeading: "16ᵉ journée"`, live row `2 – 1 · 28’` + `94 % 5 % 1 %` + `tab=results`, rescheduled J16 `13 déc. 2026` |
| Desktop Native Hyphenated Season (`l_v0000345`, `sourceSeason=2026-2027`) | `normalizeFixtureSeason()` converts `2026-2027` → `2026/2027` before calling `/api/fixtures/season`, yielding zero HTTP 400 requests | PASS — `/api/fixtures/season?league=l_v0000345&season=2026%2F2027&detail=nav` (`0` HTTP 400s) |
| Mobile (393×852) UCL J6 MatchNav | Zero `pageerror`, zero horizontal overflow | PASS — `overflow: false`, zero errors |

## Build, Test & Review Checks (Round 2)

- Full frontend test suite (`node --test tests/*.test.mjs`): **1,314 / 1,314 passed** (0 failures, including `GH409-R2-1`..`GH409-R2-5`, `api-edge-key.test.mjs`, and `publication-changed.test.mjs`).
- Live production payload verification (`inferRounds` / `navRounds` / `normalizeFixtureSeason`):
  - UEFA Champions League `2026/2027`: `224 / 224` matches (`Qualifying: 80` + `J1..J8 × 18`).
  - UEFA Europa League `2026/2027`: `224 / 224` matches.
  - UEFA Conference League `2026/2027`: `364 / 364` matches.
  - LaLiga `2026/2027`: `380 / 380` matches (`defKey = regular:15`).
  - Native WSL `l_v0000345`: `2026-2027` → `2026/2027` HTTP 200 (`182` matches).
- Next.js production build (`cd dashboard && npm run build`): **compiled cleanly in 1.1 s** (`166 / 166` static pages), `TOTAL_JS_GZ_KB = 1190.1 KB` (`<= 1,280.0 KB` budget).
- Boss-led dual adversarial review (**Claude Fable 5.2 High** + **Codex Astra 6.2 High**) + visual inspection of every E2E screenshot: all verified findings resolved in Round 2 (open-cup `combineCupLegs` bracket wiring restoring Copa Libertadores 2024, `defaultMatchday` complete-J14 & canceled-J12 guards, `inferRounds` anti-swap shifted-window tighter-span check + `"Phase de ligue · "` label preservation, `CalendarPage` core `in_play` + `scheduled` feed preservation & `.calendar-mid` `data-state={rowState}`, `MatchNav` explicit `null` score clear & strict terminal-only policy past `4.5 h`, `MatchDetail` `awarded` + scoreless `abandoned` + `isOffUnplayed` suppression + `liveProbePending` on `lineups`, `MatchdaySchedule` & `ClubScoutTabs` T-30m wake-up timers + `upcomingClubMatches` `in_play` / `4.5 h` window + `MatchRowLink` effective status, and Round-2 LaLiga Competition E2E scenario).

## Visual Artifacts

- [desktop-ucl-j6-matchnav.png](./desktop-ucl-j6-matchnav.png)
- [desktop-postponed-match.png](./desktop-postponed-match.png)
- [desktop-calendar-provisional-5h.png](./desktop-calendar-provisional-5h.png)
- [desktop-laliga-schedule-live-and-dates.png](./desktop-laliga-schedule-live-and-dates.png)
- [mobile-ucl-j6-matchnav.png](./mobile-ucl-j6-matchnav.png)
- [summary.json](./summary.json)
