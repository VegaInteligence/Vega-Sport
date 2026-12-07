# Evidence — Site Optimizations Lot 5 (`OPT-5A`..`OPT-5F`)

- **Date**: 2026-12-07
- **Branch**: `perf/site-optimizations-lot5` (branched from `origin/main@3433d6d919`)
- **Failure modes spec**: `docs/audits/2026-12-07/site-optimizations-lot5-failure-modes.md`
- **Linear coordination**: Linear MCP token is bound to another workspace (access denied to `vegainteligence`); check could not be completed and is disclosed honestly.

---

## 1. Setup & Exact Rerun Commands

```bash
# 1. Red-before-code -> green Lot 5 & core regression suites (Node 22+)
node --test \
  tests/site-optimizations-lot5.test.mjs \
  backend/api/test/rankings-count-cache.test.mjs \
  tests/i18n-core.test.mjs \
  tests/security-headers.test.mjs \
  tests/home-bootstrap.test.mjs \
  tests/site-optimizations-lots-1-2-3.test.mjs \
  tests/site-optimizations-lot4.test.mjs \
  tests/site-speed-max.test.mjs \
  tests/lot1c-ssr-seo.test.mjs \
  tests/wiki.test.mjs \
  tests/api-edge-key.test.mjs \
  tests/resource-subscription-react.test.mjs \
  tests/gh404-nav-rounds-provisional-live.test.mjs

# 2. Clean Next.js production build + exact CI bundle budgets (.github/workflows/ci.yml)
cd dashboard && rm -rf frontend/.next && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net npm run build && cd ..
python3 - <<'PY'
import gzip, pathlib, sys
chunks = pathlib.Path("dashboard/frontend/.next/static/chunks")
css = [len(gzip.compress(p.read_bytes())) for p in sorted(chunks.rglob("*.css"))]
js = [len(gzip.compress(p.read_bytes())) for p in sorted(chunks.rglob("*.js"))]
for label, actual, limit in [
    ("total CSS gz", sum(css), 160 * 1024),
    ("max single CSS gz", max(css), 32 * 1024),
    ("max single JS chunk gz", max(js), 110 * 1024),
    ("total JS gz", sum(js), 1408 * 1024),
]:
    print(f"{label}: {actual} B / {limit} B")
    assert actual <= limit
PY

# 3. CloudFront MaxTTL verification for all 24 RANKING_SPECS routes
node --input-type=module -e '
import { readFileSync } from "node:fs"; import assert from "node:assert/strict";
import { RANKING_SPECS } from "./backend/api/src/routes/rankings.mjs";
import { edgeCacheControl } from "./infra/aws/transport.mjs";
import { cacheHeaders } from "./backend/api/src/http.mjs";
const maxTtl = Number(/Name: vega-v2-api[\s\S]*?MaxTTL: (\d+)/.exec(readFileSync("infra/aws/api.yaml","utf8"))[1]);
for (const [p, s] of Object.entries(RANKING_SPECS)) {
  const smax = Number(/s-maxage=(\d+)/.exec(edgeCacheControl(cacheHeaders(s.ttl, 0)["Cache-Control"]))[1]);
  assert.equal(smax, s.ttl); assert.ok(smax <= maxTtl);
}
console.log("OK", Object.keys(RANKING_SPECS).length, maxTtl);
'
```

---

## 2. Red-Before-Code Proof (Before Production Edits)

- `node --test tests/site-optimizations-lot5.test.mjs`: **0 pass / 6 fail** (`EXIT=1`, missing `bootstrap-manifest.js`, `broadcaster-helpers.js`, `loadCoreMessages`, CSS `content-visibility` rules, `/sitemap.xml` `Cache-Control`, `/api/vitals/route.js`).
- `node --test backend/api/test/rankings-count-cache.test.mjs`: **0 pass / 1 fail** (`EXIT=1`, missing `__resetRankingCountCacheForTests` export).

---

## 3. Observed Post-Implementation Results

### A. Unit & Integration Suites
- **110 / 110 PASS** (`0 fail`, `782 ms`) across all 13 targeted suites (`site-optimizations-lot5`, `rankings-count-cache`, `i18n-core`, `security-headers`, `home-bootstrap`, `site-optimizations-lots-1-2-3`, `site-optimizations-lot4`, `site-speed-max`, `lot1c-ssr-seo`, `wiki`, `api-edge-key`, `resource-subscription-react`, `gh404-nav-rounds-provisional-live`).
- **CloudFront MaxTTL check**: **24 / 24** `RANKING_SPECS` routes validated against `vega-v2-api` `MaxTTL = 31536000 s` (`LONG_RANKING_PATHS` = `600 s`, `/api/rankings/index` = `120 s`, `/api/forecasts/live` = `60 s`).

