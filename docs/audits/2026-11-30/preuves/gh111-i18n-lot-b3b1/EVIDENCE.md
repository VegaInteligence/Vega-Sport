# E2E Evidence — Issue #111 (`VI-62`) Lot B3b-1: Detail i18n Engine, SSR Entity SEO, Match Detail & Competition Sub-Views

## 1. Scope & Setup

- **Branch**: `feat/i18n-lot-b3b1-match-cups-seo` (branched from `main` `abe8bcd7`)
- **Worktree**: `/Users/lemonnierhugo/Agents/worktrees/vega-i18n-b3b1`
- **Deliverables verified**:
  - Zero-bloat detail i18n engine (`dashboard/frontend/src/i18n/details-fr.js`, `details-server.js`, `details-client.js`, and 7 static JSON dictionaries under `dashboard/frontend/public/i18n/details/{en,es,de,it,nl,pt,ru}.json` — **673 keys**, 0 client JS bytes for non-FR locales, wired into `app/layout.jsx`, `I18nProvider.jsx`, and `next.config.mjs`).
  - SSR Entity SEO (`dashboard/frontend/src/server/seo.js`) localized across all 8 languages (`SEO_COPY`, `openGraph.locale`, `&lang=` on non-FR `/api/og` URLs).
  - Match Detail (21 components), Competition/Cup/Nation sub-views, Charts, Shared Controls, and 8 Skeletons (26 components), including locale-aware date/clock/ordinal formatting (`formatShortDate`, `formatClock`, `formatLocalizedDate`, `formatOrdinal`).
- **Build & runtime environment**:
  - `NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net`
  - Next.js `16.4.6` (Turbopack), `bun run build` (**0 warnings**), served locally on `http://127.0.0.1:3194` via `next start frontend -p 3194`.

## 2. Exact Rerun Commands

```bash
# 1. Unit & i18n integrity tests (including I18N-11 parity & static key scan, lot1c-ssr-seo)
node --test tests/*.test.mjs

# 2. Production build & gzipped bundle budget verification
cd dashboard
NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build

# 3. Playwright E2E suite (E1–E9 + X1) against production server
PORT=3194
NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net \
  node node_modules/next/dist/bin/next start frontend -p "$PORT" &
SRV_PID=$!
trap 'kill $SRV_PID 2>/dev/null || true' EXIT
cd ..
PLAYWRIGHT_CORE=<path-to-playwright-core> \
  node tests/e2e/i18n.e2e.mjs "http://127.0.0.1:$PORT" docs/audits/2026-11-30/preuves/gh111-i18n-lot-b3b1
```

## 3. Automated Checks — Expected vs Actual

| Check | Expected | Actual | Status |
| --- | --- | --- | --- |
| `node --test tests/*.test.mjs` | 0 failures (incl. `I18N-11` & `lot1c-ssr-seo`) | **1,186 / 1,186 PASS** (`0` fail, `9.13s`) | PASS |
| `bun run build` (Next.js 16.4.6 Turbopack) | Clean build, 0 warnings | Compiled in `1137ms`, **0 warnings** | PASS |
| CI Bundle Budget — Total gzipped CSS | `<= 160 KiB` | **122.51 KiB** | PASS |
| CI Bundle Budget — Max single CSS chunk | `<= 32 KiB` | **18.49 KiB** | PASS |
| CI Bundle Budget — Total gzipped JS | `<= 1,280 KiB` (re-plan `> 1,100 KiB`) | **1,016.45 KiB** | PASS |
| CI Bundle Budget — Max single JS chunk | `<= 110 KiB` | **70.45 KiB** | PASS |
| Playwright `E1`–`E8` (IP/cookie priority, 8-lang switch, Cyrillic font, mobile 393px, home, 8 directories, glossary JSON, legal live switch) | All PASS | **17 / 17 PASS** | PASS |
| Playwright `E9-match-and-competition-details-ru` | Finished match detail (`/matchs?id=m_36394c`) + `/competitions` in RU, `og:locale=ru_RU`, zero FR leaks (incl. dates), zero overflow | **PASS** — matched `["Обзор","Статистика","Составы","Удары","Таблица","Анализ","Превью","Лучшие оценки","Карта ударов","Ход матча по минутам","Ожидаемые голы"]` + `["Ближайшие матчи","Последние результаты","Уровень чемпионата","Таблица","Матчи","Прогноз","Игрок сезона","Сборная тура"]`, `leakedFr: []`, `seoCheck.hasOgLocaleRu: true`, `overflow: false` | PASS |
| Playwright `X1-zero-page-errors` | `0` pageErrors, `0` consoleErrors | **`0` pageErrors, `0` consoleErrors** (`19/19 PASS`) | PASS |

## 4. Visual Inspection Summary (Screenshots Verified Locally, Not Committed)

- **`e9-ru-match-detail.png`** (`1365×900`, finished UEFA Champions League match `Paris Saint-Germain FC 2–2 AS Roma`):
  - Verified Russian navigation, breadcrumb (`← Обзор`), round (`5-й тур`), actions (`Отчёт о матче`, `Избранное`), matchday strip (`Т5 · 25 НОЯБ.`), status + localized Russian date (`Завершён · 25 нояб. 2026 г. · 21:00`), home/away labels (`Дома`, `В гостях`), 5-KPI bar, 6 match tabs (`Обзор`, `Составы`, `Статистика`, `Анализ`, `Таблица`, `Превью`), leader cards (`ЛУЧШАЯ ОЦЕНКА МАТЧА`, `САМЫЙ АКТИВНЫЙ`, `САМЫЙ НАДЁЖНЫЙ`), and match flow chart (`Ход матча по минутам`, `Вероятность победы`, `Накопленный xG`, `Доминирование`).
  - First run caught a `30 nov. 2026` French date leak from `format.js`'s `date()`; replaced across all 7 affected components with `formatShortDate(..., locale)` and re-verified (`25 нояб. 2026 г.`).
- **`e9-ru-competition-detail.png`** (`1365×900`, `/competitions` Ligue 1):
  - Verified Russian tabs (`Таблица`, `Матчи`, `Прогноз`, `Игроки`), standings headers, `Уровень чемпионата` (`87 из 100 · рейтинг 1 677 · 5-е из 113 лиг`, localized neighbour country `Испания`), `Ближайшие матчи` (`Показать все`, `Время по Парижу`, `4 дек. 2026 г. · 20:45`), and `Последние результаты` (`29 нояб. 2026 г.`).
  - Zero French leaks, zero horizontal overflow.
