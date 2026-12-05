# E2E Evidence — GH #404 / VI-212 (MatchNav Round Inference & Finished Provisional Match UX)

- **Date**: 2026-12-05
- **Branch**: `fix/gh404-nav-rounds-provisional-live` (base `origin/main` `3705ee46`)
- **Failure Modes Documented First**: [docs/FAILURE_MODES_GH404_NAV_PROVISIONAL.md](../../../../FAILURE_MODES_GH404_NAV_PROVISIONAL.md)

## Setup & Exact Rerun Command

```bash
cd dashboard && npm run build && cd ..
NEXT_TELEMETRY_DISABLED=1 node dashboard/node_modules/next/dist/bin/next start dashboard/frontend -H 127.0.0.1 -p 3098 &
SRV=$!
trap 'kill $SRV 2>/dev/null || true' EXIT
PLAYWRIGHT_CORE="${PLAYWRIGHT_CORE:-playwright-core}" \
  node tests/e2e/gh404-nav-rounds-provisional-live.e2e.mjs \
  "http://127.0.0.1:3098" \
  "docs/audits/2026-12-05/preuves/gh404-nav-provisional"
```

## Expected vs Actual Outcomes

| Scenario | Expected | Actual |
| --- | --- | --- |
| Desktop LaLiga Barça–Atlético (`m_0fuQ35`, `J23`) MatchNav + Picker | `J22` precedes `J23` (never `J15`), all `38` rounds present in Picker, zero overflow | PASS — strip: `J22` → `J23 · 2 déc.` → `J23 · 23 janv.`, `pickerCount: 38`, zero overflow |
| Desktop Man Utd `3–0` Coventry (`m_prov01`, `KO = now - 5h`) past 4.5h window | One-shot fallback retains `3–0` (`1` GET, `0` WS on `m_prov01`), active tab `Résumé` (no `Direct`), `is-finished`, no `data-live` on score, no live dot on `Terminé`, MatchNav tile `Terminé 3–0` | PASS — `munLiveGets: 1`, `0` WS on `m_prov01`/`m-prov01`, `tabs: ["Résumé", "Compositions", "Classement", "Avant-match"]`, `hasLiveDot: false`, `statusFinishedClass: true`, `scoreHasDataLive: false` |
| Desktop Two-Stage Live-to-Core Handoff (`m_hand01`, `KO = now - 2h`) | Starts on `Résumé` (no `Direct`); Stage A (`score: "core"`, `/summary` `state: "pending"`) keeps WS open; Stage B (`score`, `events`, `stats` `"core"`, `/summary` `state: "ready"`) auto-refreshes `/summary` in-place to `Terminé`, `2–1`, formations `4-3-3` / `4-4-2`, 6 tabs (`Statistiques` + `Analyses` unlocked), active MatchNav tile retains `2–1`, never `"Score en cours de collecte"` | PASS — `nfoSummaryGets: 3`, `formations: ["4-3-3", "4-4-2"]`, `tileScores: ["2", "1"]`, 6 tabs unlocked |
| Mobile (393×852) LaLiga + Man Utd provisional | Same invariants, zero `pageerror`, zero horizontal overflow | PASS — zero errors, zero overflow |

## Build, Test & Review Checks (Round 2)

- Targeted GH #404 + nav + live + schedule test suites (`10` files): **93/93 passed** (including `GH404-R2-1`..`GH404-R2-6`).
- Full frontend test suite (`tests/*.test.mjs`): **1,299/1,301 passed** locally (the 2 failures in `api-edge-key.test.mjs` and `publication-changed.test.mjs` are pre-existing URL-encoded space issues on local worktree paths containing spaces; CI runs on a space-free runner path).
- Live production payload audit (`navRounds` on live Top-7 + UCL): LaLiga `38/38` rounds (`380/380` matches, `jumps=[]`), PL `38/38`, Bundesliga `34/34`, Serie A `38/38`, Ligue 1 `34/34`.
- Next.js production build (`cd dashboard && npm run build`): **compiled cleanly in 2.1 s** (`166/166` static pages), `TOTAL_JS_GZ_KB = 1174.7 KB` (`<= 1,280.0 KB` budget).
- Boss-led dual adversarial review (**Claude Fable 5.2 High** + **Codex Astra 6.2 High**): all verified P1 & P2 findings resolved (partial `state: "pending"` handoff, MatchNav active tile score sync after `/summary` refresh, 4.5 h cutoff clock on core `in_play`, leading/middle historical round gaps, `"02"`/`"2"` label merge, 12-club 33-round leagues `> 2*(clubs-1)`, shared `useResource` cache persistence via `updateResource`, CloudFront SWR retries `[16s, 32s]`, `abandoned` handoff, warm-cache revalidation, and non-tautological two-stage E2E assertions).

## Visual Artifacts

- [desktop-laliga-barca-atletico-strip.png](./desktop-laliga-barca-atletico-strip.png)
- [desktop-laliga-picker-38-rounds.png](./desktop-laliga-picker-38-rounds.png)
- [desktop-manutd-coventry-provisional-finished.png](./desktop-manutd-coventry-provisional-finished.png)
- [mobile-laliga-barca-atletico.png](./mobile-laliga-barca-atletico.png)
- [mobile-manutd-coventry-provisional-finished.png](./mobile-manutd-coventry-provisional-finished.png)
- [summary.json](./summary.json)
