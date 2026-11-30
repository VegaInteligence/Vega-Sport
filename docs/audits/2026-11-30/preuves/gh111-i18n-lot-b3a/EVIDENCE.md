# Evidence — GH #111 / VI-62 — Lot B3a (Shared Chrome, Countries, Domain Metrics, Static JSON Glossary & Server-Only Legal/Cards)

- **Date**: 2026-11-30
- **Issue**: GitHub `#111` / Linear `VI-62` (`Part of #111`)
- **Branch**: `feat/i18n-lot-b3a-shared-legal-glossary` (base `main` at `c18ec1a0`)
- **Scope**:
  - `src/i18n/countries.js` (`Intl.DisplayNames` + 8-language FIFA/confederation overrides, keeping `competition-selector.js` untouched for `backend/Dockerfile` isolation) and `src/i18n/domain.js` (metric labels/presets & position buckets).
  - 343 new keys across all 8 locales (`fr`, `en`, `es`, `de`, `it`, `nl`, `pt-BR`, `ru`), bringing each catalog to 893 keys at 100% parity (`I18N-2`).
  - Shared chrome, filters, search, onboarding, research UI, 404 mini-game, report page & CSV exports wired to `useI18n()`.
  - 7 static JSON glossary bundles under `public/i18n/glossary/{en,es,de,it,nl,pt,ru}.json` (265 keys × 7 = 1,855 definitions, excluded from `proxy.js` matcher, 0 bytes added to client JS chunks) + `src/i18n/glossary-client.js` & `Hint.jsx` dynamic lookup.
  - Server-only `src/i18n/legal-server.js` (0 client JS bytes) wired into `LegalPage.jsx`, all 3 legal App Router pages (`async generateMetadata` + `getServerLanguage`), `LegalShell.jsx` (with `router.refresh()` on live language switch), and `LegalToc.jsx`, keeping legally binding French prose intact with an explicit localized reference notice (`[data-legal-language-notice]`) when `lang !== "fr"`.
  - Server-only `src/i18n/cards-server.js` (0 client JS bytes) wired into `og-cards.jsx`, `/api/og`, `report-cards.jsx`, and `/api/rapport/image` (`reportTitles` aligned 1-for-1 with `REPORT_TITLES`; `cardCacheHeaders()` restricts `public, s-maxage=3600` strictly to valid explicit `?lang=` requests and uses `private, max-age=300` + `Vary: Cookie` otherwise).

## 1. Setup & Exact Rerun Commands

```bash
# Unit & contract test suite
node --test tests/*.test.mjs

# Production Next.js build & CI gzipped bundle budget verification
cd dashboard
NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build
cd ..
python3 -c '
import gzip
from pathlib import Path
chunks = Path("dashboard/frontend/.next/static/chunks")
css = [len(gzip.compress(p.read_bytes())) for p in sorted(chunks.rglob("*.css"))]
js = [len(gzip.compress(p.read_bytes())) for p in sorted(chunks.rglob("*.js"))]
for label, actual, limit in [
  ("total CSS gz", sum(css), 160 * 1024),
  ("max CSS gz", max(css), 32 * 1024),
  ("total JS gz", sum(js), 1280 * 1024),
  ("max JS gz", max(js), 110 * 1024),
]:
  print(f"{label}: {actual} bytes ({actual/1024:.1f} KiB) / {limit/1024:.1f} KiB")
'

# End-to-end Playwright suite (E1-E8 + X1) against local production build
OUT="docs/audits/2026-11-30/preuves/gh111-i18n-lot-b3a"
mkdir -p "$OUT"
PORT=$(node -e 'const s=require("net").createServer(); s.listen(0,"127.0.0.1",()=>{console.log(s.address().port); s.close();});')
(cd dashboard && NEXT_TELEMETRY_DISABLED=1 node node_modules/next/dist/bin/next start frontend -H 127.0.0.1 -p "$PORT") > "$OUT/server.log" 2>&1 &
PID=$!
trap 'kill "$PID" 2>/dev/null || true; wait "$PID" 2>/dev/null || true' EXIT
for i in $(seq 1 40); do curl -fsS "http://127.0.0.1:$PORT/robots.txt" >/dev/null && break; sleep 0.25; done
PLAYWRIGHT_CORE=/Users/lemonnierhugo/.npm/_npx/31e32ef8478fbf80/node_modules/playwright-core \
  node tests/e2e/i18n.e2e.mjs "http://127.0.0.1:$PORT" "$OUT"
```

## 2. Expected vs Actual Results

