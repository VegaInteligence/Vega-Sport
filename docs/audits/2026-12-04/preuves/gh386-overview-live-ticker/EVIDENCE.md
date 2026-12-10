# Evidence — GH #386 / VI-204 (Lot 4: Live Score & Clock on Vue d'ensemble Ticker + Shared WebSocket Multiplexing)

- **Branch**: `feat/overview-live-ticker-score`
- **Issue**: `VegaInteligence/Vega-Sport#386` / Linear `VI-204`
- **Date**: 2026-12-04
- **Approved Design Mockup**: `vue-ensemble-live-score-mockup.html` (explicitly validated by user before implementation)

## Scope Delivered

- **Live Score & Match Clock on Vue d'ensemble (`HomeTicker` / `ComingTick`)**:
  - `dashboard/frontend/src/services/match-live.js`: Added pure `liveTickState(live, { isLive, kickoffText, t })` mapping active live feeds (`in_play`, `half_time`, `penalties`, `suspended`), fallback (no fabricated `0-0`), and terminal states (`finished`, `abandoned`, including after `families.score === "core"` handoff while `/api/read/home` is still cached). Strict `Number.isInteger >= 0` guards on scores/minutes and `> 0` on `minuteAdded`.
  - `dashboard/frontend/src/components/HomeMatchday.jsx`: `ComingTick` subscribes to `useLiveMatch(fixture.id, live, { scoreOnly: true })` ONLY for `m.tick === "live"` cards (upcoming cards stay unsubscribed), guards `Number.isFinite(m.time)` on `kickoffFormatter`, renders tabular right-aligned `<b>` scores with `.is-lost` dimming on provisional finish, pulsing red dot / steady gold pause dot, accessible `aria-label` on `.home-tick-top`, and opens `matchHref` for any active/over live feed.
  - `dashboard/frontend/src/home.css` & `dashboard/frontend/src/home-pills.css`: WCAG AA light/dark contrast via `light-dark(var(--danger, #b53630), #ff6b61)` (5.08:1 / 6.17:1) and `light-dark(var(--warning-ink, #7a5512), var(--gold, #d9b45a))` (5.73:1 / 8.71:1), `.home-tick-team { min-height: 25px; }` (zero desktop vertical shift on score hydration), and `prefers-reduced-motion` support.
  - `dashboard/frontend/src/i18n/messages/{fr,en,es,de,it,nl,pt,ru}.js`: Added synchronous `common.halfTime`, `common.abandoned`, `common.penaltiesShort` across all 8 locales with 100% key parity.
- **Shared AppSync Events WebSocket Multiplexing & Terminal Quiescence**:
  - `dashboard/frontend/src/services/live-client.js`: Multiplexes concurrent match subscriptions sharing the same AppSync config over **ONE** shared WebSocket (`WeakMap<WebSocketImpl, Map<poolKey, conn>>`), with unique subscription IDs (including duplicate same-match subscribers), immediate subscribe for late joiners on an acked socket, single `online` listener & single jittered exponential backoff timer, full `PL-63c` `hadFailure` recovery, and deduplicated `forgetLiveConfig(expected)`.
  - `dashboard/frontend/src/hooks/useLiveMatch.js`: Deduplicates refusal config refreshes via `forgetLiveConfig(refusedConfigRef.current)`, preserves full 3-family (`score`/`events`/`stats === "core"`) handoff by default for `MatchDetail`, adds `{ scoreOnly: true }` quiescence for ticker cards (stopping 30 s polling & WebSocket once `score === "core"`), preserves `PL-06` polling for unconfirmed `abandoned` (`score === "live"`), and guards post-`stop()` continuations in `load()` and `onMessage()`.
- **Regression & E2E Tests**:
  - `tests/home-ticker-live.test.mjs`, `tests/live-client.test.mjs` (`PL-63c` + `L8`), `tests/use-live-match.test.mjs` (`L8d` + `L8e`), `tests/home-ticker.test.mjs`, `tests/home-match-rank.test.mjs`, `tests/e2e/home-ticker.e2e.mjs`.

## Reproducible Verification Commands & Observed Results

### 1. Full Frontend & Hook Test Suite

```bash
node --test tests/*.test.mjs
```

- **Result**: **1,264/1,264 PASS** (`0` fail, `0` skipped).

### 2. CI Zone Guard

```bash
CI=true PYTHONPATH=backend:backend/tests python3 -m unittest test_ci_zones
```

- **Result**: **31/31 PASS** (`5.82 s`).

### 3. Production Next.js 16.4.6 Turbopack Build

```bash
cd dashboard && npm run build
```

- **Result**: `✓ Compiled successfully in 882ms`; `✓ Generating static pages using 9 workers (166/166) in 1322ms`.

### 4. Independent Adversarial Audit

- **Round 1**: Caught `1 × P0` (per-card WebSocket fan-out + refusal `/live/config` storm), `3 × P1` (`kickoffFormatter` `NaN` crash, `liveTickState` terminal/malformed edge cases, light-theme contrast), and `P2`s (quiescence, `aria-label`, `matchHref`, desktop height shift, E2E fixture update). All fixed tests-first (RED -> GREEN).
- **Round 2**: Verified all R1 fixes (`0 × P0`); caught `2 × P1` (`MatchDetail` 3-family handoff quiescence & post-`stop()` fetch leak on buffered gap) + `2 × P2` (`min-height: 25px`, `suspended` clock + `PL-06` `abandoned` quiescence). All fixed tests-first (RED -> GREEN).
- **Round 3**: **0 × P0, 0 × P1, 0 × P2** — **CLEAN / APPROVED**.
