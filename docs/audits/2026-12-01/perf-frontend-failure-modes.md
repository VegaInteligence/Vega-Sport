# Frontend Performance & Edge-Caching Failure Modes (`#340` / `VI-187`)

Written **before** tests and implementation per `AGENTS.md`. Covers all four optimization pillars for `dashboard/frontend/**` and `dashboard/shared/**`, listing concrete failure modes, edge cases, regression risks, and expected observable outcomes.

---

## Pillar 1 — Vercel Edge Caching, HTML/JS Payload Bloat & `_rsc` Prefetch Flood

### FM-1.1 Unconditional Dynamic SSR Bailout (`cookies()` / `headers()` in Root Layout & Static Pages)
- **Failure mode**: Calling `cookies()` and `headers()` unconditionally in `app/layout.jsx` and `src/i18n/server.js` forces every App Router page into `ƒ (Dynamic)` (`Cache-Control: private, no-cache, no-store, max-age=0, must-revalidate`, 100% `x-vercel-cache: MISS`), adding 200–600 ms origin TTFB on every cold/warm navigation.
- **Edge cases**:
  - Visitors in all 8 languages (`fr`, `en`, `es`, `de`, `it`, `nl`, `pt`, `ru`) resolved by priority `Account > Cookie > IP country (BE/CH/CA Accept-Language tie-break) > EN fallback (FR when IP absent)`.
  - Public URLs (`/`, `/matchs`, `/competitions`, `/clubs`, `/joueurs`, `/classement-joueurs`, `/power-ranking`, `/archives`, `/nations`, legal pages, `/compte`, `/connexion`, `/rapport`) and `<link rel="canonical">` MUST remain unchanged; internal locale rewrite paths (`/loc/[lang]/...`) MUST NEVER leak to users or crawlers (direct requests to `/loc/*` redirect to the stripped public URL).
  - Default `/` visitors (no `HOME_STATE_COOKIE`, no scope query params) should hit an ISR-cached per-`(lang, country)` route (`revalidate = 60`), while visitors with `HOME_STATE_COOKIE` or explicit `?season=`/`?league=`/`?focus=`/`?v=` route cleanly to dynamic SSR preserving personalized bootstrap.
  - Directory routes `/joueurs`, `/clubs`, `/matchs` WITHOUT a valid `id` query param must hit static/ISR routes (`revalidate = 300`); WITH a valid `id` (and no `?season=`/`?v=` override) they rewrite to on-demand ISR entity routes (`/loc/[lang]/{joueurs,clubs,matchs}/e/[id]`, `revalidate = 120`) preserving full SSR SEO, OG metadata, JSON-LD, and `entityReady`.
  - Auth/API routes (`/api/*`), static assets, `robots.txt`, and `sitemap.xml` bypass locale rewriting completely.
  - Switching language in the UI sets `vega.lang` cookie and updates client UI immediately; reloading or navigating afterwards reflects the chosen language in `<html lang>` and localized metadata with zero hydration mismatch.
- **Expected outcome**: Public HTML responses return cacheable `Cache-Control` (`s-maxage=...`) instead of `private, no-cache, no-store`, while preserving SSR `<html lang={lang}>`, canonical URLs, 8-language switching, and auth/account isolation.

### FM-1.2 Duplicate i18n JSON Serialization in Root HTML & Detail Dictionary in Root JS
- **Failure mode**: `RootLayout` unconditionally serializes `initialMessages` (~30 KB) and `initialDetails` (~154 KB) into RSC Flight HTML on every page (~184 KB bloat on FR, ~154 KB on non-FR), and `I18nProvider.jsx` statically imports `details-fr.js` + `details-client.js` (~200+ KB) into the global root JS chunk loaded even on `/` and directory pages.
- **Edge cases**:
  - French (`lang === "fr"`) already bundles `messages/fr.js` client-side: passing `initialMessages` when `lang === "fr"` duplicates ~30 KB in HTML with zero benefit.
  - Shared/skeleton components (`*Skeleton.jsx`, `HomeCountryMenu.jsx`, `PhoneFold.jsx`, `AccountPage.jsx`) previously called `td()` for 16 UI strings, which forced `details-fr.js` into the root chunk. Moving those 16 strings into core `messages/*.js` (with full 8-language parity) removes all `td()` dependencies from root/home/directory routes.
  - Detail components (`Player*`, `Club*`, `Match*`, `Competition*`, `Nation*`) still need synchronous French `td()` on FR and SSR-matched non-FR `td()` on entity routes without hydration mismatch.
  - Switching language on a detail page must still fetch `/i18n/details/<lang>.json` and re-render `td()` strings cleanly.