| Check | Expected | Actual | Status |
| --- | --- | --- | --- |
| `node --test tests/*.test.mjs` | All tests pass (`0` failures), including `I18N-1a`..`I18N-10`, `glossary.test.mjs`, `bounded-reads.test.mjs`, `legal-field.test.mjs`, `lot1c-ssr-seo.test.mjs` | **1,185 / 1,185 PASS** (`0` failures) | PASS |
| Docker & server-only boundary check | 0 `src/i18n` imports in `backend/Dockerfile`-copied frontend files; `legal-server.js` & `cards-server.js` imported only by server routes/views | Verified 0 Dockerfile violations; 5/5 imports strictly server-side | PASS |
| Next.js production build | Compiles cleanly with Turbopack (22/22 pages) | Compiled in 3.9s, exit code `0` | PASS |
| CI bundle budget: total CSS gz | `<= 160.0 KiB` | `124,903 B` (**`122.0 KiB`**, `38.0 KiB` headroom) | PASS |
| CI bundle budget: max CSS gz | `<= 32.0 KiB` | `18,791 B` (**`18.4 KiB`**, `13.6 KiB` headroom) | PASS |
| CI bundle budget: total JS gz | `<= 1,280.0 KiB` | `1,006,475 B` (**`982.9 KiB`**, **`297.1 KiB` headroom**) | PASS |
| CI bundle budget: max JS gz | `<= 110.0 KiB` | `71,705 B` (**`70.0 KiB`**, `40.0 KiB` headroom) | PASS |
| Playwright `E1`–`E7` (regressions) | IP priority (`AR`→`es`, `FR` cookie beats `RU` IP, `JP`→`en`), all 8 languages switcher, Cyrillic fonts, mobile 393px, Home body & all 8 directories in RU | **16 / 16 PASS** | PASS |
| Playwright `E8-shared-chrome-glossary-legal-ru` | `/joueurs` shared chrome/metrics/positions/research RU; `/power-ranking` `.hint` loads `/i18n/glossary/ru.json` (HTTP `200`) and displays Russian Cyrillic tooltip; `/matchs` localized country labels + Russian GlobalSearch placeholder; `/confidentialite` & `/conditions-generales-de-vente` SSR `<html lang="ru">`, localized `<title>`, `Кратко`, `Содержание`, `[data-legal-language-notice]`, live `ru`→`en` footer switch refreshes server-rendered legal copy (`Privacy`, `In brief`, `Contents`, English notice), 0 overflow | **PASS**: `/joueurs` 5/5 markers (`Выходили на поле`, `Расширенные фильтры`, `Голы`, `Голевые передачи`, `Сохранённые виды`), `0` FR leaks; `/i18n/glossary/ru.json` HTTP `200`, `.hint-bubble` = `«Позиция, на которой игрок провёл больше всего минут.»`; `/matchs` `.calendar-group-meta` = `["Испания", "Италия", "Португалия"]`, placeholder = `«Поиск игрока, клуба, турнира…»`; `/confidentialite` (`Конфиденциальность — Vega Intelligence`) & `/conditions-generales-de-vente` (`Условия продажи — Vega Intelligence`) verified `Кратко`, `Содержание`, Cyrillic notice, live `ru`→`en` switch verified `Privacy`/`In brief`/`Contents`/`English`, `0` overflow | PASS |
| Playwright `X1-zero-page-errors` | `0` uncaught `pageErrors`, `0` unexpected `consoleErrors` | `pageErrors: []`, `consoleErrors: []` (**18 / 18 total Playwright checks PASS**) | PASS |

## 3. Visual Inspection Findings (Local Unstaged Captures)

All 3 desktop (`1365×900`, `vega.lang=ru`) screenshots were inspected directly:

1. `e8-ru-players-full.png` (`/joueurs`): Top nav, filter bar (`Выходили на поле`, `Расширенные фильтры`), segmented tabs (`Показатели`, `Замена`, `Мои списки`), controls (`Рейтинг`, `Балл Vega`, `Сохранённые виды`, `Столбцы`), metric headers (`Голы`, `Голевые передачи`, `Ожидаемые голы · xG`, `Ожидаемые ассисты · xA`), and `PerformanceContext` position subtitles (`Нападающий`, `Атакующий полузащитник`, `Полузащитник`) render in crisp Cyrillic with zero French leakage and zero horizontal overflow.
2. `e8-ru-calendar-countries.png` (`/matchs`): Calendar header, week strip, and competition country labels (`LaLiga · Испания`, `Serie A · Италия`, `Liga Portugal · Португалия`) render cleanly in Russian with zero clipping or overflow.
3. `e8-ru-legal-privacy.png` (`/confidentialite`): Hero (`Конфиденциальность*` in EB Garamond Cyrillic, Russian intro, `Обновлено 24 ноября 2026 г.`, sibling links `Условия использования →` and `Условия продажи →`), provisional notice, 4 `КРАТКО` cards, Russian reference-law banner (`data-legal-language-notice`), and `СОДЕРЖАНИЕ` sticky TOC render cleanly above the legally binding French text.

> Local screenshots (`*.png`), raw `evidence.json`, and `server.log` remain local under `docs/audits/2026-11-30/preuves/gh111-i18n-lot-b3a/` (excluded via `.git/info/exclude`). Only this `EVIDENCE.md` is tracked in git.
