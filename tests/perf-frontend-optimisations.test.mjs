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

test("FM-1.3: /i18n/:path* has long immutable Cache-Control and consent region is cached client-side", async () => {
  const nextConfig = (await import("../dashboard/frontend/next.config.mjs")).default;
  const headerRules = await nextConfig.headers();
  const i18nRule = headerRules.find((rule) => rule.source === "/i18n/:path*");
  assert.ok(i18nRule, "next.config.mjs must configure headers for /i18n/:path*");
  const cc = i18nRule.headers.find((h) => h.key.toLowerCase() === "cache-control")?.value || "";
  assert.match(cc, /max-age=31536000/, `Expected 1-year max-age on /i18n/:path*, got: ${cc}`);
  assert.match(cc, /immutable/, `Expected immutable on /i18n/:path*, got: ${cc}`);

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
  const detailsSrc = read("src/i18n/details-client.js");
  assert.match(detailsSrc, /numberFormatCache|Intl\.NumberFormat/, "details-client.js must cache Intl.NumberFormat instances");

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