- **Expected outcome**: Root layout passes neither `initialDetails` nor FR `initialMessages`; `I18nProvider.jsx` has zero static import of `details-fr.js` or `details-client.js`; detail routes register `details-fr.js` via a lightweight client registry (`details-registry.js`) and seed non-FR SSR details only on entity detail pages. Root HTML drops by ~154–217 KB and root JS drops by ~200+ KB while passing `I18N-2` and `I18N-11`.

### FM-1.3 Safe `/i18n/*` Cache Headers & Repeated `/api/consent-region` Cold Calls
- **Failure mode**: `Consent.jsx` fetches `/api/consent-region` (`cache: "no-store"`) on every visit until the visitor accepts/refuses, hitting a cold serverless function repeatedly; unhashed `/i18n/:path*` JSON files must not be marked 1-year `immutable` or translation deploys stall for returning visitors.
- **Edge cases**:
  - Storage unavailable (private browsing / Safari strict mode) must fall back gracefully to fetching `/api/consent-region`.
  - Cached region entry expires after TTL (24h) and still honors `readConsent()` choice immediately without touching network.
- **Expected outcome**: `next.config.mjs` serves `/i18n/:path*` with `Cache-Control: public, max-age=86400, stale-while-revalidate=604800` (no `immutable`); `consent.js` / `Consent.jsx` caches `/api/consent-region` in `sessionStorage`/`localStorage` with TTL so repeat page loads incur 0 network calls.

### FM-1.4 `_rsc` Prefetch Flood on Viewport Links
- **Failure mode**: Next.js `<Link>` defaults to automatic viewport prefetching (`prefetch="auto"`), firing 10–57 uncached `_rsc` requests on initial load and every filter change across nav, footer, tab bar, match cards, club cards, and player rows.
- **Edge cases**:
  - Soft client-side navigation on click MUST remain instant; hover-based data prefetching in `NavigationPrefetch.jsx` remains active.
- **Expected outcome**: Dynamic/query-bearing chrome, nav, footer, tab bar, and list/card `<Link>` components specify `prefetch={false}`, cutting idle/filter `_rsc` traffic from 10–57 requests to ~0–1.

---

## Pillar 2 — React Re-Render Storms, Dropdown/Submenu Jank & i18n Runtime Regressions

### FM-2.1 Unmemoized Context Values, Local Tab URL Cascades & `NavigationPrefetch` Listener Churn
- **Failure mode**:
  - `FootballContext` and `ResearchContext` pass freshly allocated object literals to `.Provider`, forcing every consumer to re-render whenever any parent state updates.
  - Local view/tab query params (`playerView`, `clubView`, `view`, `tab`, `role`, `forme`, `day`, `performanceCompetition`, `performanceSeason`) trigger `useSearchParams()` updates in `FootballProvider`, rebuilding `urlFilters` and cascading full-app re-renders on every tab switch.
  - `NavigationPrefetch.jsx` depends on `[football]`, tearing down and re-attaching `document` event listeners on every context render.
  - Mounting a route whose season already equals `defaultSeason` or matches the URL triggers an unnecessary `updateQuery({ season })` router replace storm.
- **Edge cases**:
  - Real filter changes (`season`, `focus`, `league`, `leagues`, `q`, `minutes`, `basis`, `match`, `ranking`, `pos`, `venue`, `result`, `from`, `to`, `grade`, `cond`, `v`, `id`) MUST still immediately update `urlFilters` and `FootballContext`.
  - Switching tabs via `window.history.replaceState` MUST still update the local component reading `playerView`/`clubView`/`view`/`tab`/`day`.
- **Expected outcome**: `FootballContext` and `ResearchContext` memoize provider values and callbacks; `urlFilters` depends solely on filter-relevant query keys; `NavigationPrefetch` reads `football` via a ref with `[]` listener effect; redundant mount `updateQuery({ season })` is skipped.