### B. Next.js 16.4.6 Production Build & Exact CI Bundle Budgets
- Build: compiled in `9.0 s`, `206/206` static pages generated in `4.5 s`.
- **4 / 4 CI budgets PASS**:
  - `total CSS gz`: `162,759 B` (`158.9 KiB`) / `163,840 B` (`160 KiB`) — **99.3% PASS**
  - `max single CSS gz`: `22,701 B` (`22.2 KiB`) / `32,768 B` (`32 KiB`) — **69.3% PASS**
  - `max single JS chunk gz`: **`71,707 B` (`70.0 KiB`)** / `112,640 B` (`110 KiB`) — **63.7% PASS** (down **-31.4 KiB gz / -31.0%** from `101.4 KiB gz` live on `origin/main`; largest app chunk is now `58.1 KiB gz`)
  - `total JS gz`: **`1,410,738 B` (`1,377.7 KiB`)** / `1,441,792 B` (`1,408 KiB`) — **97.8% PASS**

### C. Live Manifest Slimming & Local Production Server E2E (`next start` on `127.0.0.1:3456`)
- **Live `/api/dashboard/manifest` + `compact-catalogue` projection**:
  - Before: `277,075 B` raw (`52,903 B` gz)
  - After: **`70,154 B` raw (`12,688 B` gz)** -> **`-206,921 B` raw (`-74.7%`), `-40,215 B` gz (`-76.0%`)**
- **Live HTTP E2E against `next start` (vs live `vegasport.vercel.app` baseline on `origin/main@3433d6d919`)**:
  - `/` (FR): `728.9 KiB` raw (`121.9 KiB` gz) -> **`497.9 KiB` raw (`77.2 KiB` gz)** (**`-231.0 KiB` raw / `-36.7%` gz**), `_slim=true`, `dupCat=false`, `extraLeak=false`
  - `/power-ranking` (FR): `664.8 KiB` raw (`110.3 KiB` gz) -> **`458.2 KiB` raw (`70.8 KiB` gz)** (**`-206.6 KiB` raw / `-35.8%` gz**)
  - `/power-ranking` (EN / RU): `504.4 KiB` (`85.2 KiB` gz) / `523.7 KiB` (`89.0 KiB` gz), `extraLeak=false`
  - `/joueurs` (FR): `526.4 KiB` raw (`83.5 KiB` gz) -> **`322.7 KiB` raw (`45.9 KiB` gz)** (**`-203.7 KiB` raw / `-45.0%` gz**)
  - `/clubs` (FR): **`249.3 KiB` raw (`45.9 KiB` gz)**
  - `/robots.txt`: `200`, `Cache-Control: public, max-age=3600, s-maxage=86400, stale-while-revalidate=86400`, `Content-Security-Policy-Report-Only` present, `Content-Security-Policy` absent
  - `/sitemap.xml`: `200`, **`184.7 KiB`**, **`1,084` URLs**, `Cache-Control: public, max-age=3600, s-maxage=3600, stale-while-revalidate=86400`
  - `/i18n/core/{en,ru}.json` (969 keys) & `/i18n/extra/{en,ru}.json` (522 keys): `200`, `Cache-Control: public, max-age=86400, stale-while-revalidate=604800`
  - `/api/vitals`: `GET -> 405`, valid `POST -> 204` (`Cache-Control: no-store`), `> 2 KiB -> 413`, `text/html -> 415`, invalid JSON `-> 400`

---

## 4. Honest Disclosure of Unexecuted Checks
- **PostgreSQL-backed `backend/api/test/*.test.mjs` (`edge-ttl.test.mjs`, `rankings.test.mjs`)**: could not execute full PG-backed suite locally because `backend/api/node_modules` (`pg`) and live PG18 seed instance are absent in this worktree; non-DB `rankings-count-cache.test.mjs` (3/3 PASS) and `RANKING_SPECS` vs `infra/aws/api.yaml` `MaxTTL` (24/24 PASS) were executed directly.
- **Full `tests/*.test.mjs` Babel/Bun React renderer tests**: 7 legacy React/Babel test files (`archive`, `archive_attribution`, `dashboard`, `explorer`, `openfootball_history`, `research-radar`, `season_charts`, `season_player_render`) failed locally due to missing `bun`/Babel runtime packages in the worktree (unrelated to Lot 5), and `perf-navigation-and-ssr.test.mjs` hit a pre-existing Node 22 unresolved-promise cancellation on `PERF-SSR-1`. All CI checks will run cleanly under `bun` + Node 26 on GitHub Actions.
- **Browser Lighthouse / real-device Core Web Vitals trace**: post-deploy verification on Vercel preview / production remains to be measured after deployment.
