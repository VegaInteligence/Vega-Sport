/**
 * Red-before-code regression tests for Site Optimizations (Lots 1, 2 & 3).
 * Failure modes documented in docs/audits/2026-12-05/site-optimizations-failure-modes.md.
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

/* ----------------------------------------------------------- Lot 1: OPT-1A */

test("OPT-1A: pure formatters live in src/i18n/formatters.js with zero details-fr import, and pure callers switch to it", async () => {
  assert.equal(exists("src/i18n/formatters.js"), true, "src/i18n/formatters.js must exist");
  const fmtSrc = read("src/i18n/formatters.js");
  assert.doesNotMatch(fmtSrc, /details-fr|details-client|details-registry/, "formatters.js must not import detail dictionaries");

  const fmt = await import("../dashboard/frontend/src/i18n/formatters.js");
  for (const fn of [
    "normalizeSpaces",
    "formatNumberCached",
    "formatLocalizedNumber",
    "formatClock",
    "formatLocalizedDate",
    "formatShortDate",
    "formatShortIsoDate",
    "localizeResultLetter",
    "visitorTimeZone",
    "useVisitorTimeZone",
  ]) {
    assert.equal(typeof fmt[fn], "function", `formatters.js must export ${fn}`);
  }
  assert.equal(fmt.formatLocalizedNumber(12.34, 1, "en-GB"), "12.3");
  assert.equal(fmt.formatLocalizedNumber(12.34, 1, "fr-FR"), "12,3");
  assert.equal(fmt.localizeResultLetter("V", "en"), "W");
  assert.equal(fmt.localizeResultLetter("D", "en"), "L");
  assert.equal(fmt.localizeResultLetter("N", "en"), "D");
  assert.equal(fmt.localizeResultLetter("V", "fr"), "V");
  assert.equal(fmt.formatShortIsoDate("2026-11-18", "en-GB"), "18 Nov 2026");

  // Backwards compatibility: details-client.js still re-exports the formatters
  const detailsClient = await import("../dashboard/frontend/src/i18n/details-client.js");
  assert.equal(detailsClient.formatLocalizedNumber, fmt.formatLocalizedNumber);
  assert.equal(detailsClient.formatClock, fmt.formatClock);
  assert.equal(detailsClient.localizeResultLetter, fmt.localizeResultLetter);

  // Pure-formatter-only components no longer import details-client.js
  for (const rel of [
    "src/views/PlayerMatchesPage.jsx",
    "src/components/CompetitionHighlights.jsx",
    "src/components/PlayerSimilarity.jsx",
    "src/components/PlayerPresenceCard.jsx",
    "src/components/PointsRace.jsx",
    "src/components/PlayerCareerStats.jsx",
  ]) {
    const src = read(rel);
    assert.doesNotMatch(src, /from\s+["'][^"']*details-client\.js["']/, `${rel} should import pure formatters from formatters.js`);
    assert.match(src, /from\s+["'][^"']*i18n\/formatters\.js["']/, `${rel} must import from src/i18n/formatters.js`);
  }
});

/* ----------------------------------------------------------- Lot 1: OPT-1B */

test("OPT-1B: layout.jsx drops competition-selector.css & research.css while preserving national flags and research-toast", () => {
  const layout = read("app/(locale)/loc/[lang]/layout.jsx");
  assert.doesNotMatch(layout, /competition-selector\.css/, "layout.jsx must not globally import competition-selector.css");
  assert.doesNotMatch(layout, /research\.css/, "layout.jsx must not globally import research.css");
  assert.equal(exists("src/national-flags.css"), true, "src/national-flags.css must hold global flag styles");
  assert.match(read("src/national-flags.css"), /\.fi\.national-flag/, "national-flags.css must style .fi.national-flag");
  assert.match(layout, /national-flags\.css/, "layout.jsx must import lightweight national-flags.css");

  // Extracted heavy analysis sections
  assert.equal(exists("src/match-analysis.css"), true, "src/match-analysis.css must be extracted from analysis.css");
  assert.equal(exists("src/player-performance.css"), true, "src/player-performance.css must be extracted from analysis.css");
  const analysisBytes = Buffer.byteLength(read("src/analysis.css"), "utf8");
  assert.ok(analysisBytes < 40_000, `analysis.css should shrink below 40 KB after extraction (got ${analysisBytes} B)`);

  // Owning Next.js routes import their scoped stylesheets
  assert.match(read("app/(locale)/loc/[lang]/competitions/page.jsx"), /competition-selector\.css/);
  assert.match(read("app/(locale)/loc/[lang]/nations/page.jsx"), /competition-selector\.css/);
  assert.match(read("app/(locale)/loc/[lang]/nations/page.jsx"), /research\.css/);
  assert.match(read("app/(locale)/loc/[lang]/joueurs/page.jsx"), /research\.css/);
  assert.match(read("app/(locale)/loc/[lang]/matchs/e/[id]/page.jsx"), /match-analysis\.css/);
  assert.match(read("src/components/PlayerDetails.jsx"), /player-performance\.css/);
  // .research-toast stays globally available via ResearchContext / styles.css
  const toastAvailable =
    /\.research-toast\b/.test(read("src/styles.css")) ||
    /research-toast\.css/.test(read("src/hooks/ResearchContext.jsx"));
  assert.equal(toastAvailable, true, ".research-toast must remain styled globally");
});