### FM-2.2 `SettingsPicker` / `SelectPill` / `HomePreferences` / `HomeSettings` / `SiteNavigation` Jank
- **Failure mode**:
  - `SettingsPicker.jsx` unconditionally sets `document.body.style.overflow = "hidden"` on desktop popovers, forcing full-document layout recalculation and scrollbar shift (~95–123 ms Long Task at 4× CPU).
  - `HomePreferences.jsx` and `CompetitionPicker.jsx` recompute `normalizeText` and `Intl.DisplayNames` labels on every render/keystroke and render 50+ competition tiles without `content-visibility: auto`.
  - `HomeSettings.jsx` omits `[open]` dependency array on its document-listener `useEffect`, detaching and re-attaching listeners on every render.
  - `SiteNavigation.jsx` / `navigation.css` re-measures trigger rects repeatedly and animates layout properties (`left`, `width`, `height`) on `.nav-panel`.
  - `PowerRankingPage` `ClubsTab` renders 200 rows without `content-visibility: auto`.
- **Edge cases**:
  - On mobile (`<= 640px`), `SettingsPicker` renders as a bottom sheet and MUST still lock background scroll (`document.body.style.overflow = "hidden"`) and restore it on close.
  - Keyboard Escape, backdrop click, resize repositioning, and focus restoration MUST keep working identically.
- **Expected outcome**: Desktop `SettingsPicker` never mutates `document.body.style.overflow`; rect reads are batched before style writes; `HomePreferences` memoizes normalized search/country labels; `.home-settings-tile`, `.competition-switcher-country`, and 200-row club rankings apply `content-visibility: auto`; `HomeSettings` effect has `[open]` deps; `.nav-panel` transitions composited properties (`transform`, `opacity`) and caches trigger geometry.

### FM-2.3 PR #325–#335 i18n Runtime Regressions (`Intl.NumberFormat`, `useGlossary`, `engine.js`)
- **Failure mode**:
  - `formatLocalizedNumber`, `formatClubMetric`, `formatEuros` (`details-client.js`), and `Delta` (`PlayerReplacements.jsx`) call `Number.prototype.toLocaleString(locale, opts)` per cell instead of cached `Intl.NumberFormat`, causing 10–30 ms main-thread overhead on large tables.
  - `useGlossary(lang)` (`glossary-client.js`) unconditionally calls `setEntry({ lang: code, data: null })` inside `useEffect` on mount even when state already matches, triggering a guaranteed double-render on every component using `<Term>` / `<Hint>`.
  - `engine.js` builds `Intl` formatter cache keys via `JSON.stringify(options)` on every call.
- **Edge cases**:
  - Non-finite / nullish values must still return `"—"`.
  - Switching languages in `useGlossary` must still clear stale-language entries immediately while the new JSON loads, and avoid updating unmounted components.
- **Expected outcome**: `Intl.NumberFormat` instances are cached by `${locale}:${minDigits}:${maxDigits}`; `useGlossary` skips redundant `setEntry` when `prev.lang === code && prev.data === nextData`; `engine.js` uses primitive string cache keys without `JSON.stringify`.

### FM-2.4 Eager Heavy Modals, Observer Multiplication, Media Registry Broadcast & Unmemoized View Loops
- **Failure mode**:
  - `Layout.jsx` eagerly imports `PlayerDialog` and `Comparison` and mounts `<PlayerDialog />` unconditionally even when no player modal is open; `FootballContext` computes `byAppearance` map eagerly even when no appearance dialog is open.
  - `useImageIntent.js` instantiates one `IntersectionObserver` per `<Media>` element (50–200 observers per page).
  - `media-registry.js` broadcasts every update to every mounted `<Media>` listener (`O(N)` re-renders) and walks `body.data` even when no tracked URLs exist.
  - `CompetitionsPage.jsx` recomputes `nativeCatalog`/`expandedCatalog`/`orderedCompetitions` and `CalendarPage.jsx` recomputes `groupByCompetition` without `useMemo`; `useClock` runs 30s `setInterval` even when no matches are live or imminent.
- **Edge cases**:
  - `tests/media-registry.test.mjs` requires `acceptMediaPayload` with `media: {}` to clear previously tracked URLs found in `body.data` and `subscribe()` global listeners to still fire when any mapping changes.
  - `useImageIntent` must handle SSR / missing `IntersectionObserver` gracefully and clean up element callbacks on unmount.
- **Expected outcome**: `PlayerDialog` and `Comparison` are `React.lazy` and mounted only when open; `byAppearance` is computed only when `Boolean(f.player)`; `useImageIntent` shares a pooled `IntersectionObserver`; `media-registry.js` adds per-URL `subscribeMediaUrl(url, fn)` (used by `useResolvedMedia`) and skips DFS when `map.size === 0`; heavy catalog/calendar loops are memoized; `useClock` only ticks when live/imminent matches exist.

