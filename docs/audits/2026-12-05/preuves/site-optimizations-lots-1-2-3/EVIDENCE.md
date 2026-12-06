# Verification Evidence — Site Optimizations (Lots 1, 2 & 3)

- **Date**: 2026-12-05 / 2026-12-06
- **Branch**: `perf/site-optimizations` (rebased onto `origin/main` @ `952231b20a`)
- **Worktree**: `/home/romai/.gemini/antigravity/brain/5fcd7b0e-c53c-41f3-baa4-3885a67ca7b0/scratch/wt`
- **Failure Modes Document**: `docs/audits/2026-12-05/site-optimizations-failure-modes.md` (`OPT-1A`..`OPT-3C`)
- **Linear Coordination**: Not executed via MCP (the configured Linear MCP server points to a different employer workspace and access was denied; noted per `AGENTS.md`).

---

## 1. Setup & Inputs

- **Runtime**: Node.js `v24.18.0` (`/home/romai/.nvm/versions/node/v24.18.0/bin/node`), Python `3.12`, Next.js `16.4.6 (Turbopack)`.
- **Browser**: Headless Chromium (`/home/romai/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome`) driven over Chrome DevTools Protocol (CDP) via Node 24 native `WebSocket`.
- **Stand-in Read API**: Local HTTP server on `http://127.0.0.1:4199` inside `run-e2e.mjs` serving deterministic fixtures for `/api/dashboard/manifest`, `/api/read/home`, `/api/read/home-local`, `/api/rankings/power`, `/api/rankings/level`, `/api/rankings/breakouts`, `/api/nations`, `/api/cup-index`, `/api/fixtures`, `/api/archives/index`, `/api/read/archive`, `/api/read/player`, `/api/assets`, and `/live/config`.

---

## 2. Exact Rerun Commands

### A. Red-before-code & full non-bun Node test suite (1,178 tests)
```bash
export PATH="/home/romai/.nvm/versions/node/v24.18.0/bin:$PATH"
cd /home/romai/.gemini/antigravity/brain/5fcd7b0e-c53c-41f3-baa4-3885a67ca7b0/scratch/wt
NON_BUN_TESTS=$(grep -L "react-runtime" tests/*.test.mjs)
node --test $NON_BUN_TESTS
```

### B. Production Next.js build & CI bundle size budgets
```bash
export PATH="/home/romai/.nvm/versions/node/v24.18.0/bin:$PATH"
cd /home/romai/.gemini/antigravity/brain/5fcd7b0e-c53c-41f3-baa4-3885a67ca7b0/scratch/wt/dashboard
rm -rf frontend/.next
NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  node node_modules/next/dist/bin/next build frontend
```

### C. Full SSR + Headless Chromium E2E harness (builds against stand-in API, starts `next start`, runs 17 HTTP/SSR + 7 Chromium checks, saves screenshots & JSON)
```bash
export PATH="/home/romai/.nvm/versions/node/v24.18.0/bin:$PATH"
node /home/romai/.gemini/antigravity/brain/5fcd7b0e-c53c-41f3-baa4-3885a67ca7b0/scratch/evidence/run-e2e.mjs --build
```

---

## 3. Expected vs Actual Outcomes

### 3.1 Automated Test Suite
| Check | Expected | Actual | Status |
|---|---|---|---|
| Red-before-code (`tests/site-optimizations-lots-1-2-3.test.mjs`) | 10/10 FAIL before implementation | 0 pass, 10 fail | PASS |
| Post-implementation (`tests/site-optimizations-lots-1-2-3.test.mjs`) | 10/10 PASS | 10 pass, 0 fail (159 ms) | PASS |
| Full non-bun site suite (`tests/*.test.mjs` excl. `react-runtime`) | 1,301/1,301 PASS | 1,301 pass, 0 fail, 0 skipped (15.8 s) | PASS |
| 8 `react-runtime.mjs` tests (`archive`, `archive_attribution`, `dashboard`, `explorer`, `openfootball_history`, `research-radar`, `season_charts`, `season_player_render`) | Requires Linux `bun` binary | **NOT EXECUTED** (no Linux `bun` binary in sandbox) | UNVERIFIED LOCALLY |