/* ----------------------------------------------------------- Lot 1: OPT-1C */

test("OPT-1C: Media/DirectMediaImage/ApiImage support priority for LCP images without changing default lazy loading", () => {
  const uiSrc = read("src/components/UI.jsx");
  assert.match(uiSrc, /priority\s*=\s*false/, "Media must default priority to false");
  assert.match(uiSrc, /priority=\{priority\}/, "Media must forward priority to MediaSource / MediaImage");

  const directSrc = read("src/components/DirectMediaImage.jsx");
  assert.match(directSrc, /priority\s*=\s*false/, "DirectMediaImage must accept priority prop");
  assert.match(directSrc, /loading=\{priority\s*\?\s*"eager"\s*:\s*"lazy"\}/, "DirectMediaImage must switch loading based on priority");
  assert.match(directSrc, /fetchPriority=\{priority\s*\?\s*"high"\s*:\s*undefined\}/, "DirectMediaImage must set fetchPriority='high' when priority is true");

  const apiImgSrc = read("src/components/ApiImage.jsx");
  assert.match(apiImgSrc, /priority\s*=\s*false/, "ApiImage must accept priority prop");
  assert.match(apiImgSrc, /fetchPriority=\{priority\s*\?\s*"high"\s*:\s*undefined\}/, "ApiImage must set fetchPriority='high' when priority is true");

  // Primary above-the-fold hero images pass priority
  assert.match(read("src/components/PlayerScoutRail.jsx"), /season-player-portrait[\s\S]{0,120}\bpriority\b/);
  assert.match(read("src/components/MatchDetail.jsx"), /match\.home\.imageUrl[\s\S]{0,80}\bpriority\b/);
  assert.match(read("src/components/MatchDetail.jsx"), /match\.away\.imageUrl[\s\S]{0,80}\bpriority\b/);
  assert.match(read("src/components/HomePlayers.jsx"), /PlayerOfTheWeek[\s\S]*?<Media[\s\S]{0,200}\bpriority\b/);
});

/* ----------------------------------------------------------- Lot 1: OPT-1D */