---

## Pillar 3 — Progressive-Reveal UX & Instant Soft Navigation

### FM-3.1 `<main inert>` Image-Decode Blocking & Workspace Remount Churn
- **Failure mode**:
  - `PageWorkspace.jsx` hides and locks `<main inert aria-hidden>` for 434–866 ms on load and 244 ms on competition switches while `prepareInitialPage` runs a `MutationObserver` waiting for `<img>` elements to decode.
  - `OverviewPage.jsx` unmounts `<Layout>` while `summary.loading`, flashing/remounting header, nav, and settings on season/competition changes.
  - `Layout.jsx` keys `<PageWorkspace>` on `id` and `m`, tearing down the workspace subtree whenever a selected player/club/match changes.
- **Edge cases**:
  - `performance.mark("vega:content")` and `measureContentReadyMs` (`SITE-SPEED-9/10`), `data-server-home` / `data-server-entity` (`LOT1C-5`), and exported helpers in `src/services/initial-page.js` (`tests/initial-page.test.mjs`) MUST remain intact.
  - `<Media>` components continue showing their clean neutral loading shell until decoded (`dashboard/frontend/AGENTS.md`).
- **Expected outcome**: `PageWorkspace` reveals `<main>` immediately (`ready = true`, `inert = false`, `0 ms` lock) without image-decode gating or `MutationObserver`; `OverviewPage` keeps `<Layout>` mounted during `summary.loading`; `Layout` uses a stable workspace key (`key={path}`).

### FM-3.2 Hard-Reload Logo Click (`360 ms` Sleep + `window.location.assign`)
- **Failure mode**: Clicking the site logo in `SiteHeader.jsx` prevents default navigation, waits 360 ms in `setTimeout`, and calls `window.location.assign("/")`, triggering a full document reload (~1,470 ms / 140 requests) and wiping all in-memory caches.
- **Edge cases**:
  - Modifier clicks (Cmd/Ctrl/middle click) and screen-reader link semantics must behave like a standard `<a>` link.
- **Expected outcome**: Site logo renders a direct Next.js `<Link href={href("/")} prefetch={false}>` with instant soft navigation and optional non-blocking spin animation.

### FM-3.3 Club Profile Blocked Behind 11-Request Europe Pool
- **Failure mode**: `ClubScoutProfile.jsx` refuses to render `<Profile>` until `useEuropePool(true)` finishes all 11 competition/Elo fetches (`pool.status !== "loading"`), keeping the user stuck on `ClubSkeleton` even after the club dossier is ready.
- **Edge cases**:
  - Empty-season clubs (`dossier.coverage.empty`) and error states (`state.status === "error"`) keep their dedicated views.
  - `ComparisonPicker` already renders `"Chargement Europe..."` inline while `pool.status === "loading"` and transitions seamlessly to Europe-level percentiles when `pool.status === "ready"`.
- **Expected outcome**: `ClubScoutProfile` renders `<Profile>` immediately when `state.status === "ready"`, hydrating Europe-pool comparison badges progressively.

---

## Pillar 4 — Client Waterfalls, Provider Destruction, Caching & Over-Fetching

### FM-4.1 Provider Destruction on Soft Navigation & Duplicate Manifest Preload
- **Failure mode**:
  - `app/providers.jsx` skips wrapping `<DataProviders>` for `/`, `/joueurs`, `/clubs`, `/matchs` so each route's `page.jsx` mounts its own `<Providers>`. Soft-navigating between `/` and `/competitions` or `/joueurs` unmounts `FootballProvider`, destroying `manifest`, `payloads`, and client state.
  - `LoadingPage.jsx` emits `preload(apiUrl("/api/dashboard/manifest"), { as: "fetch", crossOrigin: "anonymous" })`, whose headers/mode mismatch `publicApiFetch`, causing the browser to download the 226 KB manifest twice.
- **Edge cases**:
  - Request-scoped SSR `bootstrap` from `app/**/page.jsx` MUST still synchronously seed `ResourceBootstrap`, `MediaContext`, and `FootballContext` on initial SSR/hydration without leaking across concurrent server requests.
  - Unmatched 404 routes still render cleanly without blocking on season data.
- **Expected outcome**: `<DataProviders>` stays permanently mounted in the root layout across all routes; `<Providers home|scoped bootstrap={...}>` seeds bootstrap data via `<BootstrapSeed>` without unmounting providers; duplicate manifest preload is removed.