### 3.2 Production Build & Bundle Budgets (`.github/workflows/ci.yml`)
| Metric | Baseline (`ff8d886c53`) | After Lots 1–3 | CI Budget | Status |
|---|---|---|---|---|
| Static pages generated | 166 / 166 | 166 / 166 | All green | PASS |
| Total CSS gz (all routes combined) | 123.9 KB (28 files) | 127.0 KB (31 files, rebased on `952231b20a`) | <= 160 KB | PASS |
| Max single CSS gz | 18.4 KB | 23.4 KB | <= 32 KB | PASS |
| Max single JS chunk gz | 71.2 KB | 73.0 KB | <= 110 KB | PASS |
| Total JS gz | 1,194.2 KB (100 files) | 1,215.1 KB (102 files, rebased on `952231b20a`) | <= 1,280 KB | PASS |

**Per-route CSS code splitting (`OPT-1B`)**:
- `player-performance.css` (`.pc-hero`, `.player-performance`): **0 KB on initial load across all routes** — lazy-loaded solely with `PlayerDetails.jsx` when a player modal opens.
- `/power-ranking`, `/classement-joueurs`: **4 CSS files, 32.7 KB gz** (0 of the 4 scoped sheets loaded).
- `/archives`, `/conditions-utilisation`: **5 CSS files, 32.8–34.1 KB gz** (0 of the 4 scoped sheets loaded).
- `/clubs`, `/joueurs`: **40.3–41.8 KB gz** (`research.css` only; no `competition-selector.css`, `match-analysis.css`, or `player-performance.css`).
- `/competitions`: **57.0 KB gz** (`competition-selector.css` only).
- `/nations`: **78.3 KB gz** (`competition-selector.css` + `research.css`).
- `/matchs`: **65.8 KB gz** (`competition-selector.css` + `match-analysis.css` + `research.css`).

### 3.3 End-to-End HTTP / SSR / Security / SEO & Real Chromium Verification (`run-e2e.mjs`)
All **17 HTTP/SSR checks** and **7 Chromium browser checks** passed with **0 page errors, 0 React hydration errors, 0 console errors, and 0 failed same-origin network responses**:

1. `GET /` (FR): HTTP 200, default `Content-Security-Policy-Report-Only` preserved (`OPT-1D`), JSON-LD `inLanguage: "fr-FR"` (`OPT-3C`).
2. `GET /` (EN via `vega.lang=en` cookie): HTTP 200, `<html lang="en">`, JSON-LD `inLanguage: "en-GB"`, localized English `twitter:title` (`OPT-3C`).
3. `GET /` with `vega.home_priority=favorites`: HTTP 200 cleanly routed (`OPT-2C`).
4. `OPT-3A` real SSR (`data-page-ready="true"`, `<!--$!-->` bailout = `false`) verified on all 6 strategic directory routes:
   - `/power-ranking`: renders `"Kylian Mbappé"` in SSR `<main>`.
   - `/classement-joueurs`: renders `"Kylian Mbappé"` in SSR `<main>`, AND `OPT-1C` confirms `#1` avatar renders `loading="eager"` + `fetchpriority="high"` while secondary rows stay `loading="lazy"`.
   - `/nations`: renders `"France"` + national flags in SSR `<main>`.
   - `/competitions`: renders `"Compétitions"` in SSR `<main>`.
   - `/matchs`: renders `"Paris Saint-Germain"` on today's Paris day in SSR `<main>`.
   - `/archives`: renders `"2025/2026"` in SSR `<main>`.
5. `OPT-3B` `/sitemap.xml`: HTTP 200, contains `/competitions?league=`, `/nations?id=`, `/matchs?id=`, `/clubs?id=`, `/joueurs?id=`.
6. `OPT-1D` `/api/og`: rejects invalid ID with HTTP 400; entity route runs through `fetchCardImageDataUrl` SSRF allowlist.
7. **Headless Chromium (7 scenarios, visually inspected)**:
   - Home FR (`1440x900`): `lang="fr"`, `h1="Vue d’ensemble"`, 6 CSS links, 0 errors.
   - Home EN (`1440x900`): `lang="en"`, `title="Overview — Vega Intelligence"`, `h1="Overview"`, 6 CSS links, 0 errors.
   - Power Ranking (`1440x900`): podium + table rendered, 4 CSS links, 0 errors.
   - Classement Joueurs (`1440x900`): Ballon d'Or podium rendered, 1 `eager+high` LCP image + 2 `lazy` images verified in live DOM, 4 CSS links, 0 errors.
   - Nations (`1440x900`): national flags + table + tabs rendered cleanly, 9 CSS links, 0 errors.
   - Matchs mobile (`390x844`): responsive day strip + fixtures rendered cleanly, 9 CSS links, 0 errors.
   - Archives (`1440x900`): archived match row (`3 – 1`) rendered cleanly, 5 CSS links, 0 errors.

