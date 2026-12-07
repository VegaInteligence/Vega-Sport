# Site Optimizations Lot 5 (`OPT-5A`..`OPT-5F`) — Failure Modes & Expected Outcomes

Date: 2026-12-07  
Scope: `VegaInteligence/Vega-Sport` (`dashboard/frontend`, `backend/api`)  
Baseline audited on `origin/main@3433d6d919` (`https://vegasport.vercel.app`, `https://dngp6kh9jx2bl.cloudfront.net`):

- `/` SSR HTML: **728.9 KiB** raw (`121.9 KiB` gz), including **481.3 KiB** RSC flight payload (`manifest` ~176 KiB + duplicated `competitions` ~139 KiB).
- `/power-ranking` SSR HTML: **664.8 KiB** raw (`110.3 KiB` gz, `201 <img>`); `/joueurs`: **526.4 KiB** raw (`83.5 KiB` gz).
- Largest initial JS chunk on `/`: **101.4 KiB gz** (`297.3 KiB` raw, approaching the `110 KiB gz` CI ceiling). `messages/fr.js` = `87.5 KiB` (`account.*` + `fantasyClub.*` + `onboarding.*` + `auth.*` + `signin.*` + `report.*` = ~38 KiB route-only). `broadcasters.js` = `54.9 KiB`, statically imported by `useBroadcastCountry.js` and `MatchDetail.jsx`.
- Rankings API cold MISS latency: `/api/rankings/level` `1.08–1.63 s`, `/api/rankings/award` `1.15–1.24 s` (correlated `count(*)` scan on every MISS + `s-maxage=180`).
- `/sitemap.xml` and `/robots.txt`: `X-Vercel-Cache: MISS`, `Cache-Control: public, max-age=0, must-revalidate`; sitemap capped at 200 players / 100 fixtures.
- Zero-dependency first-party Core Web Vitals telemetry absent (only consented third-party Vercel Speed Insights).

---

## OPT-5A — Slim SSR Bootstrap Manifest & Deduplicate `compact-catalogue`

### Failure Modes
- **FM-5A-1 (Broken season selector or active season metadata):** Stripping season entries from the SSR manifest hides historical seasons in `<SeasonSelect>` or removes `startDate`/`endDate`/`matchCount`/`sourceDigest` needed by the active season (`compactCatalogue`, `seasonBounds`, `seasonVersion`).
- **FM-5A-2 (Hydration mismatch on `compact-catalogue`):** Removing the duplicated `resources['compact-catalogue:...']` object from `home-bootstrap.js` without deriving it synchronously on both SSR (`getServerSnapshot`) and CSR (`getSnapshot` / `seedBootstrapResources`) causes `useSyncExternalStore` tearing or React #418 hydration mismatch.
- **FM-5A-3 (Broken `clubCountries` on favourites or `/clubs` / `/competitions`):** Dropping `clubCountries` unconditionally breaks favourite club league resolution on `/` (`preference-effects.js`) or club country fallback on `/clubs` and `/competitions`.
- **FM-5A-4 (Stale slim manifest after soft navigation or season switch):** Staying stuck on a `_slim: true` manifest prevents switching to an older season or reading full `clubCountries` after navigating to `/clubs` or `/competitions`.
- **FM-5A-5 (Acceptance test noise):** Eagerly fetching the full manifest during `?acceptance=1` triggers an unexpected background network request and fails zero-network navigation acceptance checks.

### Expected Outcomes
- `slimBootstrapManifest(manifest, { activeSeason, keepClubCountries, preserveClubIds })` (pure module `src/services/bootstrap-manifest.js`):
  - Preserves all `seasons[*].id` entries in order, keeps `leagueId`, `sourceDigest`, and compact `meta` (`matchCount`, `startDate`, `endDate`) on `activeSeason` chunks, and strips non-active season chunks down to `{ leagueId }`.
  - Strips `clubCountries` to `{}` by default, preserving only `preserveClubIds` (e.g. `personalTeams`) or the full map when `keepClubCountries: true` (used on `clubs` and `competitions`).
  - Tags `_slim: true` and `_slimSeason: activeSeason` so `FootballContext` detects slim state deterministically.
  - Reduces realistic 6-season / 2500-club manifest serialized bytes by **>= 60%**.