### FM-4.2 `/api/status` Waterfall Gate & `FootballDataClient` Recreation
- **Failure mode**: `FootballContext.jsx` waits for `/api/status` before setting `statusKnown = true` and recreates `new FootballDataClient(...)` on state transitions even when `manifest.storage === "aws-relational"` already proves backend configuration.
- **Edge cases**:
  - Legacy / non-`aws-relational` storage modes still probe `/api/status` cleanly.
- **Expected outcome**: When `manifest?.storage === "aws-relational"`, `configured` and `statusKnown` resolve immediately without waiting for `/api/status`, and `client` remains referentially stable.

### FM-4.3 Broken `season_data.js` LRU Cache & Over-Aggressive `compact-cohort:` Eviction
- **Failure mode**:
  - `season_data.js:cachedPart` checks `if (!signal)` before consulting or populating its LRU cache, but callers (`useResource`, `FootballContext`) always pass an `AbortSignal`, yielding a 0% cache hit rate.
  - `resources.js` evicts every other `compact-cohort:` entry whenever a new cohort key subscribes, wiping previously fetched cohorts on tab/player back-navigation.
- **Edge cases**:
  - If two callers share one in-flight `cachedPart` request and only one caller aborts, the aborted caller rejects with `AbortError` while the shared upstream fetch continues for the remaining caller; if ALL callers abort, the shared upstream fetch aborts cleanly and is removed from the cache.
- **Expected outcome**: `cachedPart` ref-counts caller signals so LRU caching works when `signal` is passed; `resources.js` retains the 4 most recent `compact-cohort:` entries.

### FM-4.4 `Comparaison` `19–20.7 MB` Over-Fetch (`PlayersPage.jsx`)
- **Failure mode**: `PlayersPage.jsx` omits `cohortGroupParams(f.manifest, subject?.role?.group)` when `profileView === "compare"` and enables `needsCohort` before `subject?.role?.group` is known, downloading multi-megabyte all-positions `read/players?detail=profile&whole=1` dumps (~5.8 MB each, up to 3× = 19–20.7 MB) even though `PlayerScoutCompare` only reads `cohorts.groups.get(group)`.
- **Edge cases**:
  - Players with unknown/missing `subject?.role?.group` wait until `subject` resolves before enabling `needsCohort`.
  - Switching between `Aperçu`, `Stats`, `Avancées`, `Similaires`, and `Comparaison` reuses the exact same position-group cohort key with 0 extra network bytes.
- **Expected outcome**: `PlayersPage` applies `cohortGroupParams(f.manifest, subject?.role?.group)` for all player detail tabs including `compare`, and gates `needsCohort` on `Boolean(subject?.role?.group)`.

### FM-4.5 `/matchs` Serial Week Waterfall, `/clubs` Layout-Gated Double-Fetch, Archived-Season 404s, `/return` 404 & Eager `/api/nations`
- **Failure mode**:
  - `CalendarPage.jsx` waits for all sequential `readWeek()` cursor pages (up to 8 RTTs) before showing the selected day.
  - `ClubsPage.jsx` blocks the initial `/api/read/clubs` request behind a `useLayoutEffect` viewport-height calculation (fragmenting CDN cache keys with arbitrary `limit=17/21/23`) and then fires a second fetch once `homeCountry` preselection runs after the first response arrives.
  - `CompetitionEdition.jsx` fires `/api/rankings/rounds`, `/api/forecasts/season`, and `/api/fixtures?status=upcoming` on archived past seasons (e.g. `2025/2026` when `defaultSeason === "2026/2027"`), generating avoidable 404/empty calls.
  - `resources.js:json()` does not attach `error.status`, so 404 checks relying only on regex could miss structured API error messages; `usePlayerReturn` must treat HTTP 404 cleanly as `null` without leaving any busy skeleton.
  - `GlobalSearch.jsx` fires `/api/nations` immediately on input focus before the user types 2 characters.
- **Edge cases**:
  - `readWeek()` preserves its exact cursor-pagination and 409-retry contract (`tests/calendar-week.test.mjs`); `competitionFixturePreview()` defaults `archived = false` (`tests/navigation-performance.test.mjs`).
  - `GlobalSearch.jsx` preserves exact `useState` hook ordering `[query, open, armed, active, settledQuery]` required by `tests/bounded-reads.test.mjs`.
  - `ClubsPage.jsx` derives initial valid country options synchronously from `f.manifest.competitions` so `homeCountry` preselection applies before the first request while preserving manual country filter changes.