---

## 4. Bugs Caught & Fixed During E2E Verification
- **Server Component hook boundary (`OPT-3A`)**: `next build` caught that `directory-bootstrap.js` imported `catalog-client.js` and `ballon-dor.js` (which import `resources.js` client hooks). Inlined the 1-line pure helpers `servesCupWorkerIndex` and `breakoutEntries` in `directory-bootstrap.js`.
- **Missing `research.css` on `/nations` & mobile CSS rules split (`OPT-1B`)**: Per-route CSS inspection caught that `NationPages.jsx` uses `ResearchUI` (`research.css` added to `nations/page.jsx`), that mobile `@media` rules for `.analysis` and `.player-performance` were split into `match-analysis.css` (restored to their owning sheets), and moved `player-performance.css` directly into lazy-loaded `PlayerDetails.jsx` (0 KB on initial load of every route).
- **Next.js 16 SSR Suspense bailout on static directory routes (`OPT-3A`)**: Real E2E caught that all 6 directory routes initially emitted `<!--$!-->` (`ShellFallback`) because `useSearchParams()` threw during static prerendering and `FootballContext.jsx` waited for `useResource(seasonKey)` on `!loadData`/`pagedMatches` routes. Fixed by adding `export const dynamic = "force-static";` to the 6 routes and resolving `instantEmptySeason` synchronously in `FootballContext.jsx`, eliminating `<!--$!-->` and delivering full `<main data-page-ready="true">` SSR HTML on all 6 routes.

---

## 5. Lot 4 Verification (`OPT-4A`..`OPT-4F`) — 2026-12-06

- **Failure Modes Document**: `docs/audits/2026-12-05/site-optimizations-lot4-failure-modes.md` (`OPT-4A`..`OPT-4F`)
- **Tests**: `tests/site-optimizations-lot4.test.mjs` (6 red-before-code tests → 6/6 PASS)

### 5.1 Automated Tests & Production Bundle Budgets (After Lots 1–4)
| Check / Metric | After Lots 1–3 | After Lots 1–4 | CI Budget / Expected | Status |
|---|---|---|---|---|
| Full non-bun Node test suite (`tests/*.test.mjs` excl. `react-runtime`) | 1,301 / 1,301 | **1,307 / 1,307** (0 fail, 0 skipped, 13.5 s) | All pass | PASS |
| 8 `react-runtime.mjs` tests (`bun`) | NOT EXECUTED | **NOT EXECUTED** (no Linux `bun` binary in sandbox) | CI verification | UNVERIFIED LOCALLY |
| Static pages generated | 166 / 166 | **167 / 167** (incl. dynamic `/manifest.webmanifest`) | All green | PASS |
| Total CSS gz | 127.0 KB | **127.9 KB** | <= 160.0 KB | PASS |
| **Max single CSS chunk gz** (`styles.css` split, `OPT-4E`) | 23.4 KB | **21.1 KB (-2.3 KB gz / -16.0 KB raw in `styles.css`)** | <= 32.0 KB | PASS |
| Max single JS chunk gz | 73.0 KB | **73.1 KB** | <= 110.0 KB | PASS |
| Total JS gz | 1,215.1 KB | **1,215.0 KB** | <= 1,280.0 KB | PASS |

**Per-route CSS (gzipped) after `OPT-4E`**:
- `/power-ranking`, `/classement-joueurs`: **30.4 KB gz** (down from 32.7 KB gz).
- `/archives`: **31.8 KB gz**; `/rapport`: **27.8 KB gz** (`src/reports.css` scoped to `/rapport`).
- `/joueurs`: **38.0 KB gz**; `/clubs`: **41.6 KB gz** (`src/club-profile.css` scoped to `/clubs*`).
- `/matchs`: **64.6 KB gz** (`/* Lineups and events */` moved to `src/match-analysis.css`).