- `home-bootstrap.js` stops duplicating `compactCatalogue(manifest, season)` inside `resources["compact-catalogue:..."]`, emitting only `compactCatalogueSeed: { season, kind: "home", generation }`.
- `resolveBootstrapResource(bootstrap, key)` synthesizes the exact `compact-catalogue:${season}:home:${generation}` payload synchronously from `bootstrap.resources.manifest` with WeakMap referential stability (for React `useSyncExternalStore` SSR/CSR parity) and is invoked by both `useResource()` and `seedBootstrapResources()`.
- `FootballContext.jsx` hydrates the full `/api/dashboard/manifest` once in the background when `currentManifest.value?._slim` is true (deferred to idle on initial page, immediate when switching season away from `_slimSeason` or navigating to `/clubs`/`/competitions`, and suppressed during `?acceptance=1`).

---

## OPT-5B — Reduce Initial JS Bundle (`broadcaster-helpers` + Lazy Route i18n Packs + Lazy `HomeSettings`)

### Failure Modes
- **FM-5B-1 (`broadcasters.js` 55 KiB pulled into match finished path or shared hooks):** Static imports from `broadcasters.js` in `useBroadcastCountry.js` and `MatchDetail.jsx` bundle the full 35-country TV rights matrix even when a match is finished or no broadcast strip is rendered.
- **FM-5B-2 (Broken `I18N-2` / `I18N-11` tests or missing keys on non-FR locales):** Splitting `messages/<lang>.js` breaks `loadMessages(lang)` key/placeholder parity across all 8 languages or causes `I18N-11` static key verification against `messages/fr.js` to fail.
- **FM-5B-3 (Raw i18n keys rendered on `/compte`, `/connexion`, `/rapport`, onboarding, or Fantasy tab):** Excluding route-only namespaces (`account.*` body, `fantasyClub.*`, `onboarding.*`, `auth.*`, `signin.*`, `report.*`) from core without registering them on those routes causes untranslated raw keys like `account.billing.title` or `fantasyClub.hero.title`.
- **FM-5B-4 (Global header/directory keys accidentally moved to extra):** Moving keys rendered in global navigation or directories (`account.myAccount`, `account.signIn`, `account.signOut`, `account.settings`, `account.cancel`, `account.unsavedWarning`, `account.signOutAnyway`, `account.country`, `account.countryAuto`, `account.plan.*`, `account.fantasy.filterMySquad`, `fantasyClub.loading`) out of core causes raw keys on `/`, `/clubs`, or `/joueurs`.
- **FM-5B-5 (SSR/CSR hydration mismatch on `/compte`, `/connexion`, `/rapport` for non-FR locales):** Failing to pass or synchronously resolve extra messages on server-rendered route pages causes language flash or hydration mismatch.

### Expected Outcomes
- `src/services/broadcaster-helpers.js` (`< 3 KiB`) owns `LANGUAGE_DEFAULT_COUNTRY`, `normalizeBroadcastCountry`, and `isBroadcastEligibleMatch`, re-exported from `broadcasters.js` for 100% backwards compatibility.
- `useBroadcastCountry.js` and `MatchDetail.jsx` import helpers from `broadcaster-helpers.js` (zero static import of `broadcasters.js` or `MatchBroadcast.jsx`); `MatchDetail.jsx` lazy-loads `MatchBroadcastStrip` inside `<Suspense fallback={null}>` only when `showBroadcast` is true.
- All 8 locales are split into `src/i18n/messages-core/<lang>.js` (core global UI) and `src/i18n/messages-extra/<lang>.js` (route-only `account` body, `fantasyClub`, `onboarding`, `auth`, `signin`, `report`), while `src/i18n/messages/<lang>.js` re-exports the merged `{ ...core, ...extra }` dictionary so `I18N-2`, `I18N-3`, `I18N-9`, `I18N-11`, and direct imports stay 100% intact.
- `src/i18n/extra-registry.js` + `src/i18n/extra-client.js` (mirroring `details-registry.js`) let `I18nProvider` / `engine.js` statically bundle ONLY `messages-core/fr.js` (~49 KiB vs 87.5 KiB) and let `layout.jsx` serialize ONLY `loadCoreMessages(lang)` for non-FR HTML (~38–47 KiB smaller SSR HTML on non-FR routes).
- `AccountPage.jsx`, `SignInPage.jsx`, `AccountOnboardingDialog.jsx`, `FantasyClubDashboard.jsx`, and `ReportPage.jsx` activate `useI18nExtra()` (synchronous FR registration + dynamic non-FR loading), and `/compte`, `/connexion`, `/rapport` server pages seed `initialExtra` on non-FR SSR.
- `OverviewPage.jsx` lazy-loads `HomeSettings` (opened on click only) so settings dialog code is excluded from initial `/` paint.
- All 4 CI Next.js bundle budgets pass with increased headroom (`max single JS chunk gz` well below `110 KiB`).