- **Expected outcome**:
  - `/matchs` loads the selected day in 1 RTT via a parallel single-day fetch while full-week counts hydrate in parallel.
  - `/clubs` fetches immediately with fixed CDN-friendly `limit = 24` and preselected country in 1 single request.
  - Archived past seasons skip `rounds`, `forecasts/season`, and `status=upcoming` calls.
  - `/api/players/{id}/return` 404 resolves cleanly to `null` with zero stuck `[aria-busy="true"]` skeletons.
  - `GlobalSearch` only enables `useNations` when `armed && normalizedQuery.length >= 2`.

---

## Review Verification Findings & Hardening (FM-5.x)

### FM-5.1 `ClubsPage.jsx` Dangling `pageSize` Reference (`ReferenceError`)
- **Failure mode**: Replacing viewport-dependent `pageSize` with fixed `DIRECTORY_PAGE_SIZE` in `ClubsPage.jsx` left `capacity = pageSize` dangling, throwing `ReferenceError: pageSize is not defined` (HTTP 500 on `/clubs?id=...` SSR and client crash on `/clubs`).
- **Edge cases**: Both directory mode (`/clubs`) and entity mode (`/clubs?id=t_41iFW3`) must render cleanly without undefined references; dead `useDirectoryCapacity` helper removed.
- **Expected outcome**: `capacity = DIRECTORY_PAGE_SIZE`, defensive optional chaining on `f.manifest`, and component render verification passes for both directory and club-entity modes.

### FM-5.2 `proxy.js` `/data/*` Route Exclusion, `--hostname 127.0.0.1` Rewrite Host Mismatch & Default-Scope ISR Routing
- **Failure mode**:
  - `proxy.js` `matcher` omitted `data`, rewriting `/data/*` API route handlers (`app/data/[...path]/route.js`) to `/loc/<lang>/not-found-page` (HTTP 404).
  - Under `next start --hostname 127.0.0.1` / `next dev --hostname 127.0.0.1`, `request.nextUrl.clone()` uses host `localhost` instead of the incoming `request.url` host `127.0.0.1`, causing Next.js `getRelativeURL(rewrite, initUrl)` to treat the rewrite as an external HTTP proxy request back into `proxy.js` → infinite `307` redirect loop.
  - Header logo & nav links carrying default scope (`/?season=2026/2027&focus=europe`) or entity links carrying `?season=2026/2027` fell back to dynamic SSR (`home-dynamic` / `*/d`) instead of ISR.
- **Edge cases**:
  - `new URL(request.url)` preserves exact incoming host/port (`127.0.0.1`, `localhost`, production domain) so Next.js always resolves internal pathname rewrites without external proxying.
  - Direct `/loc/*` requests with encoded scope/season segments redirect cleanly to public canonical URLs (`/` or `/<kind>?id=<id>&season=<YYYY/YYYY>`).
  - Requests with `HOME_STATE_COOKIE`, `?league=`, `?v=`, or non-standard parameters still route to dynamic `home-dynamic` / `*/d`.
- **Expected outcome**: `/data/*` bypasses `proxy.js`; `next start --hostname 127.0.0.1` returns `200` on all pages; standard season/focus home links and season-scoped entity links hit ISR cache (`s-maxage`).

### FM-5.3 Archived Season `LeagueRoundCards` 404s (`CompetitionEdition.jsx` & `LeagueRoundCards.jsx`)
- **Failure mode**: Switching `/competitions` to archived season `2025/2026` still mounted `<LeagueRoundCards>`, firing 4× `404` requests to `/api/rankings/rounds` and `/api/rankings/round`.
- **Expected outcome**: `CompetitionEdition` skips `<LeagueRoundCards>` when `pastSeason` is true, and `LeagueRoundCards` supports an `enabled` guard so archived seasons emit 0 round-ranking 404s.

### FM-5.4 Unencoded `filterSearchKey` Truncation (`FootballContext.jsx`)
- **Failure mode**: Building `filterSearchKey` with raw string interpolation (`${key}=${initial.get(key) ?? ""}`) truncates query values containing `&` or `=` (e.g. `?q=A%26B` → `"A"`).
- **Expected outcome**: `filterSearchKey` serializes via `URLSearchParams`, preserving `&`, `=`, `+`, and Unicode verbatim.

