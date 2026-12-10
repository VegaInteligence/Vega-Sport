/**
 * Red-before-code regression tests for GitHub #340 / Linear VI-187
 * Failure modes documented in docs/audits/2026-12-01/perf-frontend-failure-modes.md.
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const FRONTEND = path.join(ROOT, "dashboard/frontend");
const read = (rel) => fs.readFileSync(path.join(FRONTEND, rel), "utf8");
const exists = (rel) => fs.existsSync(path.join(FRONTEND, rel));

/* ---------------------------------------------------------------- Pillar 1 */

test("FM-1.1: locale root layout uses static [lang] params with zero cookies()/headers() dynamic bailout", () => {
  const localeLayoutPath = "app/(locale)/loc/[lang]/layout.jsx";
  assert.equal(exists(localeLayoutPath), true, `Missing localized root layout at ${localeLayoutPath}`);
  const layout = read(localeLayoutPath);
  assert.doesNotMatch(layout, /\bfrom\s+["']next\/headers["']/, "Locale root layout must not import next/headers");
  assert.doesNotMatch(layout, /\bcookies\s*\(|\bheaders\s*\(/, "Locale root layout must not call cookies() or headers()");
  assert.match(layout, /export\s+(?:async\s+)?function\s+generateStaticParams/, "Locale root layout must export generateStaticParams");
  assert.match(layout, /<html\s+lang=\{lang\}/, "Locale root layout must SSR <html lang={lang}>");

  const proxySrc = read("proxy.js");
  assert.match(proxySrc, /NextResponse\.rewrite/, "proxy.js must rewrite public paths internally to /loc/[lang]/...");
  assert.match(proxySrc, /\/loc\b/, "proxy.js must route through internal /loc/[lang] prefix");
});

test("FM-1.2: root layout omits initialDetails and FR initialMessages; I18nProvider drops static details-fr/details-client imports", () => {
  const localeLayoutPath = "app/(locale)/loc/[lang]/layout.jsx";
  assert.equal(exists(localeLayoutPath), true, `Missing ${localeLayoutPath}`);
  const layout = read(localeLayoutPath);
  assert.doesNotMatch(layout, /loadServerDetails|initialDetails/, "Root layout must not serialize detail dictionaries into every HTML document");
  assert.match(
    layout,
    /lang\s*===\s*["']fr["']|lang\s*!==\s*["']fr["']/,
    "Root layout must avoid serializing initialMessages when lang === 'fr'",
  );

  const provider = read("src/i18n/I18nProvider.jsx");
  assert.doesNotMatch(provider, /import\s+detailsFr\s+from\s+["']\.\/details-fr\.js["']/, "I18nProvider must not statically bundle details-fr.js");
  assert.doesNotMatch(provider, /from\s+["']\.\/details-client\.js["']/, "I18nProvider must not statically bundle details-client.js");
});

test("FM-1.3 & FM-5.8: /i18n/:path* uses safe 24h+SWR Cache-Control (not 1y immutable) and consent region is cached client-side", async () => {
  const nextConfig = (await import("../dashboard/frontend/next.config.mjs")).default;
  const headerRules = await nextConfig.headers();
  const i18nRule = headerRules.find((rule) => rule.source === "/i18n/:path*");
  assert.ok(i18nRule, "next.config.mjs must configure headers for /i18n/:path*");
  const cc = i18nRule.headers.find((h) => h.key.toLowerCase() === "cache-control")?.value || "";
  assert.match(cc, /max-age=86400/, `Expected 24h max-age on unhashed /i18n/:path*, got: ${cc}`);
  assert.match(cc, /stale-while-revalidate=604800/, `Expected 7d SWR on /i18n/:path*, got: ${cc}`);
  assert.doesNotMatch(cc, /\bimmutable\b/, `Unhashed /i18n/:path* must NOT be immutable, got: ${cc}`);

  const consentMod = await import("../dashboard/frontend/src/services/consent.js");
  assert.equal(typeof consentMod.readConsentRegion, "function", "consent.js must export readConsentRegion()");
  assert.equal(typeof consentMod.writeConsentRegion, "function", "consent.js must export writeConsentRegion()");
  const store = new Map();
  const prevSession = globalThis.sessionStorage;
  const prevLocal = globalThis.localStorage;
  try {
    const mockStorage = {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    };
    globalThis.sessionStorage = mockStorage;
    globalThis.localStorage = mockStorage;
    const now = 1_700_000_000_000;
    assert.equal(consentMod.readConsentRegion(now), null);
    consentMod.writeConsentRegion("none", now);
    assert.equal(consentMod.readConsentRegion(now + 1000), "none");
    assert.equal(consentMod.readConsentRegion(now + 25 * 3600 * 1000), null, "cached consent region must expire after 24h");
  } finally {
    globalThis.sessionStorage = prevSession;
    globalThis.localStorage = prevLocal;
  }
});

test("FM-1.4: chrome and dynamic list links disable automatic _rsc prefetch floods", () => {
  for (const rel of [
    "src/components/SiteNavigation.jsx",
    "src/components/SiteFooter.jsx",
    "src/components/TabBar.jsx",
    "src/views/ClubsPage.jsx",
    "src/components/PlayerDirectory.jsx",
    "src/components/CalendarPage.jsx",
  ]) {
    const src = read(rel);
    const links = [...src.matchAll(/<Link\b[\s\S]*?>/g)].map((m) => m[0]);
    assert.ok(links.length > 0, `Expected <Link> elements in ${rel}`);
    for (const tag of links) {
      assert.match(tag, /prefetch=\{false\}/, `Every <Link> in ${rel} must set prefetch={false}: ${tag.slice(0, 120)}`);
    }
  }
});

/* ---------------------------------------------------------------- Pillar 2 */

test("FM-2.1: FootballContext & ResearchContext memoize values, ignore local tab params, and NavigationPrefetch uses ref", () => {
  const footballSrc = read("src/hooks/FootballContext.jsx");
  assert.match(footballSrc, /useMemo\(\s*\(\)\s*=>\s*\(\{[\s\S]*?season[\s\S]*?\}\)/, "FootballContext must memoize its provider value");
  assert.match(footballSrc, /filterSearchKey|FILTER_QUERY_KEYS/, "FootballContext must isolate filter query params from local tab params");

  const researchSrc = read("src/hooks/ResearchContext.jsx");
  assert.match(researchSrc, /const\s+value\s*=\s*useMemo\(/, "ResearchContext must memoize its provider value");

  const prefetchSrc = read("src/components/NavigationPrefetch.jsx");
  assert.doesNotMatch(prefetchSrc, /\},\s*\[football\]\s*\)/, "NavigationPrefetch effect must not re-attach document listeners on every football change");
  assert.match(prefetchSrc, /useRef\(/, "NavigationPrefetch must read football through a ref");
});

test("FM-2.2: SettingsPicker locks body overflow on mobile sheet only, HomeSettings has [open] deps, and CSS applies content-visibility", () => {
  const pickerSrc = read("src/components/SettingsPicker.jsx");
  assert.match(pickerSrc, /matchMedia\(\s*["']\(max-width:\s*640px\)["']\s*\)/, "SettingsPicker must gate body overflow lock behind mobile media query");

  const homeSettingsSrc = read("src/components/HomeSettings.jsx");
  assert.doesNotMatch(
    homeSettingsSrc,
    /document\.removeEventListener\("keydown",\s*onKey\);\s*\};\s*\}\);/,
    "HomeSettings document-listener useEffect must declare a dependency array",
  );

  const pillsCss = read("src/home-pills.css");
  assert.match(pillsCss, /content-visibility:\s*auto/, "home-pills.css must apply content-visibility: auto to picker tiles");

  const navCss = read("src/navigation.css");
  assert.doesNotMatch(
    navCss,
    /\.nav-panel[\s\S]{0,400}transition:[^;]*(?:\bleft\b|\bwidth\b|\bheight\b)/,
    "navigation.css .nav-panel must not transition layout properties (left/width/height)",
  );
});

test("FM-2.3: Intl.NumberFormat is cached in details-client/PlayerReplacements, useGlossary avoids mount double-render, engine avoids JSON.stringify keys", async () => {
  const formattersSrc = read("src/i18n/formatters.js");
  assert.match(formattersSrc, /numberFormatCache|Intl\.NumberFormat/, "formatters.js must cache Intl.NumberFormat instances");
  assert.match(read("src/i18n/details-client.js"), /from\s+["']\.\/formatters\.js["']/, "details-client.js must re-export cached formatters");

  const replSrc = read("src/components/PlayerReplacements.jsx");
  assert.doesNotMatch(replSrc, /\.toLocaleString\(locale,\s*\{\s*maximumFractionDigits/, "PlayerReplacements Delta must use cached number formatting instead of per-cell toLocaleString");

  const glossarySrc = read("src/i18n/glossary-client.js");
  assert.match(glossarySrc, /prev\.lang\s*===\s*code\s*&&\s*prev\.data\s*===/, "useGlossary must skip redundant setEntry updates when state is unchanged");

  const engineSrc = read("src/i18n/engine.js");
  assert.doesNotMatch(engineSrc, /JSON\.stringify\(options\)/, "engine.js must not call JSON.stringify(options) for Intl cache keys");

  const { formatLocalizedNumber, formatClubMetric, formatEuros } = await import("../dashboard/frontend/src/i18n/details-client.js");
  assert.equal(formatLocalizedNumber(12.345, 2, "en-US"), "12.35");
  assert.equal(formatLocalizedNumber(null, 2, "en-US"), "—");
  assert.equal(formatClubMetric({ digits: 1, unit: "%", signed: false }, 58.44, "en-US"), "58.4%");
  assert.equal(formatEuros(25_000_000, "en-US"), "25.0 M€");
});

test("FM-2.4: Layout lazy-loads PlayerDialog/Comparison, useImageIntent pools observer, media-registry supports per-URL subscriptions", async () => {
  const layoutSrc = read("src/components/Layout.jsx");
  assert.match(layoutSrc, /lazy\(\s*\(\)\s*=>\s*import\(\s*["']\.\/PlayerDetails\.jsx["']\s*\)\s*\)/, "Layout must lazy-load PlayerDialog from PlayerDetails");
  assert.match(layoutSrc, /const\s+Comparison\s*=\s*lazy\(/, "Layout must lazy-load Comparison");
  assert.match(layoutSrc, /f\.player\s*&&[\s\S]*?<PlayerDialog/, "Layout must mount PlayerDialog only when f.player is truthy");
  const researchSrc = read("src/hooks/ResearchContext.jsx");
  assert.match(researchSrc, /lazy\(\s*\(\)\s*=>\s*import\(\s*["']\.\.\/components\/PlayerComparison\.jsx["']\s*\),?\s*\)/, "ResearchContext must lazy-load PlayerComparison");

  const intentSrc = read("src/hooks/useImageIntent.js");
  assert.match(intentSrc, /WeakMap|sharedObserver|observerPool/, "useImageIntent must pool a shared IntersectionObserver");

  const mediaReg = await import("../dashboard/frontend/src/services/media-registry.js");
  assert.equal(typeof mediaReg.subscribeMediaUrl, "function", "media-registry.js must export per-URL subscribeMediaUrl(url, listener)");
  const prevWindow = globalThis.window;
  try {
    globalThis.window = {};
    const urlA = "https://cdn.pitchapi.dev/images/9901.webp";
    const urlB = "https://cdn.pitchapi.dev/images/9902.webp";
    const targetA = `https://dngp6kh9jx2bl.cloudfront.net/data/sources/v2/images/${"a".repeat(64)}.webp`;
    let hitsA = 0;
    let hitsB = 0;
    const offA = mediaReg.subscribeMediaUrl(urlA, () => hitsA++);
    const offB = mediaReg.subscribeMediaUrl(urlB, () => hitsB++);
    mediaReg.acceptMediaPayload("/api/read/home", { media: { [urlA]: targetA } });
    assert.equal(hitsA, 1, "subscriber for changed URL A must fire once");
    assert.equal(hitsB, 0, "subscriber for unchanged URL B must NOT fire");
    offA();
    offB();
  } finally {
    globalThis.window = prevWindow;
  }
});

/* ---------------------------------------------------------------- Pillar 3 */

test("FM-3.1..3.3: progressive reveal without inert image lock, soft logo Link, and non-blocking ClubScoutProfile", () => {
  const wsSrc = read("src/components/PageWorkspace.jsx");
  assert.doesNotMatch(wsSrc, /prepareInitialPage\(/, "PageWorkspace must not gate main behind prepareInitialPage image-decode lock");
  assert.doesNotMatch(wsSrc, /\binert=\{/, "PageWorkspace must never set inert on <main>");
  assert.match(wsSrc, /performance\.mark\("vega:content"\)/, "PageWorkspace must preserve vega:content mark");
  assert.match(wsSrc, /measureContentReadyMs/, "PageWorkspace must preserve measureContentReadyMs");

  const headerSrc = read("src/components/SiteHeader.jsx");
  assert.doesNotMatch(headerSrc, /window\.location\.assign/, "SiteHeader logo must use soft Link navigation, never window.location.assign");
  assert.doesNotMatch(headerSrc, /setTimeout\([\s\S]*?assign/, "SiteHeader logo must not sleep 360ms before navigating");

  const layoutSrc = read("src/components/Layout.jsx");
  assert.doesNotMatch(layoutSrc, /<PageWorkspace[^>]*key=\{[^}]*(?:id|m)\b/, "Layout must not key PageWorkspace on entity id or match m");

  const clubSrc = read("src/components/ClubScoutProfile.jsx");
  assert.doesNotMatch(
    clubSrc,
    /state\.status\s*===\s*["']ready["']\s*&&\s*\(\s*pool\.status\s*!==\s*["']loading["']/,
    "ClubScoutProfile must render dossier immediately without blocking on useEuropePool",
  );
});

/* ---------------------------------------------------------------- Pillar 4 */

test("FM-4.1..4.2: DataProviders stays persistently mounted across routes, LoadingPage avoids duplicate manifest preload, aws-relational skips /api/status gate", () => {
  const providersSrc = read("app/providers.jsx");
  assert.doesNotMatch(
    providersSrc,
    /if\s*\(\s*SERVER_BOOTSTRAPPED_PATHS\.has\(normalized\)\s*&&\s*!home\s*&&\s*!scoped\s*\)\s*return\s+children/,
    "Providers must keep DataProviders mounted persistently instead of unmounting on home/entity transitions",
  );
  assert.match(providersSrc, /BootstrapSeed|bootstrapContext|setBootstrap/, "Providers must seed SSR bootstrap into persistent providers");

  const loadingSrc = read("src/components/LoadingPage.jsx");
  assert.doesNotMatch(loadingSrc, /preload\(apiUrl\(["']\/api\/dashboard\/manifest["']\)/, "LoadingPage must not emit mismatched manifest preload that causes duplicate 226 KB downloads");

  const footballSrc = read("src/hooks/FootballContext.jsx");
  assert.match(footballSrc, /storage\s*===\s*["']aws-relational["']/, "FootballContext must immediately resolve statusKnown/configured for aws-relational manifest");
});

test("FM-4.3: season_data cachedPart caches even when AbortSignal is provided, and resources keeps 4 compact-cohort entries", async () => {
  const seasonDataSrc = read("src/season_data.js");
  assert.doesNotMatch(seasonDataSrc, /if\s*\(\s*!signal\s*\)\s*\{[\s\S]{0,120}partCache/, "cachedPart must not bypass LRU cache when AbortSignal is passed");

  const resourcesSrc = read("src/services/resources.js");
  assert.match(resourcesSrc, /COMPACT_COHORT_LIMIT\s*=\s*4|compact-cohort:[\s\S]{0,200}4/, "resources.js must retain the last 4 compact-cohort entries");
});

test("FM-4.4: PlayersPage scopes compare cohort by position group and gates needsCohort on subject.role.group", () => {
  const playersSrc = read("src/views/PlayersPage.jsx");
  assert.doesNotMatch(playersSrc, /profileView\s*!==\s*["']compare["']/, "PlayersPage must NOT drop position group filter on Comparaison tab");
  assert.match(playersSrc, /subject\?\.role\?\.group/, "PlayersPage must scope and gate player cohort on subject?.role?.group");
});

test("FM-4.5: ClubsPage uses fixed CDN limit without layout gate, CompetitionEdition skips archived 404s, GlobalSearch defers nations, fixture preview supports archived", async () => {
  const clubsSrc = read("src/views/ClubsPage.jsx");
  assert.doesNotMatch(clubsSrc, /layout\.capacity\s*!=\s*null/, "ClubsPage must not gate initial /api/read/clubs fetch on layout DOM measurement");
  assert.doesNotMatch(clubsSrc, /limit:\s*pageSize/, "ClubsPage must send fixed CDN-friendly limit instead of viewport-dependent pageSize");

  const compSrc = read("src/components/CompetitionEdition.jsx");
  assert.match(compSrc, /pastSeason|isArchivedSeason|archiveSeason/, "CompetitionEdition must detect archived past seasons beyond openfootball history");

  const searchSrc = read("src/components/GlobalSearch.jsx");
  assert.match(searchSrc, /useNations\([^)]*(?:length\s*>=\s*2|trimmed\.length|query\.trim\(\)\.length)/, "GlobalSearch must defer /api/nations until user enters >= 2 chars");

  const { competitionFixturePreview } = await import("../dashboard/frontend/src/services/fixture-pages.js");
  const urls = [];
  const mockFetch = async (url) => {
    urls.push(String(url));
    return new Response(
      JSON.stringify({
        data: { matches: [{ id: "m_1", date: "2026-05-10" }] },
        pagination: { generation: "42", nextCursor: null },
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
  };
  await competitionFixturePreview(
    { league: "l_3FJFUl", season: "2025/2026", generation: "42", archived: true },
    { fetcher: mockFetch },
  );
  assert.equal(urls.length, 1, `Archived competitionFixturePreview must skip status=upcoming, called: ${urls.join(", ")}`);
  assert.match(urls[0], /status=played/);
});

/* ----------------------------------------------------- Review Hardening 5.x */

test("FM-5.1: ClubsPage has no dangling pageSize reference and renders cleanly in directory and club-detail modes", async () => {
  const clubsSrc = read("src/views/ClubsPage.jsx");
  assert.doesNotMatch(clubsSrc, /\bpageSize\b/, "ClubsPage must not reference removed pageSize variable");
  assert.match(clubsSrc, /capacity\s*=\s*DIRECTORY_PAGE_SIZE/, "ClubsPage must bind capacity to DIRECTORY_PAGE_SIZE");

  // Real React SSR render of ClubsPage in BOTH directory mode and entity (?id=t_41iFW3) mode.
  const { React, compile, renderToStaticMarkup } = await import("./support/render-component.mjs");
  let currentParams = new URLSearchParams();
  const FootballContext = React.createContext(null);
  const footballValue = {
    season: "2026/2027",
    seasons: ["2026/2027"],
    focus: "europe",
    compactMode: true,
    preferences: { homeCountry: "FR" },
    preferencesReady: true,
    manifest: {
      storage: "aws-relational",
      publicationVersion: "1",
      defaultSeason: "2026/2027",
      capabilities: { compactReads: { clubs: true }, versionedReads: { clubs: true } },
      competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
      seasons: [{ id: "2026/2027", chunks: [] }],
      clubCountries: { t_41iFW3: "FRA" },
    },
    data: {
      competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
      matches: [],
      fixtures: [],
    },
    competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
    catalog: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
    allCatalog: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
    seasonCompetitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
    href: (p) => p,
    setSeason: () => {},
    setFocus: () => {},
    refreshManifest: () => {},
  };
  const noopComp = ({ children }) => React.createElement("div", null, children);
  const esm = (val) => ({ __esModule: true, default: val });
  const mod = await compile("views/ClubsPage.jsx", {
    "next/navigation": { useSearchParams: () => currentParams },
    "next/link": esm(({ children, href }) => React.createElement("a", { href }, children)),
    "../components/Icon.jsx": esm(() => null),
    "../components/Layout.jsx": esm(({ children, title }) => React.createElement("main", null, React.createElement("h1", null, title), children)),
    "../components/ClubSkeleton.jsx": esm(() => React.createElement("div", { "data-skeleton": "club" })),
    "../components/CompetitionPicker.jsx": { CompetitionPicker: () => null },
    "../components/SeasonSelect.jsx": esm(() => null),
    "../components/SelectPill.jsx": esm(() => null),
    "../hooks/FootballContext.jsx": { FootballContext, useFootball: () => footballValue },
    "../components/UI.jsx": { Media: () => null, Pager: () => null, Empty: noopComp, Skeleton: () => null },
    "../components/ClubScoutProfile.jsx": esm(() => React.createElement("section", { "data-club-profile": "1" })),
    "../components/FantasyClubDashboard.jsx": esm(() => null),
    "../components/StandingsClubProfile.jsx": esm(() => null),
    "../components/ResearchUI.jsx": { ResearchLists: () => null, useHasSaved: () => false },
    "../hooks/useFantasySquads.js": esm(() => ({ hasFantasyPlayers: false })),
    "../components/PageFeedback.jsx": esm(() => null),
    "../hooks/usePreselect.js": { __esModule: true, default: () => {}, isPreselectCleared: () => false },
    "../services/preference-effects.js": { clubsCountry: (c) => (c === "FR" ? "FRA" : null) },
    "../services/club-fixtures.js": { fixtureClub: () => null },
    "../services/resources.js": { useResource: () => ({ value: null, loading: false, error: null }) },
    "../services/resource-bootstrap.js": { useResourceBootstrap: () => null },
    "../hooks/useCompactRead.js": esm(() => ({
      value: {
        data: {
          clubs: [{ id: "t_41iFW3", name: "Paris SG", league: "Ligue 1", country: "FRA", count: 10 }],
          facets: { countries: ["FRA"], competitionIds: ["l_3FJFUl"] },
        },
        pagination: { page: 1, pages: 1, total: 1 },
      },
      loading: false,
      error: null,
    })),
    "../hooks/useDebouncedValue.js": esm((v) => v),
    "../services/compact-reads.js": {
      compactGeneration: () => "1",
      compactQuery: () => "",
      compactScope: () => "all",
      directoryScopeIds: () => null,
    },
    "../services/publication-change.js": { isExplicitPublication: () => false },
    "../services/format.js": { normalizeText: (s) => String(s || "").toLowerCase(), number: (n) => String(n) },
    "../services/competition-selector.js": {
      countryLabel: (c) => c,
      competitionCountry: (c) => c.country,
      orderedCompetitions: (list) => list,
    },
  });
  const ClubsPage = mod.default;

  // 1. Directory mode (/clubs)
  currentParams = new URLSearchParams();
  const dirHtml = renderToStaticMarkup(React.createElement(ClubsPage));
  assert.match(dirHtml, /Paris SG/, "Directory mode must render clubs list cleanly");

  // 2. Entity mode (/clubs?id=t_41iFW3)
  currentParams = new URLSearchParams("id=t_41iFW3");
  const detailHtml = renderToStaticMarkup(React.createElement(ClubsPage));
  assert.ok(detailHtml.length > 0, "Club detail mode must render cleanly without ReferenceError");
});

test("FM-5.2: proxy.js excludes /data/*, preserves incoming 127.0.0.1 host on rewrite, and routes default-scope home/season-entity to ISR", async () => {
  const proxySrc = read("proxy.js");
  assert.match(proxySrc, /api\|data\|/, "proxy.js matcher must exclude /data/* API route handlers");
  assert.match(proxySrc, /new URL\(request\.url\)/, "proxy.js must derive rewrite/redirect URLs from request.url so --hostname 127.0.0.1 stays internal");

  const { compile } = await import("./support/render-component.mjs");
  const i18nConfig = await import("../dashboard/frontend/src/i18n/config.js");
  const homePrefs = await import("../dashboard/frontend/src/services/home-bootstrap-preferences.js");
  const NextResponseMock = {
    next: () => ({ headers: new Headers(), cookies: { set: () => {} } }),
    redirect: (url, status = 307) => ({
      status,
      headers: new Headers({ location: String(url) }),
      cookies: { set: () => {} },
    }),
    rewrite: (url) => ({
      status: 200,
      headers: new Headers({ "x-middleware-rewrite": String(url) }),
      cookies: { set: () => {} },
    }),
  };
  const { proxy, config } = await compile("../proxy.js", {
    "next/server": { NextResponse: NextResponseMock },
    "./src/i18n/config.js": i18nConfig,
    "./src/services/home-bootstrap-preferences.js": homePrefs,
  });

  const matcherRe = new RegExp(`^${config.matcher[0]}$`);
  assert.equal(matcherRe.test("/data/health"), false, "/data/health must NOT match proxy.js");
  assert.equal(matcherRe.test("/matchs"), true, "/matchs must match proxy.js");

  const makeReq = (rawUrl, { nextUrlHost = "localhost:3199", headers = {}, cookies = {} } = {}) => {
    const nextUrl = new URL(rawUrl);
    nextUrl.host = nextUrlHost;
    nextUrl.clone = () => new URL(nextUrl.href);
    return {
      url: rawUrl,
      nextUrl,
      headers: new Headers(headers),
      cookies: { get: (k) => (cookies[k] ? { value: cookies[k] } : undefined) },
    };
  };

  // Repro of --hostname 127.0.0.1 where request.nextUrl.host is localhost:3199 while request.url is 127.0.0.1:3199
  const res127 = proxy(makeReq("http://127.0.0.1:3199/matchs"));
  const rewrite127 = res127.headers.get("x-middleware-rewrite");
  assert.ok(rewrite127, "proxy must emit x-middleware-rewrite for /matchs");
  assert.equal(new URL(rewrite127).host, "127.0.0.1:3199", `rewrite must keep incoming 127.0.0.1:3199 host, got ${rewrite127}`);
  assert.equal(new URL(rewrite127).pathname, "/loc/fr/matchs");

  // Header logo / nav default scope home link hits ISR home/[country] instead of home-dynamic
  const resHomeScope = proxy(makeReq("http://127.0.0.1:3199/?season=2026%2F2027&focus=europe"));
  const homeRewrite = new URL(resHomeScope.headers.get("x-middleware-rewrite")).pathname;
  assert.match(homeRewrite, /^\/loc\/fr\/home\//, `default-scope home link should hit ISR home, got ${homeRewrite}`);

  // Season-scoped entity link hits ISR e/[id] instead of dynamic /d
  const resEntitySeason = proxy(makeReq("http://127.0.0.1:3199/joueurs?id=p_2e0FPo&season=2026%2F2027"));
  const entityRewrite = new URL(resEntitySeason.headers.get("x-middleware-rewrite")).pathname;
  assert.equal(entityRewrite, "/loc/fr/joueurs/e/p_2e0FPo~2026-2027");
});

test("FM-5.3: CompetitionEdition gates LeagueRoundCards on !pastSeason and LeagueRoundCards supports enabled flag", () => {
  const compSrc = read("src/components/CompetitionEdition.jsx");
  assert.match(
    compSrc,
    /!pastSeason[\s\S]{0,120}<LeagueRoundCards/,
    "CompetitionEdition must skip LeagueRoundCards on archived pastSeason to prevent 404 bursts",
  );
  const cardsSrc = read("src/components/LeagueRoundCards.jsx");
  assert.match(cardsSrc, /enabled\s*=\s*true/, "LeagueRoundCards must support an enabled guard");
});

test("FM-5.4: FootballContext percent-encodes filterSearchKey values so '&' in query is not truncated", () => {
  const src = read("src/hooks/FootballContext.jsx");
  const idx = src.indexOf("const filterSearchKey");
  assert.notEqual(idx, -1);
  const block = src.slice(idx, idx + 450);
  assert.match(
    block,
    /new URLSearchParams\(\)|encodeURIComponent/,
    "filterSearchKey must encode parameter values rather than raw `${key}=${value}` concatenation",
  );
});

test("FM-5.5: DetailsSeed seeds silently during render and notifies listeners in useLayoutEffect", async () => {
  const { seedDetails, subscribeDetails, notifyDetailsListeners, getCachedDetails } = await import(
    "../dashboard/frontend/src/i18n/details-registry.js"
  );
  let calls = 0;
  const unsub = subscribeDetails(() => {
    calls += 1;
  });
  try {
    const sample = { "test.key": "Hello" };
    seedDetails("de", sample, { silent: true });
    assert.equal(getCachedDetails("de"), sample);
    assert.equal(calls, 0, "silent seedDetails must NOT trigger synchronous listener notifications during render");
    notifyDetailsListeners();
    assert.equal(calls, 1, "notifyDetailsListeners must notify subscribed listeners in effect");
  } finally {
    unsub();
  }

  const seedSrc = read("src/components/DetailsSeed.jsx");
  assert.match(seedSrc, /silent:\s*true/, "DetailsSeed must call seedDetails with { silent: true } during render");
  assert.match(seedSrc, /useLayoutEffect/, "DetailsSeed must flush listener notifications inside useLayoutEffect");
});

test("FM-5.6: season_data cachedPart keeps upstream fetch alive if an unbounded caller shares it with an aborting caller", async () => {
  const src = read("src/season_data.js");
  assert.match(src, /unbounded/, "cachedPart must track unbounded (!signal) callers so signaled aborts cannot cancel them");

  const { loadSeason } = await import("../dashboard/frontend/src/season_data.js");
  let upstreamAborted = false;
  let resolveFetch;
  const mockFetcher = async (_url, init) => {
    init?.signal?.addEventListener("abort", () => {
      upstreamAborted = true;
    });
    const body = await new Promise((resolve) => {
      resolveFetch = resolve;
    });
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };
  const manifest = {
    storage: "aws-relational",
    seasons: [
      {
        id: "2026/2027",
        chunks: [{ leagueId: "l_1", sourceDigest: "digest-1", meta: { matchCount: 0, appearanceCount: 0 } }],
      },
    ],
  };
  const payload = {
    meta: { generation: "digest-1" },
    pagination: { generation: "digest-1", nextCursor: null },
    data: {
      competitions: [{ id: "l_1", name: "L1" }],
      teams: [],
      matches: [],
      appearances: [],
      fixtures: [],
      metrics: [],
    },
  };

  // Caller A: no AbortSignal (unbounded). Caller B: has AbortSignal and aborts before response resolves.
  const callerA = loadSeason(manifest, "2026/2027", mockFetcher, new Set(["l_1"]));
  const ctrlB = new AbortController();
  const callerB = loadSeason(manifest, "2026/2027", mockFetcher, new Set(["l_1"]), {
    signal: ctrlB.signal,
  });
  await new Promise((r) => setTimeout(r, 15));
  ctrlB.abort();
  await assert.rejects(callerB, (err) => err?.name === "AbortError");
  assert.equal(upstreamAborted, false, "Aborting signaled Caller B must NOT abort shared upstream fetch while unbounded Caller A awaits");
  resolveFetch(payload);
  const resA = await callerA;
  assert.equal(resA.competitions[0].id, "l_1");
});

test("FM-5.7: AccountEntry, AccountOnboarding, Archive, BackLink, and Consent normalize usePathname via publicPathname", () => {
  for (const rel of [
    "src/components/AccountEntry.jsx",
    "src/components/AccountOnboarding.jsx",
    "src/components/Archive.jsx",
    "src/components/BackLink.jsx",
    "src/components/Consent.jsx",
  ]) {
    const src = read(rel);
    assert.match(src, /publicPathname\s*\(\s*usePathname\s*\(\s*\)\s*\)/, `${rel} must normalize usePathname() via publicPathname()`);
  }
});

test("FM-5.9: I18nProvider respects document.cookie vega.lang over stale localStorage and guards setActiveLocale to browser", () => {
  const src = read("src/i18n/I18nProvider.jsx");
  assert.match(
    src,
    /typeof\s+window\s*!==\s*["']undefined["'][\s\S]{0,60}setActiveLocale/,
    "I18nProvider must guard initial setActiveLocale() behind typeof window !== 'undefined' to prevent SSR stream cross-contamination",
  );
  assert.match(
    src,
    /document\.cookie/,
    "I18nProvider must check document.cookie for vega.lang= so initialSource='route' does not let stale localStorage override a valid cookie",
  );
});

test("FM-5.10: app/providers.jsx mounts PreferencesSync, AccountSync, and AccountOnboarding ONLY when persistent === true", () => {
  const src = read("app/providers.jsx");
  assert.match(src, /persistent\s*&&\s*<PreferencesSync/, "PreferencesSync must mount only on persistent DataProviders");
  assert.match(src, /persistent\s*&&\s*<AccountSync/, "AccountSync must mount only on persistent DataProviders");
  assert.match(src, /persistent\s*&&\s*<AccountOnboarding/, "AccountOnboarding must mount only on persistent DataProviders");
});

test("FM-5.11: createIntentScheduler aborts cancelled hover prefetches and NavigationPrefetch bounds concurrency", async () => {
  const { createIntentScheduler } = await import("../dashboard/frontend/src/services/navigation-prefetch.js");
  let aborted = false;
  let release;
  const scheduler = createIntentScheduler((_item, { signal } = {}) => {
    signal?.addEventListener("abort", () => {
      aborted = true;
    });
    return new Promise((resolve) => {
      release = resolve;
    });
  });
  scheduler.add({ key: "player:1" });
  await new Promise((r) => setImmediate(r));
  scheduler.cancel("player:1");
  assert.equal(aborted, true, "Cancelling an active hover prefetch must abort its AbortSignal");
  release?.();

  const navPrefetchSrc = read("src/components/NavigationPrefetch.jsx");
  assert.match(navPrefetchSrc, /limit:\s*1/, "NavigationPrefetch should bound concurrent hover prefetch to 1");
});

test("FM-5.12: resources materializes cache.keys(), ClubsPage honors cleared preselect, FootballContext keeps lazy byAppearance, CalendarPage schedules clock wake-up", async () => {
  // 1. resources.js must materialize MapIterator to array before .filter() / .length / .shift()
  const resourcesSrc = read("src/services/resources.js");
  assert.match(
    resourcesSrc,
    /\[\.\.\.cache\.keys\(\)\]\s*\.filter/,
    "resources.js must materialize [...cache.keys()] into an array before calling .filter() / .length / .shift()",
  );

  // 2. ClubsPage must consult cleared preselection memory before applying initialCountry
  const preselectSrc = read("src/hooks/usePreselect.js");
  assert.match(preselectSrc, /export\s+function\s+isPreselectCleared/, "usePreselect.js must export isPreselectCleared(key)");
  const clubsSrc = read("src/views/ClubsPage.jsx");
  assert.match(clubsSrc, /isPreselectCleared\(\s*["']clubs["']\s*\)/, "ClubsPage must honor cleared preselection memory before initializing country");

  // 3. FootballContext must preserve lazy appearanceIndex() lookup in byAppearance getter for first-click openPerformance()
  const footballSrc = read("src/hooks/FootballContext.jsx");
  assert.match(
    footballSrc,
    /get\s+byAppearance\(\)\s*\{\s*return\s+appearanceIndex\(\);?\s*\}/,
    "byAppearance getter must return appearanceIndex() so first-click openPerformance() finds appearances on non-compact manifests",
  );

  // 4. CalendarPage must schedule a wake-up timeout for the next kickoff window boundary when idle
  const calSrc = read("src/components/CalendarPage.jsx");
  assert.match(calSrc, /wakeAt|nextWakeAt/, "CalendarPage useClock must accept a wake-up timestamp for upcoming kickoffs");
  assert.match(calSrc, /setTimeout\(update,/, "CalendarPage useClock must schedule a setTimeout wake-up before disabling interval");
});

test("FM-5.13: CalendarPage schedules Paris midnight wake-up and FootballContext preserves advanced URL filters across routes", () => {
  const calSrc = read("src/components/CalendarPage.jsx");
  assert.match(calSrc, /nextParisMidnightMs/, "CalendarPage must schedule a Paris midnight wake-up even when no match is upcoming");

  const footballSrc = read("src/hooks/FootballContext.jsx");
  const idx = footballSrc.indexOf("const filterSearchKey");
  assert.notEqual(idx, -1);
  const block = footballSrc.slice(idx, idx + 900);
  assert.doesNotMatch(
    block,
    /playerScope\s*\?\s*parseAdvanced\(scopedParams\)\s*:\s*EMPTY_ADVANCED/,
    "urlFilters must retain parseAdvanced(scopedParams) outside playerScope so href() carries advanced filters back to /joueurs",
  );
  assert.match(block, /advanced:\s*parseAdvanced\(scopedParams\)/, "urlFilters must always parse advanced query keys");
});

test("FM-5.14: cancelling hover prefetch aborts unused reads but preserves shared reads held by a mounted consumer", async () => {
  const navSrc = read("src/services/navigation-prefetch.js");
  assert.doesNotMatch(
    navSrc,
    /AbortSignal\.any/,
    "prefetchActor must not combine callerSignal into shared cache fetch via AbortSignal.any",
  );

  const { primeHeldResource } = await import("../dashboard/frontend/src/services/resources.js");
  assert.equal(typeof primeHeldResource, "function", "resources.js must export primeHeldResource");

  const { prefetchActor } = await import("../dashboard/frontend/src/services/navigation-prefetch.js");
  const { createResourceCache } = await import("../dashboard/frontend/src/services/resource-cache.js");
  const localCache = createResourceCache();

  // Case 1: Consumer subscribes before hover prefetch cancels -> shared read MUST NOT abort and resolves cleanly.
  let abortedWithConsumer = false;
  let finishRead1;
  const ctrl1 = new AbortController();
  const intent1 = {
    kind: "player",
    key: "actor:player:p_Ab12Cd:test1",
    params: { player: "p_Ab12Cd", generation: "7", leagues: "all", season: "2026/2027" },
    manifest: {},
  };
  const holdOn = (key, loader, { signal } = {}) => {
    if (!signal) return localCache.load(key, loader, { retain: true });
    const release = localCache.subscribe(key, () => {});
    const onAbort = () => release();
    signal.addEventListener("abort", onAbort, { once: true });
    return localCache.load(key, loader, { retain: false }).finally(() => {
      signal.removeEventListener("abort", onAbort);
      release();
    });
  };
  const prefetchPromise1 = prefetchActor(intent1, {
    cached: (k) => localCache.value(k),
    prime: holdOn,
    signal: ctrl1.signal,
    read: (_kind, _params, { signal } = {}) =>
      new Promise((resolve, reject) => {
        signal?.addEventListener("abort", () => {
          abortedWithConsumer = true;
          reject(new DOMException("Aborted", "AbortError"));
        });
        finishRead1 = () =>
          resolve({
            meta: { generation: "7" },
            pages: [{ meta: { actor: { kind: "player", id: "p_Ab12Cd" } } }],
          });
      }),
    merge: () => ({ meta: {}, ok: true }),
  });
  await new Promise((r) => setTimeout(r, 10));
  // Destination page mounts and subscribes to the same shared key before hover cancels.
  const snapshots = [];
  const unsubConsumer = localCache.subscribe(intent1.key, (s) => snapshots.push(s));
  ctrl1.abort();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(abortedWithConsumer, false, "Cancelling hover prefetch must NOT abort a read held by a mounted consumer");
  finishRead1();
  const value1 = await prefetchPromise1;
  assert.equal(value1.ok, true);
  assert.equal(snapshots.at(-1)?.value?.ok, true);
  unsubConsumer();

  // Case 2: No other consumer subscribed -> cancelling hover prefetch MUST abort the unused upstream read.
  let abortedWithoutConsumer = false;
  const ctrl2 = new AbortController();
  const intent2 = { ...intent1, key: "actor:player:p_Ab12Cd:test2" };
  const prefetchPromise2 = prefetchActor(intent2, {
    cached: (k) => localCache.value(k),
    prime: holdOn,
    signal: ctrl2.signal,
    read: (_kind, _params, { signal } = {}) =>
      new Promise((_resolve, reject) => {
        signal?.addEventListener("abort", () => {
          abortedWithoutConsumer = true;
          reject(new DOMException("Aborted", "AbortError"));
        });
      }),
    merge: () => ({ meta: {} }),
  }).catch(() => {});
  await new Promise((r) => setTimeout(r, 10));
  ctrl2.abort();
  await prefetchPromise2;
  assert.equal(abortedWithoutConsumer, true, "Cancelling hover prefetch with no other consumer must abort upstream read");
});

test("FM-5.15: force-static ISR entity routes preserve entity identity from pathname and PageWorkspace retains server-home-loader for mismatch fallback", async () => {
  const routeData = await import("../dashboard/frontend/src/services/route-data.js");
  assert.equal(typeof routeData.routeEntitySegment, "function", "route-data.js must export routeEntitySegment()");
  assert.equal(typeof routeData.routeHomeSegment, "function", "route-data.js must export routeHomeSegment()");
  assert.deepEqual(routeData.routeEntitySegment("/loc/fr/joueurs/e/p_2e0FPo"), { id: "p_2e0FPo", season: "" });
  assert.deepEqual(routeData.routeEntitySegment("/loc/en/clubs/e/t_41iFW3~2026-2027"), { id: "t_41iFW3", season: "2026/2027" });
  assert.equal(routeData.routeEntitySegment("/loc/fr/joueurs"), null);
  assert.deepEqual(routeData.routeHomeSegment("/loc/fr/home/FR~europe~2026-2027"), { focus: "europe", season: "2026/2027" });

  const providersSrc = read("app/providers.jsx");
  assert.match(providersSrc, /routeEntitySegment/, "app/providers.jsx must recognize ISR /e/[id] routes without relying on useSearchParams()");

  const footballSrc = read("src/hooks/FootballContext.jsx");
  assert.match(footballSrc, /routeEntitySegment/, "FootballContext must fall back to routeEntitySegment(rawPathname) when useSearchParams is empty on force-static SSR");
  assert.match(footballSrc, /\bentityId\b/, "FootballContext must expose entityId for entity views");

  for (const rel of ["src/views/PlayersPage.jsx", "src/views/ClubsPage.jsx", "src/views/MatchesPage.jsx"]) {
    assert.match(read(rel), /f\.entityId/, `${rel} must fall back to f.entityId when searchParams is empty during force-static SSR`);
  }

  const workspaceSrc = read("src/components/PageWorkspace.jsx");
  assert.match(workspaceSrc, /className="server-home-loader"/, "PageWorkspace must retain .server-home-loader outside <main> for data-home-bootstrap-mismatch");
});
