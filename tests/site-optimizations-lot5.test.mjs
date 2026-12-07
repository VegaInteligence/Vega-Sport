/**
 * Red-before-code regression tests for Site Optimizations Lot 5 (OPT-5A..OPT-5F).
 * Failure modes documented in docs/audits/2026-12-07/site-optimizations-lot5-failure-modes.md.
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

const FRONTEND = path.resolve("dashboard/frontend");
const read = (rel) => fs.readFileSync(path.join(FRONTEND, rel), "utf8");
const exists = (rel) => fs.existsSync(path.join(FRONTEND, rel));
const sizeOf = (rel) => fs.statSync(path.join(FRONTEND, rel)).size;

/* ----------------------------------------------------------- OPT-5A */

test("OPT-5A: slimBootstrapManifest slashes SSR manifest >=60%, preserves active season & favourites, and deduplicates compact-catalogue", async () => {
  const { slimBootstrapManifest, resolveBootstrapResource } = await import(
    "../dashboard/frontend/src/services/bootstrap-manifest.js"
  );
  const { prepareHomeBootstrap } = await import(
    "../dashboard/frontend/src/server/home-bootstrap.js"
  );
  const { prepareDirectoryBootstrap } = await import(
    "../dashboard/frontend/src/server/directory-bootstrap.js"
  );

  // Build a realistic 6-season x 140-league + 2500 clubCountries manifest
  const leagueIds = Array.from({ length: 140 }, (_, i) =>
    i === 0 ? "l_3FJFUl" : `l_${String(i).padStart(6, "0")}`,
  );
  const makeChunks = (seasonId) =>
    leagueIds.map((leagueId) => ({
      leagueId,
      sourceDigest: `sha256-${seasonId}-${leagueId}-0123456789abcdef0123456789abcdef`,
      meta: {
        matchCount: 306,
        expectedFinishedMatches: 306,
        collectedMatches: 306,
        teamCount: 18,
        retrievedAt: "2026-12-07T06:00:00.000Z",
        startDate: `${seasonId.slice(0, 4)}-08-15`,
        endDate: `${seasonId.slice(5)}-05-25`,
      },
    }));
  const clubCountries = Object.fromEntries(
    Array.from({ length: 2500 }, (_, i) => [`t_${String(i).padStart(6, "0")}`, i % 2 ? "FRA" : "ENG"]),
  );
  clubCountries.t_fav001 = "ESP";
  const fullManifest = {
    schemaVersion: 5,
    storage: "aws-relational",
    publicationVersion: "pub-500",
    defaultSeason: "2026/2027",
    retrievedAt: "2026-12-07T06:00:00Z",
    publishedAt: "2026-12-07T06:00:00Z",
    capabilities: {
      compactReads: { home: true, "home-local": true, clubs: true, players: true },
      versionedReads: { home: true, "home-local": true, clubs: true, players: true },
      resolvedMedia: true,
    },
    competitions: leagueIds.map((id, i) => ({
      id,
      name: i === 0 ? "Ligue 1" : `League ${i}`,
      country: i === 0 ? "France" : "England",
      kind: "league",
      tier: 1,
    })),
    clubCountries,
    seasons: ["2026/2027", "2025/2026", "2024/2025", "2023/2024", "2022/2023", "2021/2022"].map((id) => ({
      id,
      chunks: makeChunks(id),
    })),
  };

  const fullBytes = Buffer.byteLength(JSON.stringify(fullManifest), "utf8");
  const slim = slimBootstrapManifest(fullManifest, {
    activeSeason: "2026/2027",
    preserveClubIds: ["t_fav001"],
  });
  const slimBytes = Buffer.byteLength(JSON.stringify(slim), "utf8");
  assert.ok(
    slimBytes <= fullBytes * 0.4,
    `Expected >=60% manifest size reduction (full=${fullBytes}B, slim=${slimBytes}B)`,
  );
  assert.equal(slim._slim, true);
  assert.equal(slim._slimSeason, "2026/2027");
  assert.deepEqual(
    slim.seasons.map((s) => s.id),
    fullManifest.seasons.map((s) => s.id),
    "All season IDs must remain in order for SeasonSelect",
  );
  const active = slim.seasons.find((s) => s.id === "2026/2027");
  assert.equal(active.chunks[0].leagueId, "l_3FJFUl");
  assert.equal(active.chunks[0].sourceDigest, fullManifest.seasons[0].chunks[0].sourceDigest);
  assert.equal(active.chunks[0].meta.matchCount, 306);
  assert.equal(active.chunks[0].meta.startDate, "2026-08-15");
  assert.equal(active.chunks[0].meta.endDate, "2027-05-25");
  assert.equal(active.chunks[0].meta.retrievedAt, undefined, "redundant chunk retrievedAt stripped");
  const inactive = slim.seasons.find((s) => s.id === "2021/2022");
  assert.deepEqual(inactive.chunks[0], { leagueId: "l_3FJFUl" }, "inactive season chunk stripped to leagueId");
  assert.deepEqual(slim.clubCountries, { t_fav001: "ESP" }, "only preserved favourite clubCountries kept");

  const keptClubs = slimBootstrapManifest(fullManifest, {
    activeSeason: "2026/2027",
    keepClubCountries: true,
  });
  assert.equal(Object.keys(keptClubs.clubCountries).length, 2501, "keepClubCountries preserves full map");

  // Home bootstrap: slims manifest, omits duplicated compact-catalogue, provides compactCatalogueSeed
  const homeBoot = await prepareHomeBootstrap(
    new URLSearchParams(),
    { personalTeams: ["t_fav001"], preferences: { focus: "europe" } },
    async (url) => {
      if (url.startsWith("/api/dashboard/manifest")) return fullManifest;
      return { data: { marker: "home" }, meta: { generation: "pub-500" } };
    },
    Date.parse("2026-12-07T12:00:00Z"),
  );
  assert.equal(homeBoot.homeReady, true);
  assert.equal(homeBoot.resources.manifest._slim, true);
  assert.deepEqual(homeBoot.resources.manifest.clubCountries, { t_fav001: "ESP" });
  const catKey = "compact-catalogue:2026/2027:home:pub-500";
  assert.equal(
    Object.hasOwn(homeBoot.resources, catKey),
    false,
    "home-bootstrap must not serialize duplicated compact-catalogue into resources",
  );
  assert.deepEqual(homeBoot.compactCatalogueSeed, {
    season: "2026/2027",
    kind: "home",
    generation: "pub-500",
  });
  const synthesized1 = resolveBootstrapResource(homeBoot, catKey);
  const synthesized2 = resolveBootstrapResource(homeBoot, catKey);
  assert.ok(synthesized1, "resolveBootstrapResource must derive compact-catalogue synchronously");
  assert.strictEqual(synthesized1, synthesized2, "must return referentially stable object for useSyncExternalStore");
  assert.equal(synthesized1.competitions.length, 140);
  assert.equal(synthesized1.competitions[0].id, "l_3FJFUl");
  assert.equal(synthesized1.competitions[0].sampleMatches, 306);

  // Directory bootstrap: slims manifest; strips clubCountries on power-ranking, preserves on clubs
  const prBoot = await prepareDirectoryBootstrap(
    "power-ranking",
    async (url) => {
      if (url.startsWith("/api/dashboard/manifest")) return fullManifest;
      return { rows: [], total: 0 };
    },
    Date.parse("2026-12-07T12:00:00Z"),
  );
  assert.equal(prBoot.resources.manifest._slim, true);
  assert.deepEqual(prBoot.resources.manifest.clubCountries, {});

  const clubsBoot = await prepareDirectoryBootstrap(
    "clubs",
    async (url) => {
      if (url.startsWith("/api/dashboard/manifest")) return fullManifest;
      return { meta: { generation: "pub-500" }, data: { clubs: [] }, pagination: { page: 1, pages: 1, total: 0 } };
    },
    Date.parse("2026-12-07T12:00:00Z"),
  );
  assert.equal(clubsBoot.resources.manifest._slim, true);
  assert.equal(Object.keys(clubsBoot.resources.manifest.clubCountries).length, 2501);

  // FootballContext hydrates full manifest in idle/on-demand while skipping acceptance=1
  const ctxSrc = read("src/hooks/FootballContext.jsx");
  assert.match(ctxSrc, /\._slim\b/, "FootballContext must detect slim bootstrap manifest");
  assert.match(ctxSrc, /acceptance/, "FootballContext idle manifest hydration must skip ?acceptance=1");
});