### FM-5.5 Synchronous `DetailsSeed` Notification During Render (`DetailsSeed.jsx` & `details-registry.js`)
- **Failure mode**: Calling `seedDetails()` → `notify()` synchronously during `DetailsSeed` render can trigger a React `setState`-in-render warning in `I18nProvider` during soft navigation to non-FR entity pages.
- **Expected outcome**: `seedDetails(lang, data, { silent: true })` populates the cache synchronously without firing listeners, and `DetailsSeed` flushes `notifyDetailsListeners()` in `useLayoutEffect`.

### FM-5.6 `cachedPart` Aborting Shared Request With an Unbounded Caller (`season_data.js`)
- **Failure mode**: If caller A invokes `cachedPart` without an `AbortSignal` (`waiters` stays 0) and caller B invokes it with a `signal` that later aborts (`waiters` 1 → 0), `entry.controller.abort()` cancels caller A's fetch.
- **Expected outcome**: `entry.unbounded = true` is set whenever a caller passes no `signal`, preventing upstream abort when a signaled co-waiter cancels.

### FM-5.7 Defensive `publicPathname(usePathname())` Across All Components
- **Failure mode**: Direct `usePathname()` calls in `AccountEntry`, `AccountOnboarding`, `Archive`, `BackLink`, and `Consent` could observe internal `/loc/<lang>/...` paths during static prerender.
- **Expected outcome**: Every component calling `usePathname()` normalizes via `publicPathname(usePathname())`.

### FM-5.8 Safe Cache-Control for Unhashed `/i18n/:path*` (`next.config.mjs`)
- **Failure mode**: Unhashed `/i18n/details/<lang>.json` files configured with `max-age=31536000, immutable` would pin returning visitors to stale translations for 1 year after any i18n deploy.
- **Expected outcome**: `/i18n/:path*` serves `public, max-age=86400, stale-while-revalidate=604800` (no `immutable`).

### FM-5.9 Cookie Precedence over Stale `localStorage` & SSR Locale Isolation (`I18nProvider.jsx`)
- **Failure mode**:
  - Passing `initialSource="route"` from `/loc/[lang]/layout.jsx` caused `if (initialSource === "cookie") return` in `I18nProvider` never to match, letting stale `localStorage` override an explicit `vega.lang` cookie on cold load.
  - Calling module-global `setActiveLocale()` unconditionally inside `useState` initializer during server rendering could cross-contaminate concurrent dynamic SSR streams (`/home-dynamic`, `/d`).
- **Expected outcome**: `I18nProvider` inspects `document.cookie` for a valid `vega.lang=` cookie before reconciling `localStorage`, and guards `setActiveLocale()` behind `typeof window !== "undefined"`.

### FM-5.10 Single-Mount Account/Preference Sync on Cold SSR (`app/providers.jsx`)
- **Failure mode**: Mounting `<PreferencesSync />`, `<AccountSync />`, and `<AccountOnboarding />` inside both outer persistent `<DataProviders>` and `<BootstrapSeed>`'s cold-SSR inner `<DataProviders>` causes duplicate `/api/account/*` calls on cold loads of `/` and entity routes.
- **Expected outcome**: `<PreferencesSync />`, `<AccountSync />`, and `<AccountOnboarding />` render ONLY when `persistent === true`.

### FM-5.11 Bounded & Abortable Hover Actor Prefetch (`navigation-prefetch.js` & `NavigationPrefetch.jsx`)
- **Failure mode**: Hovering quickly across player/club links can fire concurrent multi-page `readCompactPages` fetches that continue running even after the pointer leaves the link.
- **Expected outcome**: `createIntentScheduler` passes per-job `AbortSignal` and aborts cancelled/stopped hover prefetches cleanly; `NavigationPrefetch` bounds concurrency (`limit: 1, maxQueued: 1`) and preserves active prefetches when the hovered link is actually clicked.

### FM-5.12 Codex PR #342 Review Hardening (Iterator Materialization, Cleared Preselection, Lazy `byAppearance`, Calendar Wake-Up)
- **Failure mode**:
  1. `resources.js`: calling `cache.keys().filter(...)` directly on a `MapIterator` throws in browsers without ES2025 iterator helpers and yields an iterator with `length === undefined` elsewhere, preventing `compact-cohort:` eviction from running.
  2. `ClubsPage.jsx`: initializing `country` synchronously from `homeCountry` ignores `sessionStorage`'s cleared preselection memory (`vega.preselect.v1`), re-applying a country filter the visitor deliberately cleared after soft-navigating away and back.
  3. `FootballContext.jsx`: returning `new Map()` from `get byAppearance()` when `!player && !selectedPerformances.length` breaks `HomeCommon.jsx`'s `openPerformance()` first-click lookup on manifests without compact performance reads.
  4. `CalendarPage.jsx`: disabling the 30 s `useClock` interval when `hasLiveWindow` is false freezes `now`, preventing upcoming matches more than 30 min away from transitioning into the live window as kickoff approaches.