**`details-fr.js` bundle isolation (`OPT-4A`)**:
- `public/i18n/details/fr.json` generated with 100% parity (**2,329 keys**, 136,554 B) and fetched by `details-registry.js` for all languages including `fr`.
- Remaining 12 pure-formatter components migrated from `details-client.js` → `formatters.js`.
- Verified in `.next/server/app/loc/fr/*.html`: `/power-ranking`, `/classement-joueurs`, `/matchs`, `/archives`, `/clubs`, and `/joueurs` load **0 B** of the `details-fr.js` chunk (`3s6b98z4sxb8k.js`, 166.8 KB raw / 47.8 KB gz) on initial render.

### 5.2 Extended E2E Verification (`run-e2e.mjs --build`)
All **22 HTTP/SSR checks** and **9 Chromium browser checks** passed (30 local stand-in API hits, **0 page errors, 0 React hydration errors, 0 console errors, 0 failed same-origin network responses**):
- `OPT-4C` SSR+ISR verified (`status=200`, `readyMain=true`, `bailout=false`) on all **8/8** directory routes, including newly added `/clubs` (contains `"Paris Saint-Germain"`) and `/joueurs` (contains `"Kylian Mbappé"`).
- `OPT-4A` `GET /i18n/details/fr.json` → HTTP 200, 2,329 keys.
- `OPT-4D` `GET /manifest.webmanifest` → HTTP 200, `name="Vega Intelligence"`, `short_name="Vega"` (driven by `src/brand-config.js`); `GET /site.webmanifest` → HTTP `308` → `/manifest.webmanifest` (static `public/site.webmanifest` removed).
- Headless Chromium visually inspected on `clubs-desktop.png` (`1440x900`, `h1="Clubs"`, 9 CSS links, 0 errors) and `joueurs-desktop.png` (`1440x900`, `h1="Joueurs"`, 7 CSS links, 0 errors).

### 5.3 Bugs Caught & Fixed During Lot 4 E2E Verification
- **Split-context helper & subtree propagation (`OPT-4B`)**: Real prerendering of `/loc/fr/joueurs` caught `PlayerDirectory.jsx` passing `useFootballData()` to `playerSelection()` (which reads `f.filters`). A full audit of all 64 migrated files caught and fixed 4 more spots: `PlayerReplacements.jsx` (`playerSelection`), `AccountParts.jsx` + `CompetitionPicker.jsx` (`FollowedCompetitionsPicker`), plus propagating `FootballDataContext.Provider` and `FootballFilterContext.Provider` alongside `FootballContext.Provider` inside `ClubsPage.jsx` (`ClubProfileScope`) and `PlayersPage.jsx`.
- **SSR bootstrap gate on `/clubs` & Suspense shell on `/joueurs` (`OPT-4C`)**: E2E caught `ClubsPage.jsx` gating `useCompactRead` on `preferencesReady` (false on SSR) even when the exact `compact:clubs` resource was already seeded in `ResourceBootstrap` (fixed via `hasBootstrappedDirectory` while preserving preselection behavior on client navigation), and narrowed `PlayerWorkspace.jsx`'s `<Suspense>` around lazy `<PlayerReplacements>` so `<PlayerDirectory>` paints directly inside `<main data-page-ready="true">`.

---

## 6. Artifacts & Logs
- Harness script: `/home/romai/.gemini/antigravity/brain/5fcd7b0e-c53c-41f3-baa4-3885a67ca7b0/scratch/evidence/run-e2e.mjs`
- Raw E2E log: `/home/romai/.gemini/antigravity/brain/5fcd7b0e-c53c-41f3-baa4-3885a67ca7b0/scratch/evidence/e2e-run.log`
- Structured JSON results: `/home/romai/.gemini/antigravity/brain/5fcd7b0e-c53c-41f3-baa4-3885a67ca7b0/scratch/evidence/e2e-results.json`
- Visual screenshots (`screenshots/`):
  - `home-fr-desktop.png` (`1440x900`)
  - `home-en-desktop.png` (`1440x900`)
  - `power-ranking-desktop.png` (`1440x900`)
  - `classement-joueurs-desktop.png` (`1440x900`)
  - `nations-desktop.png` (`1440x900`)
  - `matchs-mobile.png` (`390x844`)
  - `archives-desktop.png` (`1440x900`)
  - `clubs-desktop.png` (`1440x900`)
  - `joueurs-desktop.png` (`1440x900`)
