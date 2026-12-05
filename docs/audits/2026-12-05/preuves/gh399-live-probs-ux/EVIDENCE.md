# E2E Evidence — GH #399 / VI-208 (Live Win Probabilities & Instant Live UX)

## Scope Verified

- **LP-06 / LP-07**: Live win/draw/loss probabilities on Home Ticker (`ComingTick`) and Calendar (`/matchs`) using `manifest.inplayModel` + `fixture.rates` + `/live/scores` (`score`, `minute`, `period`, `reds`) with exact mathematical parity against `MatchWinProbability` (`inplay-v2`) and zero extra HTTP requests. Finished live matches hide the probability bar; red cards adjust probabilities immediately; shares sum to `100 %`.
- **LP-08 / LP-09**: Clicking a live ticker card opens `tab=results` (never `tab=upcoming`) directly into `Direct` with warm live cache seeding, firing **0** `/api/read/club` preview requests; cold direct loads past kickoff defer `MatchPreview` during the brief initial live probe, also firing **0** `/api/read/club` preview requests.
- **LP-10**: `MatchNav` syncs immediately with `MatchDetail`'s `live` state (`data-live-tone="live"`, live score/clock, `tab=results` href, live `aria-label` including score).
- **LP-11**: Live event assist sanitization strips upstream `"assist by "` prefix (`"Passe de Pedro Neto"`, never `"Passe de assist by Pedro Neto"`).
- **Layout**: Zero `pageerror`, zero horizontal overflow on desktop (`1440×900`) and mobile (`393×852`).

## Setup & Exact Rerun Command

Built from worktree `/Users/lemonnierhugo/Agents/worktrees/vega-live-probs-ux` (branch `feat/live-win-probabilities-and-ux`) with Next.js production build (`npm --prefix dashboard run build`, `total_gz = 1167.7 KB <= 1280 KB`):

```bash
set -euo pipefail
cd /Users/lemonnierhugo/Agents/worktrees/vega-live-probs-ux
PORT=3099
NEXT_PUBLIC_API_ORIGIN="http://127.0.0.1:1" ./dashboard/node_modules/.bin/next start dashboard/frontend -H 127.0.0.1 -p "$PORT" >/tmp/gh399-next.log 2>&1 &
NEXT_PID=$!
trap 'kill "$NEXT_PID" 2>/dev/null || true' EXIT
for _ in $(seq 1 60); do
  if curl -s -o /dev/null "http://127.0.0.1:$PORT/matchs/"; then break; fi
  sleep 0.25
done
PLAYWRIGHT_CORE=/Users/lemonnierhugo/.npm/_npx/31e32ef8478fbf80/node_modules/playwright-core/index.js \
  node tests/e2e/gh399-live-probs-ux.e2e.mjs "http://127.0.0.1:$PORT" docs/audits/2026-12-05/preuves/gh399-live-probs-ux
```

## Expected vs Actual Outcomes

| Check | Expected | Actual | Status |
| --- | --- | --- | --- |
| `home_ticker_live_probs_desktop` | Live Chelsea 1–0 (22') shows `50 % / 26 % / 24 %`, `"Probabilités en direct"`, `tab=results`; finished Arsenal hides `.home-tick-odds`; upcoming Leeds keeps pre-match `24 % / 25 % / 51 %`; 0 overflow | Exact match (`01-desktop-home-live-probs.png`) | PASS |
| `click_to_live_match_and_nav_sync` | Click opens `Direct`, `1–0`, `22'`, `MatchNav` tile `data-live-tone="live"`, `tab=results`, `aria-label` contains `1–0`, `"Passe de Pedro Neto"`, `MatchWinProbability` `50 % / 26 % / 24 %`, `0` `/api/read/club` calls | Exact match (`clubCallsCount: 0`, `02-desktop-match-live-synced.png`) | PASS |
| `calendar_live_probs_with_red_card` | Live Chelsea 1–0 at 60' with home red card renders `40 % / 34 % / 26 %` (sum `100 %`, exact parity with `inplay.js`, >15 pp drop vs no red card); finished Arsenal hides `.list-forecast` | Exact match (`03-desktop-calendar-live-probs-redcard.png`) | PASS |
| `cold_live_load_zero_preview_aborts` | Direct navigation to `/matchs/?id=m_2nz4Kg` past kickoff with 300 ms delayed `/live/matches/{id}` fires `0` `/api/read/club` and `0` `/api/standings` preview calls, `0` hydration console errors, and lands on `[data-live-view]` | Exact match (`coldClubCallsCount: 0`, `coldStandingsCallsCount: 0`, `0` hydration errors) | PASS |
| `mobile_home_live_probs` | Mobile (`393×852`) shows live `50 % / 26 % / 24 %` with `0` horizontal overflow and `0` `pageerror` | Exact match (`04-mobile-home-live-probs.png`) | PASS |

## Output Artifacts

- `summary.json` — machine-readable assertions & DOM snapshots
- `01-desktop-home-live-probs.png` — Desktop Home Ticker live vs finished vs upcoming
- `02-desktop-match-live-synced.png` — Desktop Live Match after ticker click (synced `MatchNav`, clean assist, `50 % / 26 % / 24 %` parity)
- `03-desktop-calendar-live-probs-redcard.png` — Desktop Calendar live row with home red card (`40 % / 34 % / 26 %`)
- `04-mobile-home-live-probs.png` — Mobile Home Ticker live probabilities