- **Expected outcome**:
  1. Materialize `[...cache.keys()].filter(...)` so LRU eviction keeps at most 4 `compact-cohort:` entries across all JS runtimes.
  2. Export `isPreselectCleared(key)` from `usePreselect.js` and consult it in `ClubsPage` before choosing `initialCountry`.
  3. Keep `get byAppearance() { return appearanceIndex(); }` lazy (zero idle cost since `PlayerDialog` only mounts when `Boolean(f.player)` and idle warming remains gated).
  4. Schedule a single `setTimeout` wake-up for `earliestKickoff - 30m` in `CalendarPage` `useClock` when `hasLiveWindow` is false.

### FM-5.13 Paris Midnight Calendar Wake-Up & Preserving Advanced URL Filters Across Routes
- **Failure mode**:
  1. `CalendarPage.jsx`: when no upcoming match exists on the selected day, `nextWakeAt` was `null`, so a tab left open past Paris midnight would keep stale `today = parisDay(now)` until a visibility change.
  2. `FootballContext.jsx`: dropping `ADVANCED_QUERY_KEYS` from `urlFilters` outside `/joueurs` caused `href()` to drop `?pos=...&role=...&gmin=...` when navigating through another section and returning to `/joueurs`.
- **Expected outcome**:
  1. `CalendarPage` bounds `nextWakeAt` by `nextParisMidnightMs(now)` (DST-safe via `parisDay`) so the clock always wakes at Paris midnight.
  2. `FootballContext` always parses `ADVANCED_QUERY_KEYS` into `urlFilters` (while `filters` continues applying `EMPTY_ADVANCED` outside `playerScope`), preserving URL round-trips across routes while still ignoring local view/tab params.

### FM-5.14 Shared Actor Read Preservation When Cancelling Hover Prefetch
- **Failure mode**: Combining the hover scheduler's `callerSignal` with `resource-cache`'s internal signal via `AbortSignal.any()` inside `prefetchActor` allows a subsequent hover leave or `scheduler.stop()` to abort an in-flight actor read that a mounted destination page has already subscribed to, leaving the destination stuck in `{ loading: false }` with no value or error.
- **Expected outcome**: `prefetchActor` holds the shared resource via `primeHeldResource` (`retain: false` subscription) and passes only the cache's own `{ signal }` to `readCompactPages`; aborting `callerSignal` merely releases the prefetch's subscription so `resource-cache` aborts the read ONLY when zero other subscribers remain, while preserving any read held by a mounted page.

### FM-5.15 Entity Identity During `force-static` ISR Prerendering & Home Bootstrap Mismatch Loader
- **Failure mode**:
  1. On `force-static` ISR entity routes (`/loc/[lang]/{joueurs,clubs,matchs}/e/[id]`), Next.js renders with empty `useSearchParams()`, causing `app/providers.jsx` `routeHasServerBootstrap` to miss the entity route (rendering outer `<LoadingPage />` instead of reaching `<BootstrapSeed>`) and entity views / `FootballContext` to see `id === null`, losing server-rendered profile content.
  2. Removing `.server-home-loader` from `PageWorkspace.jsx` left a blank content area while `html[data-home-bootstrap-mismatch="true"]` masks `.workspace[data-server-home]` during replacement home loading.
- **Expected outcome**:
  1. `route-data.js` exports `routeEntitySegment(pathname)` and `routeHomeSegment(pathname)`; `app/providers.jsx` recognizes `/e/[id]` segments in `routeHasServerBootstrap`; `FootballContext` falls back to segment `id`/`season`/`focus` and exposes `entityId` for `PlayersPage`, `ClubsPage`, and `MatchesPage` so cached ISR HTML contains the full server-rendered entity profile (`data-server-entity="true"`).
  2. `PageWorkspace.jsx` renders `{serverHome && loader && <div className="server-home-loader" aria-hidden="true">{loader}</div>}` outside `<main>` (hidden unless `data-home-bootstrap-mismatch="true"`), keeping `<main>` non-inert while giving returning visitors a visible skeleton during mismatch replacement.
