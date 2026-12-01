# Evidence — Issue #111 (VI-62) Lot B1: Home / Overview Localization & Cyrillic Satori OG Fonts

- **Date**: 2026-11-30
- **Branch**: `feat/i18n-lot-b1-home-og`
- **Base commit**: `8f3d7382` (`main` after Lot A PR #325)
- **Linear issue**: `VI-62` (`In Progress`, `Part of #111`)

## 1. Setup & Scope Verified

- Next.js production build (`NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net`) served locally via `next start` on an ephemeral `127.0.0.1` port (`51532`).
- Scope covered in Lot B1:
  - 160 `common.*` and `home.*` keys added across all 8 locale catalogs (`fr`, `en`, `es`, `de`, `it`, `nl`, `pt` Brazilian `pt-BR`, `ru`) with 100% key and placeholder parity and 0 unused keys.
  - Localized Home/Overview components (`OverviewPage.jsx`, `HomeCommon.jsx`, `HomeMatchday.jsx`, `HomePlayers.jsx`, `HomeSeason.jsx`, `HomeSettings.jsx`, `HomePreferences.jsx`) and localized SSR `<title>` metadata in `app/page.jsx`.
  - Locale-aware `formatOrdinal(value, lang)`, `pluralKey(base, count)` in `src/i18n/engine.js`, and `weekPeriodLabel(period, lang)` in `src/services/home-insights.js` with Unicode whitespace normalization (`[\u00a0\u2009\u202f]` -> `" "`) to prevent Node/Chromium ICU hydration `#418` mismatches on `en-GB` and `pt-BR`.
  - Cyrillic Satori WOFF fonts (`inter-cyrillic-400-normal`, `inter-cyrillic-700-normal`) wired into `/api/og` and `/api/rapport/image`.
  - Test harness helpers (`defaultI18nContext`, `defaultI18nStub`) in `tests/support/render-component.mjs` and `I18N-7` regression test in `tests/i18n-core.test.mjs`.

## 2. Exact Rerun Commands

```bash
# 1. Unit & component tests (from worktree root)
node --test tests/*.test.mjs

# 2. Production Next.js build + CI gzipped bundle budget check
cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build && cd ..

# 3. Playwright E2E against production `next start`
PORT=$(node -e 'const s=require("net").createServer(); s.listen(0,"127.0.0.1",()=>{console.log(s.address().port); s.close();});')
(cd dashboard && NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net node node_modules/next/dist/bin/next start frontend -H 127.0.0.1 -p "$PORT") &
PID=$!
trap 'kill "$PID" 2>/dev/null || true' EXIT
PLAYWRIGHT_CORE=/Users/lemonnierhugo/.npm/_npx/31e32ef8478fbf80/node_modules/playwright-core \
  node tests/e2e/i18n.e2e.mjs "http://127.0.0.1:$PORT" "docs/audits/2026-11-30/preuves/gh111-i18n-lot-b1"
```

## 3. Expected vs Actual Results

### A. Unit & Component Suite (`node --test tests/*.test.mjs`)

| Check | Expected | Actual | Status |
| --- | --- | --- | --- |
| Full Node test suite | 0 failures | **1,182 passed / 0 failed** (10.4s) | PASS |
| `tests/i18n-core.test.mjs` (`I18N-1a`..`I18N-7`) | All pass (key parity, ordinals, ICU whitespace, Cyrillic Satori fonts) | **8/8 passed** | PASS |
| Home render/behavior tests (`home-match-rank`, `home-players-render`, `home-ticker`, `overview-featured-render`, `site-speed-max`) | All pass | **All passed** | PASS |

### B. Next.js Production Build & CI Gzipped Bundle Budgets

| Metric | CI Budget Limit | Baseline (Lot A) | Lot B1 Actual | Delta | Status |
| --- | --- | --- | --- | --- | --- |
| Total CSS (gzip) | <= 160.0 KiB | 122.0 KiB | **122.5 KiB** | +0.5 KiB | PASS |
| Max single CSS chunk (gzip) | <= 32.0 KiB | 18.4 KiB | **18.5 KiB** | +0.1 KiB | PASS |
| Max single JS chunk (gzip) | <= 110.0 KiB | 70.0 KiB | **70.3 KiB** | +0.3 KiB | PASS |
| Total JS chunks (gzip) | <= 1,280.0 KiB | 974.6 KiB | **999.6 KiB** | +25.0 KiB (280.4 KiB headroom) | PASS |

### C. Playwright E2E (`tests/e2e/i18n.e2e.mjs` — 16/16 PASS)

Full machine-readable output: [`evidence.json`](./evidence.json).

| Check ID | Expected | Actual | Status |
| --- | --- | --- | --- |
| `E1-AR-es` | `x-vercel-ip-country: AR` -> `es` shell + cookie `es`, no overflow | `lang=es`, `cookie=es`, `overflow=false` | PASS |
| `E2-FR-cookie-beats-RU-IP` | Cookie `vega.lang=fr` beats `RU` IP + `Accept-Language: ru` | `lang=fr`, `cookie=fr` | PASS |
| `E2b-localStorage-restores-expired-cookie` | Expired cookie restored from `localStorage` `fr` over `RU` IP | `lang=fr`, `cookie=fr` | PASS |
| `E3-JP-en-fallback` | Unmapped `JP` IP -> `en` fallback + cookie `en`, zero hydration error | `lang=en`, `cookie=en` | PASS |
| `E4a-all-8-options-present` | All 8 native language options in exact order | 8/8 options matched (`Français`..`Русский`) | PASS |
| `E4-switch-{en,es,de,it,nl,pt,ru}` | Live switch updates `<html lang>`, nav, footer, cookie, 0 overflow | 7/7 passed | PASS |
| `E4-reload-ru-and-cyrillic-font` | Reload preserves `ru` + serves `/fonts/inter-cyrillic.woff2` & `eb-garamond-cyrillic.woff2` (200) | `lang=ru`, `hasInter=true`, both WOFF2 HTTP 200 | PASS |
| `E5-mobile-touch-and-overflow` | Mobile `393×852` >= 44px touch targets, `pt` & `ru` tabbar, popover in bounds, 0 overflow | `triggerH=44`, `optionH=44`, `popoverBox={x:85,w:224,right:309}`, `overflow=false` | PASS |
| `E6-home-body-localized` | EN & RU desktop + RU mobile `393×852` render translated Home cards, 0 French leakage, 0 overflow | EN (`Overview — Vega Intelligence`, 5 markers, 0 leaks), RU desktop (5 markers, 0 leaks, `overflow=false`), RU mobile (`Обзор — Vega Intelligence`, 5 markers, 0 leaks, `overflow=false`) | PASS |
| `X1-zero-page-errors` | `pageErrors: []`, `consoleErrors: []` | `pageErrors: []`, `consoleErrors: []` | PASS |

## 4. Visual Inspection & Screenshots

- [`e6-ru-home-desktop.png`](./e6-ru-home-desktop.png) — Inspected visually: crisp Inter Cyrillic typography across navbar, toolbar (`Последняя игровая неделя 23–29 нояб. 2026 г.`, `Топ-7 Европы + УЕФА`), ticker (`ЗАВЕРШЁН`, `ПН, 30 НОЯБ.`, `В ЭФИРЕ`), Match of the Week (`МАТЧ НЕДЕЛИ`, `НАКОПЛЕННЫЙ XG`, `КАРТА УДАРОВ`, stat bars, `Полный разбор матча`), Player of the Week (`ИГРОК НЕДЕЛИ`, stats, recent matches, season summary), and Number of the Week (`ЦИФРА НЕДЕЛИ`). Zero clipping, zero overflow, zero untranslated French copy.
- [`e6-ru-home-mobile-393.png`](./e6-ru-home-mobile-393.png) — Inspected visually at `393×852`: clean Russian toolbar, ticker, folded Match of the Week card (`Подробности матча`), and localized mobile tabbar (`Главная`) with zero horizontal overflow.
- Additional shell screenshots saved alongside evidence: [`e1-ar-es-desktop.png`](./e1-ar-es-desktop.png), [`e2-fr-cookie-in-ru-desktop.png`](./e2-fr-cookie-in-ru-desktop.png), [`e3-jp-en-desktop.png`](./e3-jp-en-desktop.png), [`e4-ru-footer-open-desktop.png`](./e4-ru-footer-open-desktop.png), [`e5-ru-mobile-393.png`](./e5-ru-mobile-393.png).

## 5. Notable Defect Caught & Fixed During Verification

- During initial `E3` (`x-vercel-ip-country: JP` -> `en-GB`) Playwright verification, Node.js (ICU / CLDR 47) emitted thin spaces (`\u2009`) around `–` in `Intl.DateTimeFormat("en-GB" | "pt-BR").formatRange()` while Chromium emitted ASCII spaces (` `), causing React hydration error `#418`. Normalizing `[\u00a0\u2009\u202f]` to `" "` in `weekPeriodLabel()` eliminated `#418` completely and is now locked in by `I18N-7`.
