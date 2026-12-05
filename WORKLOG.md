# WORKLOG — GH #399 / VI-208 (Live Win Probabilities & Instant Live UX)

- **Issue**: [GH #399](https://github.com/VegaInteligence/Vega-Sport/issues/399) / [VI-208](https://linear.app/vegainteligence/issue/VI-208)
- **Branch / Worktree**: `feat/live-win-probabilities-and-ux` in `/Users/lemonnierhugo/Agents/worktrees/vega-live-probs-ux` (off `origin/main` `a61e185d`).
- **Goal**:
  1. Make win/draw/loss probabilities live (using `inplay-v2` with score, minute, period, and red cards) on Home Ticker (`ComingTick`) and Calendar (`/matchs`), with zero N+1 requests and exact parity with `MatchWinProbability`.
  2. Eliminate the live-click `À venir` flash / aborted preview requests, sync `MatchDetail`'s live state into `MatchNav` (active tile, live `href`, `aria-label`, and `Picker` rows), reduce `OFF_FOR_MS` from 5 min to 30 s so open tabs recover fast after deploy maintenance, and strip redundant `"assist by "` prefixes from PitchAPI live assists.
- **Constraints**:
  - Do NOT touch `#186` (`VI-126`).
  - Zero SQL migrations (no offline deploy window) and zero breaking changes to existing `forecast: { home, draw, away }` contracts (`rates: { home, away }` as sibling field, `inplayModel` on `/api/dashboard/manifest`).
  - Zero visual/layout redesign (reuses existing `.home-tick-odds` and `.list-forecast`).
  - Keep Next.js `total JS gz <= 1,280 KB`.
  - Tests-first (`docs/FAILURE_MODES_GH399_LIVE_PROBS_UX.md`), full suite + Playwright E2E with inspectable `EVIDENCE.md`, boss-led dual review (Claude Fable 5.2 High + Codex Astra 6.2 High), merge, deploy AWS, verify live in prod.
- **Progress**:
  - [x] AWS Deploy `#47520848089` (PR `#397` / `#394`) verified green in production.
  - [x] Live browser inspection on `vegasport.vercel.app` during Chelsea FC 1–0 Liverpool FC (`m_2nz4Kg`) confirmed root causes.
  - [x] GH `#399` / `VI-208` created, labeled `repo:vega-sport`, set `In Progress`, isolated worktree ready.
  - [x] Document failure modes (`LP-01`..`LP-11`) & write failing-first tests.
  - [x] Implement Live Ingestor + Live API + Read API + Frontend changes.
  - [x] Run full Python (228 tests), Read API DB-backed tests, Frontend (1,289/1,289), Next.js build (`1167.7 KB <= 1280 KB`), and Playwright E2E (`gh399-live-probs-ux.e2e.mjs` + `live-v2.e2e.mjs`) + `EVIDENCE.md`.
  - [x] Boss-led dual adversarial review (Claude Fable 5.2 High + Codex Astra 6.2 High): fixed DynamoDB `SCORE_PROJECTION`, `api.match_forecast_log` fallback after `forecast.refresh`, ETag invalidation on lineup/model writes, PitchAPI durable VAR disappearance reconciliation + partial-events/shootout guards, `(generation, revision)` ordering + stale-detail retry + WS `rememberLiveMatch`, deterministic SSR `settling` + 1.8 s probe cap + standings deferral, extra-time break / null-minute guards, `MatchNav` full-schedule live Picker, Calendar live-only bar, and bare `"assist by"` stripping.
  - [ ] PR green, squash-merge, cleanup branch/worktree, AWS deploy, live prod verification.
- **Next action**: Push branch, open PR (`Fixes #399`), wait for CI + Vercel Preview green, squash-merge, clean up branch/worktree, deploy AWS (`components=auto`), and verify live in production.
