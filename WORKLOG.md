# WORKLOG — GH #404 / VI-212 (MatchNav Round-Inference Jump & Finished Provisional Match UX)

- **Issue**: [GH #404](https://github.com/VegaInteligence/Vega-Sport/issues/404) / [VI-212](https://linear.app/vegainteligence/issue/VI-212)
- **Branch / Worktree**: `fix/gh404-nav-rounds-provisional-live` in `/Users/lemonnierhugo/Developer/Coding Project/Vega-Sport-gh404` (off `origin/main` `3705ee46`).
- **Goal**:
  1. Fix `inferRounds()` (`dashboard/frontend/src/services/match-nav.js`) and wire it into `MatchdaySchedule.jsx` so early-played future rounds (e.g., LaLiga `J23` Dec 2 Supercopa fixtures) never steal upcoming fixtures from earlier rounds (`J16`), never abort inference of `J16..J38`, and never produce a `J15 → J23` jump in `MatchNav` or Competition schedules.
  2. Fix finished/abandoned provisional match UX (`match-live.js`, `live-client.js`, `remote-match.js`, `resource-cache.js`, `resources.js`, `MatchDetail.jsx`, `MatchNav.jsx`, `MatchLive.jsx`, `MatchLive.module.css`) so finished matches never render in live convention (`Direct` tab, live dot in `MatchLive`, `data-live` score, missing `is-finished`), retain their provisional score past `KO + 4.5h` via a single-shot fallback read (`KO + 4.5h .. KO + 72h`, zero polling / zero WS), and seamlessly auto-refresh core `/summary` in-place (including two-stage `pending → ready` handoffs and MatchNav active tile sync).
- **Constraints**:
  - Do NOT touch `#186` (`VI-126`).
  - Preserve strict non-guessing on ambiguous league schedules (`tests/match-nav-rounds.test.mjs` R46) and `PL-76` tab-key compatibility (`tests/live-v2.test.mjs`).
  - Zero visual/layout redesign (reuses existing tabs, status badge, and finished styles).
  - Keep Next.js `total JS gz <= 1,280 KB`.
- **Progress**:
  - [x] Linear coordination checked (`VI-209` / `VI-211` zero file overlap); GH `#404` / `VI-212` created, labeled `repo:vega-sport`, set `In Progress`.
  - [x] Documented failure modes (`docs/FAILURE_MODES_GH404_NAV_PROVISIONAL.md`) and wrote failing-first unit tests (`tests/gh404-nav-rounds-provisional-live.test.mjs`, verified 0/6 pass before editing).
  - [x] Implemented Round-1 fixes, verified live Top-7 + UCL payloads (`38/38` LaLiga, zero jumps), ran Round-1 Playwright E2E (`4/4` checks).
  - [x] Completed boss-led dual adversarial review (**Claude Fable 5.2 High** + **Codex Astra 6.2 High**) and resolved all verified P1 & P2 findings (`pending` partial handoff, active MatchNav tile score sync, 4.5 h clock on core `in_play`, leading/middle historical round gaps, `"02"`/`"2"` merge, >`2*(clubs-1)` partial rounds, `updateResource` cache persistence, CloudFront `[16s, 32s]` SWR retries, `abandoned` handoff, warm-cache revalidation).
  - [x] Verified Round-2: targeted suites **93/93**, full frontend suite **1,299/1,301** (2 space-in-path pre-existing local only), Next.js build **2.1 s / 1174.7 KB gz**, Round-2 Playwright E2E **4/4 checks** (`docs/audits/2026-12-05/preuves/gh404-nav-provisional/EVIDENCE.md`).
  - [ ] Commit, push, open PR (`Fixes #404`), wait for green CI + Vercel Preview, squash-merge.
  - [ ] Clean up local/remote branch & worktree, verify live in production (`https://vegasport.vercel.app/`), close/update `VI-212`.
- **Next action**: Commit, push `fix/gh404-nav-rounds-provisional-live`, and open PR (`Fixes #404`).