test("OPT-1D: safe-card-image allowlists origins and blocks SSRF; CSP supports opt-in CSP_ENFORCE without breaking Report-Only default", async () => {
  assert.equal(exists("src/server/safe-card-image.js"), true, "src/server/safe-card-image.js must exist");
  const mod = await import("../dashboard/frontend/src/server/safe-card-image.js");
  assert.equal(typeof mod.isAllowedCardImageUrl, "function");
  assert.equal(typeof mod.fetchCardImageDataUrl, "function");

  const env = {
    NEXT_PUBLIC_API_ORIGIN: "https://cdn.example.test",
    NEXT_PUBLIC_SITE_URL: "https://site.example.test",
  };
  assert.equal(mod.isAllowedCardImageUrl("https://cdn.example.test/data/sources/v2/images/a.png", env), true);
  assert.equal(mod.isAllowedCardImageUrl("https://dngp6kh9jx2bl.cloudfront.net/data/sources/v2/images/a.png", env), true);
  assert.equal(mod.isAllowedCardImageUrl("https://site.example.test/branding/vega/icon-dark.svg", env), true);

  // Blocked URLs (SSRF / arbitrary origin / non-HTTPS / credentials / traversal)
  for (const bad of [
    "",
    null,
    "http://cdn.example.test/a.png",
    "https://169.254.169.254/latest/meta-data/",
    "https://evil.example/a.png",
    "https://user:pass@cdn.example.test/a.png",
    "https://cdn.example.test/../../etc/passwd",
    "file:///etc/passwd",
  ]) {
    assert.equal(mod.isAllowedCardImageUrl(bad, env), false, `Must reject ${JSON.stringify(bad)}`);
  }

  // Both routes use the shared helper
  assert.match(read("app/api/og/route.jsx"), /safe-card-image\.js/);
  assert.match(read("app/api/rapport/image/route.jsx"), /safe-card-image\.js/);

  // CSP enforcement toggle
  const { securityHeaders } = await import("../dashboard/frontend/security-headers.mjs");
  const defaultHeaders = Object.fromEntries(
    securityHeaders({ NODE_ENV: "production" }).map(({ key, value }) => [key, value]),
  );
  // Security port of 10 Dec 2026: by default only what cannot break a page blocks; the script policy stays Report-Only.
  assert.equal(defaultHeaders["Content-Security-Policy"], "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'", "Default blocks only the directives that cannot break a page");
  assert.doesNotMatch(defaultHeaders["Content-Security-Policy"], /script-src|default-src/, "The script policy must remain Report-Only");
  assert.match(defaultHeaders["Content-Security-Policy-Report-Only"], /script-src/);

  const enforcedHeaders = Object.fromEntries(
    securityHeaders({ NODE_ENV: "production", CSP_ENFORCE: "1" }).map(({ key, value }) => [key, value]),
  );
  assert.ok(enforcedHeaders["Content-Security-Policy"], "CSP_ENFORCE=1 must emit active Content-Security-Policy");
  assert.equal(enforcedHeaders["Content-Security-Policy-Report-Only"], undefined, "CSP_ENFORCE=1 must not duplicate Report-Only");
});

/* ----------------------------------------------------------- Lot 2: OPT-2A */

test("OPT-2A: FootballContext exports focused sub-contexts (Data, Filter, UI) while preserving useFootball()", () => {
  const src = read("src/hooks/FootballContext.jsx");
  for (const symbol of [
    "FootballDataContext",
    "FootballFilterContext",
    "FootballUIContext",
    "useFootballData",
    "useFootballFilters",
    "useFootballUI",
  ]) {
    assert.match(src, new RegExp(`export\\s+(?:const|function)\\s+${symbol}\\b`), `FootballContext.jsx must export ${symbol}`);
  }
  assert.match(src, /<FootballDataContext\.Provider/, "Must provide FootballDataContext");
  assert.match(src, /<FootballFilterContext\.Provider/, "Must provide FootballFilterContext");
  assert.match(src, /<FootballUIContext\.Provider/, "Must provide FootballUIContext");
  // Layout uses narrow hooks where possible
  const layoutSrc = read("src/components/Layout.jsx");
  assert.match(layoutSrc, /useFootballUI|useFootballData/, "Layout should leverage split Football sub-contexts");
});

/* ----------------------------------------------------------- Lot 2: OPT-2B */

test("OPT-2B: activeLocale drives number/date/currency formatters across languages while preserving fr-FR defaults and Paris calendar days", async () => {
  const engine = await import("../dashboard/frontend/src/i18n/engine.js");
  assert.equal(typeof engine.activeLocale, "function", "engine.js must export activeLocale()");
  const model = await import("../dashboard/frontend/src/model.js");
  const fmtSvc = await import("../dashboard/frontend/src/services/format.js");
  const fixtures = await import("../dashboard/frontend/src/services/fixtures.js");
  const bio = await import("../dashboard/frontend/src/services/player-bio.js");
  const replacements = await import("../dashboard/frontend/src/services/player-replacements.js");
  const market = await import("../dashboard/frontend/src/services/player-market-values.js");

  try {
    // Default French preserved
    engine.setActiveLocale("fr");
    assert.equal(engine.activeLocale(), "fr-FR");
    assert.equal(model.formatNumber(12.5, 1), "12,5");
    assert.match(bio.marketValueLabel(5_500_000), /5,5\s*M€/);
    assert.equal(fixtures.parisDay("2026-11-18T23:30:00Z"), "2026-11-19");

    // Switching to English updates service formatters dynamically
    engine.setActiveLocale("en");
    assert.equal(engine.activeLocale(), "en-GB");
    assert.equal(model.formatNumber(12.5, 1), "12.5");
    assert.match(bio.marketValueLabel(5_500_000), /5\.5\s*M€/);
    assert.match(replacements.money(5_500_000), /5\.5\s*M€/);
    assert.match(fmtSvc.date("2026-11-18"), /Nov/);
    assert.match(fixtures.dayLabel("2026-11-18"), /November/);
    assert.match(market.marketValue(12_500_000), /12\.5/);
    // parisDay MUST remain fixed on Europe/Paris even in English
    assert.equal(fixtures.parisDay("2026-11-18T23:30:00Z"), "2026-11-19");
  } finally {
    engine.setActiveLocale("fr");
  }

  // Kickoff UI components hook into visitor timezone
  assert.match(read("src/components/CalendarPage.jsx"), /useVisitorTimeZone/);
  assert.match(read("src/components/MatchNav.jsx"), /useVisitorTimeZone/);
  assert.match(read("src/components/UpcomingMatches.jsx"), /useVisitorTimeZone/);
});