---

## OPT-5C — Rankings API Cold-Path Count Cache & Edge TTL Tuning

### Failure Modes
- **FM-5C-1 (Stale `total` after a new Score Vega or Ballon d'Or publication):** Caching `total` without checking `(version, computedAt)` returns an outdated player count after a pipeline run publishes new rows.
- **FM-5C-2 (Unbounded memory growth in Lambda):** Caching counts by arbitrary `(season, universe, position)` keys without eviction leaks memory across long-lived Lambda containers.
- **FM-5C-3 (Wrong 404 / out-of-range page semantics):** Skipping the empty-page verification query when `rows.length === 0` breaks `page > totalPages` (must return `200` with `rows: []` and real `total`) or invalid season (`page === 1` with 0 rows must still `404`).
- **FM-5C-4 (CloudFront MaxTTL violation or `edge-ttl.test.mjs` regression):** Raising TTL on `/api/rankings/index` breaks `edge-ttl.test.mjs` (which asserts `120 s`), or setting TTL above `api.yaml`'s `Cache` policy `MaxTTL` (`31536000 s`) causes edge truncation.
- **FM-5C-5 (Undeclared SQL relation in `data-versions.mjs`):** A refresh count query referencing a table outside `READS[path]` fails `strict` mode in `createDataVersions`.

### Expected Outcomes
- `backend/api/src/routes/rankings.mjs` maintains a bounded LRU `totalCountCache` (`MAX_ENTRIES = 512`) keyed by `level|<season>|<universe>|<position>` and `award|<season>`, storing `{ total, version, computedAt }`.
- On cache miss, `levelRanking` and `awardRanking` execute the existing query (1 round trip) and populate the cache.
- On cache hit, they execute the fast page-only query **without** the correlated `(SELECT count(*)::int ...)` subquery. If `rows[0].version` and `iso(rows[0].computed_at)` match the cached publication, `cached.total` is returned directly (**0 count scans**). If the publication changed, a single fallback `SELECT count(*)::int` query refreshes the cache atomically before responding.
- Out-of-range pages (`page > 1` with `rows.length === 0`) and empty seasons (`page === 1` -> `404`) preserve exact existing behavior and only use declared `READS` relations.
- `LONG_RANKING_PATHS` TTL is raised from `180` to `600` seconds (within CloudFront `Cache` `MaxTTL = 31536000`), while `/api/rankings/index` stays `120` s and `/api/forecasts/live` stays `60` s.

---

## OPT-5D — Off-Screen Rendering (`content-visibility: auto`)

### Failure Modes
- **FM-5D-1 (Clipped dropdowns, tooltips, or sticky headers):** Applying `content-visibility: auto` to containers holding sticky headers, `.home-toolbar` country pickers, or above-the-fold cards clips popovers or causes scrollbar jitter.
- **FM-5D-2 (Missing `contain-intrinsic-size`):** Using `content-visibility: auto` without `contain-intrinsic-size: auto <height>` causes zero-height off-screen collapse and scrollbar jumping during scroll.

### Expected Outcomes
- Below-the-fold Home bento slots (`.home-bento > :nth-child(n + 4)` in `src/home.css`) apply `content-visibility: auto; contain-intrinsic-size: auto 340px;`, leaving the toolbar and top 3 above-the-fold cards untouched.
- Below-the-fold data table rows (`.data-table tbody tr:nth-child(n + 16)` in `src/styles.css`) apply `content-visibility: auto; contain-intrinsic-size: auto 52px;`.
- Below-the-fold club directory cards (`.club-directory-grid > :nth-child(n + 13)` in `src/team-pages.css`) apply `content-visibility: auto; contain-intrinsic-size: auto 180px;`.

---

## OPT-5E — Sitemap & Robots CDN Caching + Expanded Coverage

### Failure Modes
- **FM-5E-1 (Security header override breaking `security-headers.test.mjs` H1):** Adding a header rule for `/sitemap.xml` or `/robots.txt` that duplicates any security header owned by `/:path*` fails `H1`.
- **FM-5E-2 (API 400 rejection in `sitemap.js`):** Requesting `limit > 200` on `/api/rankings/level` or `/api/rankings/power`, or `limit > 100` on `/api/fixtures`, triggers HTTP 400 and drops all dynamic entity URLs from the sitemap.

### Expected Outcomes
- `dashboard/frontend/next.config.mjs` sets `Cache-Control` only (no security header keys) on `/sitemap.xml` (`public, max-age=3600, s-maxage=3600, stale-while-revalidate=86400`) and `/robots.txt` (`public, max-age=3600, s-maxage=86400, stale-while-revalidate=86400`).
- `dashboard/frontend/app/sitemap.js` stays strictly within API limits (`limit=200` on rankings, `limit=100` on fixtures) while expanding coverage in 1 parallel `Promise.all`: top 400 players (`page=1` + `page=2` at `limit=200`), top 200 clubs, all competitions & nations, plus up to 100 recent finished + 100 upcoming fixtures.

---

## OPT-5F — Lightweight Zero-Dependency Core Web Vitals RUM (`/api/vitals`)

### Failure Modes
- **FM-5F-1 (Log flooding or unbounded memory read):** Accepting unvalidated payloads or oversized bodies on `/api/vitals` enables log-spam DoS or OOM.
- **FM-5F-2 (PII leak via query string):** Logging full URLs with `?id=` or query params leaks session/search terms into function logs.
- **FM-5F-3 (CSP violation or acceptance test interference):** Calling a third-party domain violates CSP `connect-src`, and firing beacons during `?acceptance=1` pollutes navigation acceptance evidence.
- **FM-5F-4 (Breaking default Report-Only CSP contract `H2`):** Flipping CSP to enforce by default breaks `tests/security-headers.test.mjs` `H2` (enforcement remains opt-in via `CSP_ENFORCE=1`).

### Expected Outcomes
- `dashboard/frontend/app/api/vitals/route.js` exports `POST` only (`GET` undefined), `dynamic = "force-dynamic"`, `MAX_BYTES = 2048`, `LOG_QUOTA = 30`, `Cache-Control: no-store`.
- Validates `Content-Type` (`application/json` or `text/plain` for `sendBeacon`), rejects oversized (`413`), unsupported media type (`415`), and malformed JSON (`400`).
- Accepts only allowlisted Web Vitals (`LCP`, `INP`, `CLS`, `TTFB`, `FCP`) with finite non-negative bounded numeric values, strips query/hash from `path` (normalized pathname `<= 120` chars), logs single bounded `[vitals] {...}` lines within quota, and always answers `204` on valid requests.
- `dashboard/frontend/src/components/WebVitalsReporter.jsx` (`< 3 KiB`, zero external dependencies) observes `LCP`, `CLS`, `INP`, `FCP`, `TTFB` via native `PerformanceObserver`, suppresses reporting when `?acceptance=1`, and emits one compact `navigator.sendBeacon("/api/vitals", ...)` payload on `visibilitychange === "hidden"` / `pagehide`. Mounted once in persistent `<DataProviders>` in `app/providers.jsx`.
- `security-headers.mjs` preserves default Report-Only CSP (`H2`) and `CSP_ENFORCE=1` toggle intact.