/* ----------------------------------------------------------- OPT-5B */

test("OPT-5B: broadcaster helpers split out of 55 KiB broadcasters.js and MatchBroadcastStrip lazy-loaded in MatchDetail", async () => {
  assert.equal(exists("src/services/broadcaster-helpers.js"), true, "broadcaster-helpers.js must exist");
  assert.ok(sizeOf("src/services/broadcaster-helpers.js") < 4096, "broadcaster-helpers.js must stay < 4 KiB");

  const helpers = await import("../dashboard/frontend/src/services/broadcaster-helpers.js");
  const full = await import("../dashboard/frontend/src/services/broadcasters.js");
  assert.deepEqual(helpers.LANGUAGE_DEFAULT_COUNTRY, full.LANGUAGE_DEFAULT_COUNTRY);
  assert.equal(helpers.normalizeBroadcastCountry("FR"), "FRA");
  assert.equal(helpers.normalizeBroadcastCountry("GB"), "GBR");
  assert.equal(helpers.normalizeBroadcastCountry("none"), null);
  assert.equal(helpers.isBroadcastEligibleMatch({ status: "scheduled" }), true);
  assert.equal(helpers.isBroadcastEligibleMatch({ status: "finished" }), false);

  const hookSrc = read("src/hooks/useBroadcastCountry.js");
  assert.doesNotMatch(hookSrc, /from\s+["'][^"']*\/broadcasters\.js["']/, "useBroadcastCountry must not import full broadcasters.js");
  assert.match(hookSrc, /broadcaster-helpers\.js/);

  const detailSrc = read("src/components/MatchDetail.jsx");
  assert.doesNotMatch(detailSrc, /from\s+["'][^"']*\/broadcasters\.js["']/, "MatchDetail must not import full broadcasters.js");
  assert.doesNotMatch(detailSrc, /^import\s+\{[^}]*MatchBroadcastStrip[^}]*\}\s+from\s+["']\.\/MatchBroadcast\.jsx["']/m, "MatchDetail must lazy-load MatchBroadcastStrip");
  assert.doesNotMatch(detailSrc, /^import\s+MatchLive\s+from\s+["']\.\/MatchLive\.jsx["']/m, "MatchDetail must lazy-load MatchLive");
  assert.match(detailSrc, /lazy\(\s*\(\)\s*=>\s*import\(["']\.\/MatchBroadcast\.jsx["']\)/);
  assert.match(detailSrc, /lazy\(\s*\(\)\s*=>\s*import\(["']\.\/MatchLive\.jsx["']\)/);
});

test("OPT-5B: route-only i18n messages split across all 8 locales with 100% parity, lean core FR, and OverviewPage lazy HomeSettings", async () => {
  const { SUPPORTED_LANGUAGES } = await import("../dashboard/frontend/src/i18n/config.js");
  const { loadCoreMessages, loadExtraMessages, loadMessages } = await import(
    "../dashboard/frontend/src/i18n/engine.js"
  );
  assert.equal(typeof loadCoreMessages, "function", "engine.js must export loadCoreMessages");
  assert.equal(typeof loadExtraMessages, "function", "engine.js must export loadExtraMessages");

  assert.equal(exists("src/i18n/messages-core/fr.js"), true, "messages-core/fr.js must exist");
  assert.equal(exists("src/i18n/messages-extra/fr.js"), true, "messages-extra/fr.js must exist");
  assert.ok(
    sizeOf("src/i18n/messages-core/fr.js") < 58_000,
    `messages-core/fr.js must shrink below 58 KiB, got ${sizeOf("src/i18n/messages-core/fr.js")}B`,
  );

  const frCore = await loadCoreMessages("fr");
  const frExtra = await loadExtraMessages("fr");
  const frCoreKeys = Object.keys(frCore).sort();
  const frExtraKeys = Object.keys(frExtra).sort();
  assert.ok(frExtraKeys.length >= 250, `Expected >=250 route-only extra keys, got ${frExtraKeys.length}`);

  // Global keys needed by navbar/directories must stay in core
  for (const requiredCoreKey of [
    "account.myAccount",
    "account.signIn",
    "account.signOut",
    "account.settings",
    "account.cancel",
    "account.unsavedWarning",
    "account.signOutAnyway",
    "account.country",
    "account.countryAuto",
    "account.plan.free",
    "account.plan.plus",
    "account.plan.pro",
    "account.plan.founder",
    "account.fantasy.filterMySquad",
    "fantasyClub.loading",
  ]) {
    assert.ok(requiredCoreKey in frCore, `Global key ${requiredCoreKey} must remain in messages-core`);
  }

  // Zero overlap between core and extra, and 100% parity across all 8 languages
  const placeholders = (str) => [...String(str).matchAll(/\{([a-zA-Z0-9_]+)\}/g)].map((m) => m[1]).sort();
  for (const lang of SUPPORTED_LANGUAGES) {
    const core = await loadCoreMessages(lang);
    const extra = await loadExtraMessages(lang);
    const merged = await loadMessages(lang);
    const coreKeys = Object.keys(core).sort();
    const extraKeys = Object.keys(extra).sort();
    assert.deepEqual(coreKeys, frCoreKeys, `${lang} core key parity mismatch`);
    assert.deepEqual(extraKeys, frExtraKeys, `${lang} extra key parity mismatch`);
    const overlap = coreKeys.filter((k) => k in extra);
    assert.deepEqual(overlap, [], `${lang} core/extra overlap: ${overlap.join(", ")}`);
    assert.equal(Object.keys(merged).length, coreKeys.length + extraKeys.length, `${lang} loadMessages must merge core + extra`);
    for (const k of frExtraKeys) {
      assert.deepEqual(placeholders(extra[k]), placeholders(frExtra[k]), `${lang} extra placeholder mismatch on ${k}`);
    }
  }

  // Root layout & provider must not statically import full messages/fr.js
  assert.doesNotMatch(read("src/i18n/I18nProvider.jsx"), /from\s+["']\.\/messages\/fr\.js["']/);
  assert.doesNotMatch(read("src/i18n/engine.js"), /from\s+["']\.\/messages\/fr\.js["']/);
  assert.match(read("app/(locale)/loc/[lang]/layout.jsx"), /loadServerCoreMessages/);
  for (const lang of SUPPORTED_LANGUAGES) {
    assert.equal(exists(`public/i18n/core/${lang}.json`), true, `public/i18n/core/${lang}.json must exist`);
    assert.equal(exists(`public/i18n/extra/${lang}.json`), true, `public/i18n/extra/${lang}.json must exist`);
  }

  // Route consumers activate extra i18n pack
  for (const rel of [
    "src/views/AccountPage.jsx",
    "src/views/SignInPage.jsx",
    "src/components/AccountOnboardingDialog.jsx",
    "src/components/FantasyClubDashboard.jsx",
  ]) {
    assert.match(read(rel), /useI18nExtra/, `${rel} must activate useI18nExtra()`);
  }

  // Non-FR SSR: translate(enCore, extraKey, vars, "en") must resolve seeded EN extra even while activeLanguage stays "fr"
  const { setActiveLocale, translate } = await import("../dashboard/frontend/src/i18n/engine.js");
  const { seedExtraMessages } = await import("../dashboard/frontend/src/i18n/extra-registry.js");
  const enCore = await loadCoreMessages("en");
  const enExtra = await loadExtraMessages("en");
  const sampleExtraKey = frExtraKeys.find((k) => enExtra[k] && enExtra[k] !== frExtra[k]);
  assert.ok(sampleExtraKey, "expected at least one EN extra key differing from FR");
  setActiveLocale("fr", frCore);
  seedExtraMessages("fr", frExtra, { silent: true });
  seedExtraMessages("en", enExtra, { silent: true });
  assert.equal(
    translate(enCore, sampleExtraKey, undefined, "en"),
    enExtra[sampleExtraKey],
    "SSR non-FR translate must read the request locale's seeded extra pack instead of activeLanguage (FR)",
  );

  // OverviewPage lazy-loads HomeSettings modal
  const overviewSrc = read("src/views/OverviewPage.jsx");
  assert.doesNotMatch(overviewSrc, /^import HomeSettings from/m, "OverviewPage must lazy-load HomeSettings");
  assert.match(overviewSrc, /lazy\(\s*\(\)\s*=>\s*import\(["']\.\.\/components\/HomeSettings\.jsx["']\)/);
});

/* ----------------------------------------------------------- OPT-5D */

test("OPT-5D: content-visibility: auto with contain-intrinsic-size applied to off-screen home cards, table rows, and club cards", () => {
  const homeCss = read("src/home.css");
  assert.match(homeCss, /\.home-bento\s*>\s*:nth-child\(n\s*\+\s*4\)/);
  assert.match(homeCss, /content-visibility:\s*auto/);
  assert.match(homeCss, /contain-intrinsic-size:\s*auto\s+\d+px/);

  const stylesCss = read("src/styles.css");
  assert.match(stylesCss, /\.data-table\s+tbody\s+tr:nth-child\(n\s*\+\s*16\)/);
  assert.match(stylesCss, /content-visibility:\s*auto/);

  const teamCss = read("src/team-pages.css");
  assert.match(teamCss, /\.club-directory-grid\s*>\s*:nth-child\(n\s*\+\s*13\)/);
  assert.match(teamCss, /content-visibility:\s*auto/);
});

/* ----------------------------------------------------------- OPT-5E */

test("OPT-5E: /sitemap.xml & /robots.txt carry CDN Cache-Control and sitemap expands coverage within API limits", async () => {
  const { default: nextConfig } = await import("../dashboard/frontend/next.config.mjs");
  const rules = await nextConfig.headers();
  const bySource = Object.fromEntries(rules.map((r) => [r.source, r.headers]));

  for (const target of ["/sitemap.xml", "/robots.txt"]) {
    const hdrs = bySource[target];
    assert.ok(Array.isArray(hdrs), `next.config.mjs must declare Cache-Control headers for ${target}`);
    const cc = hdrs.find((h) => h.key === "Cache-Control");
    assert.ok(cc && /s-maxage=\d+/.test(cc.value) && /stale-while-revalidate=\d+/.test(cc.value), `${target} Cache-Control missing s-maxage/SWR`);
  }

  const sitemapSrc = read("app/sitemap.js");
  // Must stay within strict API bounds (level/power <= 200, fixtures <= 100) while fetching page 2 of players & upcoming+finished fixtures
  assert.doesNotMatch(sitemapSrc, /limit=(?:20[1-9]|2[1-9]\d|[3-9]\d\d)/, "rankings limit must stay <= 200");
  assert.doesNotMatch(sitemapSrc, /\/api\/fixtures\?[^\n]*limit=(?:10[1-9]|1[1-9]\d|[2-9]\d\d)/, "fixtures limit must stay <= 100");
  assert.match(sitemapSrc, /page=2/, "sitemap.js should fetch page 2 of level rankings (400 top players)");
  assert.match(sitemapSrc, /status=upcoming/, "sitemap.js should index upcoming fixtures alongside recent finished ones");
});

/* ----------------------------------------------------------- OPT-5F */

test("OPT-5F: /api/vitals route enforces strict schema/size/rate limits and WebVitalsReporter uses native sendBeacon", async () => {
  assert.equal(exists("app/api/vitals/route.js"), true, "app/api/vitals/route.js must exist");
  assert.equal(exists("src/components/WebVitalsReporter.jsx"), true, "WebVitalsReporter.jsx must exist");
  assert.ok(sizeOf("src/components/WebVitalsReporter.jsx") < 4096, "WebVitalsReporter.jsx must stay < 4 KiB");

  const route = await import("../dashboard/frontend/app/api/vitals/route.js");
  assert.equal(route.GET, undefined, "/api/vitals must only accept POST");
  assert.equal(route.dynamic, "force-dynamic");

  const post = (body, type = "application/json", extra = {}) =>
    route.POST(
      new Request("https://site.test/api/vitals", {
        method: "POST",
        headers: { "Content-Type": type, ...extra },
        body,
      }),
    );

  const capture = async (fn) => {
    const lines = [];
    const orig = console.info;
    console.info = (...args) => lines.push(args.join(" "));
    try {
      const result = await fn();
      return { result, lines };
    } finally {
      console.info = orig;
    }
  };

  route.__resetForTests?.();
  const validPayload = JSON.stringify({
    path: "/power-ranking?season=2026/2027&secret=1#top",
    metrics: { LCP: 1240.6, CLS: 0.012, INP: 48, TTFB: 185, BOGUS: 999, FCP: -5 },
  });
  const ok = await capture(() => post(validPayload, "text/plain"));
  assert.equal(ok.result.status, 204);
  assert.equal(ok.result.headers.get("cache-control"), "no-store");
  assert.equal(ok.lines.length, 1);
  assert.match(ok.lines[0], /^\[vitals\] /);
  const logged = JSON.parse(ok.lines[0].slice(9));
  assert.equal(logged.path, "/power-ranking", "query string and hash must be stripped");
  assert.deepEqual(logged.metrics, { LCP: 1241, CLS: 0.012, INP: 48, TTFB: 185 });

  // Oversized, bad Content-Type, invalid JSON
  route.__resetForTests?.();
  assert.equal((await post("x".repeat(4096))).status, 413);
  assert.equal((await post("{}", "application/json", { "Content-Length": "9999" })).status, 413);
  assert.equal((await post("{}", "text/html")).status, 415);
  assert.equal((await post("{bad", "application/json")).status, 400);

  // Rate-limit burst protection
  route.__resetForTests?.();
  const burst = await capture(async () => {
    let last;
    for (let i = 0; i < 100; i++) last = await post(validPayload, "application/json");
    return last;
  });
  assert.equal(burst.result.status, 204);
  assert.ok(burst.lines.length >= 1 && burst.lines.length <= route.LOG_QUOTA + 1);

  // Client reporter checks
  const reporterSrc = read("src/components/WebVitalsReporter.jsx");
  assert.match(reporterSrc, /PerformanceObserver/);
  assert.match(reporterSrc, /sendBeacon\(\s*["']\/api\/vitals["']/);
  assert.match(reporterSrc, /acceptance/);
  assert.match(reporterSrc, /VITALS_SAMPLE_RATE\s*=\s*0\.(?:0?[1-9]|1\d?|2[0-5]?)\b/, "WebVitalsReporter must sample beacons (<=25%)");
  assert.match(reporterSrc, /initialPath/, "WebVitalsReporter must pin initialPath at mount so SPA nav never misattributes LCP/TTFB");
  assert.match(read("app/providers.jsx"), /WebVitalsReporter/);
});