/* ----------------------------------------------------------- Lot 2: OPT-2C */

test("OPT-2C: preferences.homePriority is wired into OverviewPage, home-bootstrap-preferences, and proxy.js", async () => {
  const hb = await import("../dashboard/frontend/src/services/home-bootstrap-preferences.js");
  assert.equal(hb.DEFAULT_HOME_STATE.preferences.homePriority, "");
  assert.equal(hb.normalizeHomeState({}).preferences.homePriority, "");
  assert.equal(hb.normalizeHomeState({ preferences: { homePriority: "importance" } }).preferences.homePriority, "importance");
  assert.equal(hb.normalizeHomeState({ preferences: { homePriority: "location" } }).preferences.homePriority, "location");
  assert.equal(hb.normalizeHomeState({ preferences: { homePriority: "bogus" } }).preferences.homePriority, "");

  const overviewSrc = read("src/views/OverviewPage.jsx");
  assert.match(overviewSrc, /priorityOf\(\s*f\.preferences\?\.homePriority\s*\)/, "OverviewPage must apply priorityOf(f.preferences?.homePriority)");
  assert.doesNotMatch(overviewSrc, /priority:\s*HOME_PRIORITY\b/, "OverviewPage must not hardcode priority: HOME_PRIORITY");
  assert.doesNotMatch(overviewSrc, /priority=\{HOME_PRIORITY\}/, "OverviewPage must not hardcode priority={HOME_PRIORITY}");

  const proxySrc = read("proxy.js");
  assert.match(proxySrc, /p\.homePriority/, "proxy.js must check homePriority for ISR vs home-dynamic routing");
});

/* ----------------------------------------------------------- Lot 3: OPT-3A */

