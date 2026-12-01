# Evidence — Issue #111 (VI-62) Lot B2: Directory & Ranking Pages Localization

- **Date**: 2026-11-30
- **Branch**: `feat/i18n-lot-b2-directories`
- **Base commit**: `9afe2c09` (`main` after Lot B1 PR #326)
- **Linear issue**: `VI-62` (`In Progress`, `Part of #111`)

## 1. Setup & Scope Verified

- Next.js production build (`NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net`) served locally via `next start` on an ephemeral `127.0.0.1` port (`52523`).
- Scope covered in Lot B2:
  - 301 keys added across all 8 locale catalogs (`fr`, `en`, `es`, `de`, `it`, `nl`, `pt` Brazilian `pt-BR`, `ru`) covering `ui.*`, `ranking.*` (including 7 `ranking.position.*` role labels), `ballonDor.*`, `calendar.*`, `competitions.*`, `clubs.*`, `players.*`, `nations.*`, and `archives.*`, with 100% key/placeholder parity and 0 unused keys.
  - Server-side `src/i18n/server.js` (`getServerLanguage()`, `localizedPageMetadata()`), 8-language `DIRECTORY_TITLES` in `src/server/seo.js` (keeping `entityMetadata()` synchronous), and async `generateMetadata()` wired across all 8 directory & ranking `app/*/page.jsx` routes while preserving exact canonical URLs.
  - Locale-aware `src/services/calendar-week.js` (`dayTitle`, `dayInSentence`, `shortWeekday`, `weekTitle`) with `[\u00a0\u2009\u202f]` -> `" "` Unicode whitespace normalization to prevent Node/Chromium ICU hydration `#418` mismatches, locked by `I18N-8` in `tests/i18n-core.test.mjs`.
  - Shared directory UI controls (`UI.jsx`, `CompetitionPicker.jsx`, `SeasonSelect.jsx`) and all 8 directory & ranking views/components (`PowerRankingPage`, `PlayerRankingPage`, `MatchesPage`, `CalendarPage`, `UpcomingMatches`, `CompetitionsPage`, `CompetitionEdition`, `CompetitionStandings`, `ClubsPage`, `PlayersPage`, `PlayerWorkspace`, `PlayerDirectory`, `PlayerSearchResults`, `NationsPage`, `NationPages`, `ArchivesPage`, `ArchiveAttribution`, `Archive`), with explicit `<Term label>` / `hint` preservation for glossary tooltips.
  - Inline-Babel unit test stubs updated across 9 test files (`archive-navigation`, `audit-profile-wiring`, `competition-render`, `competition-standings-notice`, `match-standings-served`, `media-assets`, `preference-render-ballon`, `standings-clubs-render`, `upcoming-identity-render`) and `E7-directories-and-rankings-localized` added to `tests/e2e/i18n.e2e.mjs`.

## 2. Exact Rerun Commands

```bash
# 1. Unit & component tests (from worktree root)
node --test tests/*.test.mjs

# 2. Production Next.js build + CI gzipped bundle budget check
cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build && cd ..
node -e '
const fs=require("fs"), path=require("path"), zlib=require("zlib");
const dir=path.join(process.cwd(),"dashboard/frontend/.next/static/chunks");
const walk=(d)=>fs.readdirSync(d,{withFileTypes:true}).flatMap((e)=>{const p=path.join(d,e.name);return e.isDirectory()?walk(p):[p];});
let cssT=0,cssM=0,jsT=0,jsM=0;
for (const f of walk(dir)) {
  const gz=zlib.gzipSync(fs.readFileSync(f)).length;
  if (f.endsWith(".css")) { cssT+=gz; cssM=Math.max(cssM,gz); }
  if (f.endsWith(".js")) { jsT+=gz; jsM=Math.max(jsM,gz); }
}
console.log({ cssKiB: +(cssT/1024).toFixed(1), cssMaxKiB: +(cssM/1024).toFixed(1), jsKiB: +(jsT/1024).toFixed(1), jsMaxKiB: +(jsM/1024).toFixed(1), jsHeadroomKiB: +((1280*1024-jsT)/1024).toFixed(1) });
'

# 3. Playwright E2E against production `next start`
PORT=$(node -e 'const s=require("net").createServer(); s.listen(0,"127.0.0.1",()=>{console.log(s.address().port); s.close();});')
(cd dashboard && NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net node node_modules/next/dist/bin/next start frontend -H 127.0.0.1 -p "$PORT") &
PID=$!
trap 'kill "$PID" 2>/dev/null || true' EXIT
PLAYWRIGHT_CORE=/Users/lemonnierhugo/.npm/_npx/31e32ef8478fbf80/node_modules/playwright-core \
  node tests/e2e/i18n.e2e.mjs "http://127.0.0.1:$PORT" "docs/audits/2026-11-30/preuves/gh111-i18n-lot-b2"
```

## 3. Expected vs Actual Results

### A. Unit & Component Suite (`node --test tests/*.test.mjs`)

| Check | Expected | Actual | Status |
| --- | --- | --- | --- |
| Full Node test suite | 0 failures | **1,183 passed / 0 failed** (9.2s) | PASS |
| `tests/i18n-core.test.mjs` (`I18N-1a`..`I18N-8`) | All pass (key parity across 8 locales, ordinals, ICU whitespace, calendar-week formatting) | **9/9 passed** | PASS |
| Directory & ranking render tests (`archive-navigation`, `audit-profile-wiring`, `competition-render`, `competition-standings-notice`, `match-standings-served`, `media-assets`, `preference-render-ballon`, `standings-clubs-render`, `upcoming-identity-render`) | All pass | **All passed** | PASS |

### B. Next.js Production Build & CI Gzipped Bundle Budgets

| Metric | CI Budget Limit | Baseline (Lot B1) | Lot B2 Actual | Delta | Status |
| --- | --- | --- | --- | --- | --- |
| Total CSS (gzip) | <= 160.0 KiB | 122.5 KiB | **122.5 KiB** | 0.0 KiB | PASS |
| Max single CSS chunk (gzip) | <= 32.0 KiB | 18.5 KiB | **18.5 KiB** | 0.0 KiB | PASS |
| Max single JS chunk (gzip) | <= 110.0 KiB | 70.3 KiB | **70.3 KiB** | 0.0 KiB | PASS |
| Total JS chunks (gzip) | <= 1,280.0 KiB | 999.6 KiB | **1,025.4 KiB** | +25.8 KiB (**254.6 KiB** headroom) | PASS |

### C. Playwright E2E (`tests/e2e/i18n.e2e.mjs` — 17/17 PASS)

Full machine-readable output: [`evidence.json`](./evidence.json) (local artifact).

| Check ID | Expected | Actual | Status |
| --- | --- | --- | --- |
| `E1-AR-es`..`E6-home-body-localized` | All 15 prior i18n checks green | **15/15 passed** | PASS |
| `E7-directories-and-rankings-localized` | All 8 routes in RU (`vega.lang=ru`) with localized SSR `<title>`, >=2 RU markers, 0 French chrome leaks, 0 horizontal overflow | **8/8 routes passed** (details below) | PASS |
| `X1-zero-page-errors` | `pageErrors: []`, `consoleErrors: []` | `pageErrors: []`, `consoleErrors: []` | PASS |

Per-route `E7` breakdown (`1365×900`, cookie `vega.lang=ru`):

| Route | SSR `<title>` | Matched RU Markers | Leaked FR | Overflow |
| --- | --- | --- | --- | --- |
| `/power-ranking` | `Рейтинг силы — Vega Intelligence` | `Рейтинг игроков`, `Игроки`, `Клубы`, `Центрфорвард` | `0` | `false` (`1365/1365`) |
| `/classement-joueurs` | `Гонка за Золотой мяч — Vega Intelligence` | `Золотой мяч`, `Места с 4-го по 30-е`, `Как строится рейтинг` | `0` | `false` (`1365/1365`) |
| `/matchs` | `Календарь — Vega Intelligence` | `Календарь`, `Мои матчи`, `время Парижа` | `0` | `false` (`1365/1365`) |
| `/competitions` | `Турниры — Vega Intelligence` | `Таблица`, `Матчи` | `0` | `false` (`1365/1365`) |
| `/clubs` | `Клубы — Vega Intelligence` | `Клубы`, `Обзор`, `Мои клубы`, `Все страны` | `0` | `false` (`1365/1365`) |
| `/joueurs` | `Игроки — Vega Intelligence` | `Игроки`, `Показатели`, `Замена`, `Всего`, `За 90 мин.` | `0` | `false` (`1365/1365`) |
| `/nations` | `Сборные — Vega Intelligence` | `Сборные`, `В рейтинге сезона`, `Все сборные`, `Динамика` | `0` | `false` (`1365/1365`) |
| `/archives` | `Архив — Vega Intelligence` | `Архив`, `Ограничения покрытия` | `0` | `false` (`1365/1365`) |

## 4. Visual Inspection & Screenshots

- `e7-ru-power-ranking.png` — Inspected visually: 100% localized Cyrillic UI (`Рейтинг силы`, `Игроки`, `Клубы`, `Все позиции`, `21 740 игроков в рейтинге · предварительные места помечены с причиной`, `Место`, `Игрок`, `Позиция`, `Клуб`, `Баллы`), Russian singular role labels (`Центрфорвард`, `Вингер / атакующий полузащитник`, `Опорный полузащитник`, `Центральный полузащитник`, `Центральный защитник`), Russian decimal comma scores (`96,8`, `94,8`, `93,0`), zero overflow, zero clipping.
- `e7-ru-calendar.png` — Inspected visually: localized header (`Календарь`, `Топ-7 Европы + УЕФА`), 7-day Russian strip (`Сегодня 30 · 5 матчей`, `вт 1 · 1 матч`, …, `вс 6 · 25 матчей`), localized week range (`30 нояб. – 6 дек. 2026 г.`), `Мои матчи`, day header (`Сегодня 30 ноября · 5 матчей · 3 в эфире · время Парижа`), and live pills (`• В эфире`). Zero overflow.
- `e7-ru-players.png` — Inspected visually: localized heading & tabs (`Игроки`, `Показатели`, `Замена`, `Мои списки`), filter/basis/form pills (`Рейтинг`, `Балл Vega`, `Всего`, `За матч`, `За 90 мин.`, `Форма`, `Все`, `На подъёме`, `На спаде`, `Рост минут`, `Столбцы`), and localized core columns (`Игрок`, `Балл Vega`, `Матчи`, `Ср. мин.`, `Оценка Vega`). Zero overflow.

## 5. Defects Caught During Visual Inspection & Lot B3 Follow-Up Scope

- **Fixed in Lot B2**:
  1. Initial visual inspection of `e7-ru-power-ranking.png` showed French API `ROLE_LABEL` strings (`Avant-centre`, `Défenseur central`, etc.) inside the Russian table — fixed by adding `ranking.position.*` across all 8 locales and `positionLabelFor()` in `PowerRankingPage.jsx` and `PlayerRankingPage.jsx`.
  2. Initial `e7-ru-calendar.png` and `e7-ru-players.png` captured loading skeletons — fixed by adding loaded-state `readySelector` waits in `E7` and re-verifying all 3 screenshots.
- **Explicitly deferred to Lot B3 (`Fixes #111`)** (observed in screenshots + planned roadmap):
  - Shared toolbar/metric/context helpers still in French: `FilterBar.jsx` (`Joueurs entrés en jeu`, `Filtres avancés`), `ResearchUI.jsx` (`Recherches`), `SCOUT_METRICS` column names (`Buts`, `Passes décisives`, `xG`, `xA`), `PerformanceContext.jsx` position buckets (`Attaquant`, `Milieu`, `Défenseur`), and country labels via `competitionCountry()`.
  - Detail views (`MatchDetail`, `PlayerSeasonProfile`/`PlayerScoutOverview`, `ClubScoutProfile`/`ClubScoutUI`, `NationProfile`), glossary (`glossary.js` + `Hint.jsx`), server-only legal pages (`/confidentialite`, `/conditions-utilisation`, `/conditions-generales-de-vente`), OG/report card copy, and CSV exports.
