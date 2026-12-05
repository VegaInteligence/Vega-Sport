# Evidence — GH #417 / VI-217 (Live Suspended, Shootout Penalties, Status Reason, Read API Seasons & Frontend Polish)

- **Branch**: `fix/live-suspended-shootout-api-seasons`
- **Issue**: `GH #417` / `VI-217`
- **Date**: 2026-12-05

## Setup & Inputs

- Built Next.js production server (`dashboard/frontend`: `npm run build`, 166/166 pages, `TOTAL_JS_GZ_KB = 1185.7 KB <= 1,280.0 KB`) started locally on `http://127.0.0.1:3199`.
- Intercepted `/api/dashboard/manifest`, `/live/config`, `/live/scores`, `/live/matches/*`, `/api/fixtures`, `/api/fixtures/season`, and `/api/matches/*/summary` via deterministic Playwright fixtures covering:
  - Core `suspended` fixture (`m_v0801483`, `1–2`, season `2026-2027`)
  - Live `suspended` fixture (`m_susp01`, `1–1`, `57’`, `suspended: true`)
  - Live `penalties` shootout fixture without kick events (`m_pens01`, `1–1`, `penalties: { home: 0, away: 2 }`)
  - Live `abandoned` with `statusReason: "postponed"` (`m_0WtDbV`)
  - Live `half_time` without events (`m_ht0001`, `2–1`)

## Exact Rerun Commands

```bash
# Python live suites + CI suite discovery
PYTHONPATH=backend:backend/tests python3 -m unittest \
  test_gh417_live_suspended_shootout test_live test_live_pitchapi_e2e \
  test_live_pitchapi_stream_e2e test_live_v2_rate_limit_and_enrichment
PYTHONPATH=backend python3 -c "import sys; sys.path.insert(0, 'backend/ci'); import python_suites; print(len(python_suites.discover()))"

# Live + Read API tests
node --test backend/api/test/gh417-live-and-seasons.test.mjs backend/api/test/live.test.mjs

# Full frontend test suite
node --test tests/*.test.mjs

# Production build + JS gzip check
(cd dashboard/frontend && npm run build)

# Playwright E2E (desktop 1440x900 + mobile 393x852)
PLAYWRIGHT_CORE="/Users/lemonnierhugo/.npm/_npx/31e32ef8478fbf80/node_modules/playwright-core" \
  node tests/e2e/gh417-live-suspended-shootout.e2e.mjs http://127.0.0.1:3199 docs/audits/2026-12-05/preuves/gh417-live-api-frontend
```

## Expected vs Actual Results

| Check | Expected | Actual |
| --- | --- | --- |
| Python live suites (`test_gh417_live_suspended_shootout` + 4 live suites) | 0 failures | `229` ran (`52` active passed, `177` PG-backed skipped locally; CI PG18 runs all) |
| Live + Read API unit tests (`gh417-live-and-seasons.test.mjs`, `live.test.mjs`) | 14/14 pass | `14/14` pass (`fail 0`) |
| Full frontend test suite (`tests/*.test.mjs`) | 1,333/1,333 pass | `1,333/1,333` pass (`fail 0`) |
| Next.js production build + JS gzip cap | 166/166 static pages, `<= 1,280 KB` | `166/166` pages, `TOTAL_JS_GZ_KB = 1185.7 KB` |
| Playwright E2E (`gh417-live-suspended-shootout.e2e.mjs`) | `6/6` desktop + mobile checks, zero `pageerror`, zero horizontal overflow | `E2E_GH417_OK {"checks":6}` |

## Visual & Artifact Files

- `desktop-calendar-states.png`: side-by-side Calendar verification (`1 – 1 TAB` + `Tirs au but 0 – 2`, `Reporté`, `2 – 1 Mi-temps`, `1 – 1 57’` amber pause, and core suspended `1 – 2` pill + `Interrompu` note underneath).
- `desktop-live-shootout.png`: MatchDetail live shootout without kick events (`1 (0)` / `1 (2)` nav tile, `Tirs au but 0–2` scoreboard + right card, single `● Tirs au but` header without duplication, no fabricated `0–0` timeline markers).
- `desktop-live-suspended.png`: MatchDetail live suspended (`Interrompu · 57’` scoreboard, `● 57’ Interrompu` feed header).
- `mobile-calendar-states.png`: Mobile 393×852 layout with zero horizontal overflow (`overflow: false`).
- `summary.json`: machine-readable assertion trace for all 6 E2E scenarios.