test("OPT-3A: directory-bootstrap & directory-route provide SSR+ISR hydration for the 6 strategic directory pages", async () => {
  assert.equal(exists("src/server/directory-bootstrap.js"), true, "src/server/directory-bootstrap.js must exist");
  assert.equal(exists("src/server/directory-route.jsx"), true, "src/server/directory-route.jsx must exist");

  const { prepareDirectoryBootstrap } = await import(
    "../dashboard/frontend/src/server/directory-bootstrap.js"
  );
  const manifest = {
    storage: "aws-relational",
    publicationVersion: "99",
    retrievedAt: "2026-12-05T12:00:00Z",
    defaultSeason: "2026/2027",
    capabilities: {
      compactReads: { home: true, player: true, club: true, players: true, clubs: true },
      cupWorkerIndex: true,
      boundedArchive: true,
    },
    competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
    seasons: [{ id: "2026/2027", chunks: [] }],
  };

  // Power Ranking bootstrap seeds exact useWholeRanking (/api/rankings/level, normalized) + useClubRanking keys
  const prBoot = await prepareDirectoryBootstrap(
    "power-ranking",
    async (url) => {
      if (url.startsWith("/api/dashboard/manifest")) return manifest;
      if (url.startsWith("/api/rankings/level?")) {
        return {
          total: 100,
          position: null,
          rows: [{ rank: 1, positionRank: 1, positionKey: "winger", playerId: "p_111111", name: "Test" }],
        };
      }
      if (url.startsWith("/api/rankings/power?") && url.includes("kind=clubs")) {
        return { rows: [{ rank: 1, teamId: "t_111111", name: "PSG" }] };
      }
      assert.fail(`Unexpected power-ranking bootstrap URL: ${url}`);
    },
    1700000000000,
  );
  assert.ok(prBoot?.resources?.manifest);
  assert.ok(prBoot.resources["power-ranking:all:2026/2027:men:all:1"]);
  assert.equal(prBoot.resources["power-ranking:all:2026/2027:men:all:1"].rows[0].role, "winger");
  assert.equal(prBoot.resources["power-ranking:all:2026/2027:men:all:1"].rows[0].roleRank, 1);
  assert.ok(prBoot.resources["power-ranking:clubs:2026/2027"]);

  // Ballon d'Or bootstrap seeds exact useBallonDorRanking (/api/rankings/award, falling back to /api/rankings/level) + useBreakouts keys
  const bdBoot = await prepareDirectoryBootstrap(
    "classement-joueurs",
    async (url) => {
      if (url.startsWith("/api/dashboard/manifest")) return manifest;
      if (url.startsWith("/api/rankings/award?")) return { rows: [{ rank: 1, playerId: "p_111111", score: 82.4 }] };
      if (url.startsWith("/api/rankings/breakouts?")) return { rows: [{ rank: 1, playerId: "p_222222", percentile: 92 }] };
      assert.fail(`Unexpected classement-joueurs bootstrap URL: ${url}`);
    },
    1700000000000,
  );
  assert.ok(bdBoot.resources["power-ranking:players:2026/2027"]);
  assert.equal(bdBoot.resources["power-ranking:players:2026/2027"][0].score, 82.4);
  assert.ok(bdBoot.resources["power-ranking:breakouts:2026/2027"]);
  assert.equal(bdBoot.resources["power-ranking:breakouts:2026/2027"][0].score, 92);

  // Ballon d'Or bootstrap falls back cleanly to /api/rankings/level when /api/rankings/award returns 404 (null)
  const bdFallback = await prepareDirectoryBootstrap(
    "classement-joueurs",
    async (url) => {
      if (url.startsWith("/api/dashboard/manifest")) return manifest;
      if (url.startsWith("/api/rankings/award?")) return null;
      if (url.startsWith("/api/rankings/level?")) return { rows: [{ rank: 1, playerId: "p_fallback", score: 77.1 }] };
      if (url.startsWith("/api/rankings/breakouts?")) return null;
      assert.fail(`Unexpected fallback URL: ${url}`);
    },
    1700000000000,
  );
  assert.equal(bdFallback.resources["power-ranking:players:2026/2027"][0].playerId, "p_fallback");

  // Nations bootstrap seeds exact nations:<season> key
  const natBoot = await prepareDirectoryBootstrap(
    "nations",
    async (url) => {
      if (url.startsWith("/api/dashboard/manifest")) return manifest;
      if (url.startsWith("/api/nations")) return { data: { nations: [{ id: "t_fra001", name: "France" }] } };
      return null;
    },
    1700000000000,
  );
  assert.deepEqual(natBoot.resources["nations:2026/2027"], { nations: [{ id: "t_fra001", name: "France" }] });

  // Competitions bootstrap seeds cup-worker-index
  const compBoot = await prepareDirectoryBootstrap(
    "competitions",
    async (url) => {
      if (url.startsWith("/api/dashboard/manifest")) return manifest;
      if (url.startsWith("/api/cup-index")) return { competitions: [{ id: "cup:fr" }] };
      return null;
    },
    1700000000000,
  );
  assert.ok(compBoot.resources["cup-worker-index"]);

  // Archives bootstrap seeds archive:indexes:<generation>
  const archBoot = await prepareDirectoryBootstrap(
    "archives",
    async (url) => {
      if (url.startsWith("/api/dashboard/manifest")) return manifest;
      if (url.includes("kind=results")) return { seasons: [{ id: "1998/1999", matches: 380 }] };
      if (url.includes("kind=goals")) return { seasons: [{ id: "1998/1999", goals: 900 }] };
      return null;
    },
    1700000000000,
  );
  assert.ok(Array.isArray(archBoot.resources["archive:indexes:99"]));

  // Graceful fallback on API failure (never throws during offline build or outage)
  const failed = await prepareDirectoryBootstrap("nations", async () => {
    throw new Error("offline");
  });
  assert.equal(failed, null);

  // All 6 page.jsx routes render through directory-route.jsx while keeping revalidate = 300 and zero cookies()/headers()
  for (const route of ["power-ranking", "classement-joueurs", "competitions", "nations", "matchs", "archives"]) {
    const src = read(`app/(locale)/loc/[lang]/${route}/page.jsx`);
    assert.match(src, /export const dynamic = "force-static";/, `${route}/page.jsx must declare force-static to prevent useSearchParams SSR bailout`);
    assert.match(src, /export const revalidate = 300;/, `${route}/page.jsx must keep ISR revalidate = 300`);
    assert.match(src, /renderDirectoryRoute/, `${route}/page.jsx must SSR via renderDirectoryRoute`);
    assert.doesNotMatch(src, /next\/headers|cookies\(|headers\(/, `${route}/page.jsx must stay static/ISR`);
  }
});

/* ----------------------------------------------------------- Lot 3: OPT-3B */

test("OPT-3B: buildSitemapEntries and app/sitemap.js include competitions, nations, and featured matches", async () => {
  const { buildSitemapEntries } = await import("../dashboard/frontend/src/server/seo.js");
  const entries = buildSitemapEntries({
    baseUrl: "https://site.test",
    clubs: [{ id: "t_0tnX1I" }],
    players: [{ id: "p_2e0FPo" }],
    competitions: [{ id: "l_3FJFUl" }, { id: "bad_id" }],
    nations: [{ id: "t_v0000012" }, { id: "t_0tnX1I" }],
    matches: [{ id: "m_8kQ2pL" }, { id: "invalid" }],
  });
  const urls = entries.map((e) => e.url);
  assert.ok(urls.includes("https://site.test/competitions?id=l_3FJFUl"), "sitemap must include competitions");
  assert.ok(urls.includes("https://site.test/nations?id=t_v0000012"), "sitemap must include nations");
  assert.ok(urls.includes("https://site.test/matchs?id=m_8kQ2pL"), "sitemap must include matches");
  assert.ok(!urls.some((u) => u.includes("bad_id") || u.includes("invalid")), "sitemap must filter invalid IDs");

  const sitemapSrc = read("app/sitemap.js");
  assert.match(sitemapSrc, /competitions/, "app/sitemap.js must pass competitions");
  assert.match(sitemapSrc, /nations/, "app/sitemap.js must pass nations");
  assert.match(sitemapSrc, /matches/, "app/sitemap.js must pass matches");
});

/* ----------------------------------------------------------- Lot 3: OPT-3C */

test("OPT-3C: brand-config.js centralizes SITE_URL, SITE_HOST, and BRAND_NAME across layout, SEO, cards, and legal", async () => {
  assert.equal(exists("src/brand-config.js"), true, "src/brand-config.js must exist");
  const brand = await import("../dashboard/frontend/src/brand-config.js");
  assert.equal(brand.SITE_URL, "https://vegasport.vercel.app");
  assert.equal(brand.SITE_HOST, "vegasport.vercel.app");
  assert.equal(brand.BRAND_NAME, "Vega Intelligence");
  assert.equal(brand.BRAND_PRODUCT_NAME, "Vega Sport");
  assert.equal(typeof brand.resolveSiteUrl, "function");
  assert.equal(brand.resolveSiteUrl({ NEXT_PUBLIC_SITE_URL: "https://radiansport.com/" }), "https://radiansport.com");

  const seo = await import("../dashboard/frontend/src/server/seo.js");
  assert.equal(seo.SITE_URL, brand.SITE_URL);
  assert.equal(seo.websiteJsonLd("en").inLanguage, "en-GB");
  assert.equal(seo.websiteJsonLd("fr").inLanguage, "fr-FR");
  assert.equal(seo.websiteJsonLd().inLanguage, "fr-FR");

  for (const rel of [
    "app/(locale)/loc/[lang]/layout.jsx",
    "src/server/seo.js",
    "src/server/og-cards.jsx",
    "src/server/report-cards.jsx",
    "src/services/reports.js",
    "src/views/LegalPage.jsx",
    "src/content/legal-terms.jsx",
    "src/content/legal-privacy.jsx",
    "src/content/legal-sale.jsx",
  ]) {
    const src = read(rel);
    assert.match(src, /brand-config\.js/, `${rel} must import centralized brand-config.js`);
    assert.doesNotMatch(src, /vegasport\.vercel\.app/, `${rel} must not hardcode vegasport.vercel.app`);
  }

  // layout.jsx twitter.title uses localized title instead of hardcoded brand string
  assert.doesNotMatch(
    read("app/(locale)/loc/[lang]/layout.jsx"),
    /twitter:\s*\{[\s\S]*?title:\s*"Vega Intelligence"/,
    "layout.jsx twitter.title must use localized title",
  );
});
