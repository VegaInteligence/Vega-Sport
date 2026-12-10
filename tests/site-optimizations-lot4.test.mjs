/**
 * Red-before-code regression tests for Site Optimizations Lot 4 (OPT-4A..OPT-4F).
 * Failure modes documented in docs/audits/2026-12-05/site-optimizations-lot4-failure-modes.md.
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

const FRONTEND = path.resolve("dashboard/frontend");
const read = (rel) => fs.readFileSync(path.join(FRONTEND, rel), "utf8");
const exists = (rel) => fs.existsSync(path.join(FRONTEND, rel));

/* ----------------------------------------------------------- OPT-4A */

test("OPT-4A: public/i18n/details/fr.json matches details-fr.js, details-registry drops details-fr import, and remaining 12 pure-formatter components use formatters.js", async () => {
  assert.equal(exists("public/i18n/details/fr.json"), true, "public/i18n/details/fr.json must exist");
  const detailsFr = (await import("../dashboard/frontend/src/i18n/details-fr.js")).default;
  const parsedFr = JSON.parse(read("public/i18n/details/fr.json"));
  assert.deepEqual(parsedFr, detailsFr, "public/i18n/details/fr.json must match src/i18n/details-fr.js exactly");

  const regSrc = read("src/i18n/details-registry.js");
  assert.doesNotMatch(regSrc, /import\(\s*["']\.\/details-fr\.js["']\s*\)/, "details-registry.js must not dynamically import details-fr.js");
  assert.match(regSrc, /\/i18n\/details\/\$\{code\}\.json/, "details-registry.js must fetch /i18n/details/${code}.json including fr");

  const pureComponents = [
    "src/components/MatchLink.jsx",
    "src/components/PlayerFormTrends.jsx",
    "src/components/PlayerProfileFilters.jsx",
    "src/components/ClubProfile.jsx",
    "src/components/PlayerPassPartners.jsx",
    "src/components/PlayerNeighbours.jsx",
    "src/components/PlayerMatchSections.jsx",
    "src/components/MatchLineups.jsx",
    "src/components/PlayerSeasonStats.jsx",
    "src/components/PlayerHalves.jsx",
    "src/components/PlayerObservedValue.jsx",
    "src/components/PlayerActionValues.jsx",
  ];
  for (const rel of pureComponents) {
    const src = read(rel);
    assert.doesNotMatch(src, /from\s+["'][^"']*details-client\.js["']/, `${rel} must import pure formatters from formatters.js`);
    assert.match(src, /from\s+["'][^"']*formatters\.js["']/, `${rel} must import from i18n/formatters.js`);
  }
});

/* ----------------------------------------------------------- OPT-4B */

test("OPT-4B: FootballDataContext exposes stable refreshManifest & setPlayer and >=45 components migrate from useFootball() to split hooks", () => {
  const ctxSrc = read("src/hooks/FootballContext.jsx");
  const dataBlockMatch = /const dataValue = useMemo\(([\s\S]*?)\n  const filterValue = useMemo/.exec(ctxSrc);
  assert.ok(dataBlockMatch, "FootballContext must define dataValue");
  assert.match(dataBlockMatch[1], /\brefreshManifest\b/, "dataValue must expose stable refreshManifest");
  assert.match(dataBlockMatch[1], /\bsetPlayer\b/, "dataValue must expose stable setPlayer setter");

  // Count distinct components/views using split hooks (useFootballData / useFootballFilters / useFootballUI)
  const walk = (dir) =>
    fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) return walk(full);
      return full.endsWith(".jsx") ? [full] : [];
    });
  const migrated = [];
  for (const file of [
    ...walk(path.join(FRONTEND, "src/components")),
    ...walk(path.join(FRONTEND, "src/views")),
  ]) {
    const src = fs.readFileSync(file, "utf8");
    if (/\buseFootball(?:Data|Filters|UI)\(\)/.test(src)) {
      migrated.push(path.relative(FRONTEND, file));
    }
  }
  assert.ok(
    migrated.length >= 45,
    `Expected >= 45 components/views migrated to split FootballContext hooks, got ${migrated.length}`,
  );
  // Core high-traffic views must subscribe via split hooks, not combined useFootball()
  for (const rel of [
    "src/views/PowerRankingPage.jsx",
    "src/views/PlayerRankingPage.jsx",
    "src/views/CompetitionsPage.jsx",
    "src/views/ArchivesPage.jsx",
    "src/components/AdvancedFilters.jsx",
    "src/components/NationPages.jsx",
  ]) {
    const src = read(rel);
    assert.doesNotMatch(src, /\buseFootball\(\)/, `${rel} should use split hooks instead of combined useFootball()`);
  }
});

/* ----------------------------------------------------------- OPT-4C */

test("OPT-4C: /clubs and /joueurs directory pages have SSR+ISR bootstrap via directory-bootstrap & directory-route", async () => {
  const { prepareDirectoryBootstrap } = await import(
    "../dashboard/frontend/src/server/directory-bootstrap.js"
  );
  const manifest = {
    storage: "aws-relational",
    defaultSeason: "2026/2027",
    publicationVersion: "pub-99",
    retrievedAt: "2026-12-06T00:00:00Z",
    capabilities: {
      compactReads: { clubs: true, players: true },
      versionedReads: { clubs: true, players: true },
    },
    seasons: [{ id: "2026/2027", chunks: [] }],
    competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "France", kind: "league", tier: 1, seasons: ["2026/2027"] }],
  };

  // Clubs directory bootstrap seeds compact:clubs:... key
  const clubsBoot = await prepareDirectoryBootstrap(
    "clubs",
    async (url) => {
      if (url.startsWith("/api/dashboard/manifest")) return manifest;
      if (url.startsWith("/api/read/clubs?")) {
        return {
          meta: { generation: "pub-99", version: "v1" },
          data: { clubs: [{ id: "t_000004", name: "Paris Saint-Germain" }], facets: { countries: ["France"], competitions: [] } },
          pagination: { page: 1, pages: 1, total: 1 },
        };
      }
      return null;
    },
    1700000000000,
  );
  assert.ok(clubsBoot?.resources?.manifest, "clubs bootstrap must seed manifest");
  const clubsKey = Object.keys(clubsBoot.resources).find((k) => k.startsWith("compact:clubs:"));
  assert.ok(clubsKey, "clubs bootstrap must seed compact:clubs:* resource");
  assert.equal(clubsBoot.resources[clubsKey].data.clubs[0].name, "Paris Saint-Germain");

  // Players directory bootstrap seeds compact:players:... key
  const playersBoot = await prepareDirectoryBootstrap(
    "joueurs",
    async (url) => {
      if (url.startsWith("/api/dashboard/manifest")) return manifest;
      if (url.startsWith("/api/read/players?")) {
        return {
          meta: { generation: "pub-99", version: "v1" },
          data: { players: [{ playerId: "p_000001", name: "Kylian Mbappé" }] },
          pagination: { page: 1, pages: 1, total: 1 },
        };
      }
      return null;
    },
    1700000000000,
  );
  assert.ok(playersBoot?.resources?.manifest, "joueurs bootstrap must seed manifest");
  const playersKey = Object.keys(playersBoot.resources).find((k) => k.startsWith("compact:players:"));
  assert.ok(playersKey, "joueurs bootstrap must seed compact:players:* resource");
  assert.equal(playersBoot.resources[playersKey].data.players[0].name, "Kylian Mbappé");

  for (const route of ["clubs", "joueurs"]) {
    const src = read(`app/(locale)/loc/[lang]/${route}/page.jsx`);
    assert.match(src, /export const dynamic = "force-static";/, `${route}/page.jsx must declare force-static`);
    assert.match(src, /export const revalidate = 300;/, `${route}/page.jsx must keep ISR revalidate = 300`);
    assert.match(src, /renderDirectoryRoute/, `${route}/page.jsx must render via renderDirectoryRoute`);
    assert.doesNotMatch(src, /next\/headers|cookies\(|headers\(/, `${route}/page.jsx must stay static/ISR`);
  }

  const providersSrc = read("app/providers.jsx");
  assert.match(providersSrc, /"\/clubs"/, "providers.jsx must register /clubs as directory bootstrapped");
  assert.match(providersSrc, /"\/joueurs"/, "providers.jsx must register /joueurs as directory bootstrapped");
});

/* ----------------------------------------------------------- OPT-4D */

test("OPT-4D: dynamic app/manifest.js is powered by brand-config.js, wired in layout.jsx, excluded in proxy.js, and legacy /site.webmanifest redirects", async () => {
  assert.equal(exists("app/manifest.js"), true, "app/manifest.js must exist");
  const manifestMod = (await import("../dashboard/frontend/app/manifest.js")).default;
  const brand = await import("../dashboard/frontend/src/brand-config.js");
  assert.ok(brand.BRAND_SHORT_NAME, "brand-config.js must export BRAND_SHORT_NAME");

  const out = manifestMod();
  assert.equal(out.name, brand.BRAND_NAME);
  assert.equal(out.short_name, brand.BRAND_SHORT_NAME);
  assert.equal(out.start_url, "/");
  assert.ok(Array.isArray(out.icons) && out.icons.length >= 2);

  assert.match(read("app/(locale)/loc/[lang]/layout.jsx"), /manifest:\s*"\/manifest\.webmanifest"/);
  assert.match(read("proxy.js"), /manifest\\\\\.webmanifest/, "proxy.js matcher must exclude manifest.webmanifest");
  assert.match(read("next.config.mjs"), /\/site\.webmanifest[\s\S]*\/manifest\.webmanifest/, "next.config.mjs must redirect legacy /site.webmanifest");
});

/* ----------------------------------------------------------- OPT-4E */

test("OPT-4E: club-profile and lineup/event rules are extracted out of global styles.css to route-scoped sheets", () => {
  assert.equal(exists("src/club-profile.css"), true, "src/club-profile.css must exist");
  const clubCss = read("src/club-profile.css");
  assert.match(clubCss, /\.club-identity\b/, "club-profile.css must contain .club-identity");
  assert.match(clubCss, /\.club-roster\b/, "club-profile.css must contain .club-roster");
  assert.doesNotMatch(
    clubCss,
    /\.matchday-(?:toolbar|navigation|schedule)\b/,
    "club-profile.css must not swallow competition matchday layout rules",
  );

  const compCss = read("src/competitions-pills.css");
  assert.match(
    compCss,
    /\.matchday-toolbar\s*\{[^}]*display:\s*flex;/s,
    "competitions-pills.css must keep .matchday-toolbar flex layout",
  );
  assert.match(
    compCss,
    /\.matchday-navigation\s*\{[^}]*display:\s*flex;/s,
    "competitions-pills.css must keep .matchday-navigation flex layout",
  );

  const matchCss = read("src/match-analysis.css");
  assert.match(matchCss, /\.lineup-grid\b/, "match-analysis.css must contain .lineup-grid");
  assert.match(matchCss, /\.lineup-team\b/, "match-analysis.css must contain .lineup-team");

  const globalCss = read("src/styles.css");
  assert.doesNotMatch(globalCss, /\/\* Club profile \*\//, "styles.css must no longer contain Club profile section");
  assert.doesNotMatch(globalCss, /\/\* Lineups and events \*\//, "styles.css must no longer contain Lineups and events section");
  assert.ok(Buffer.byteLength(globalCss, "utf8") < 78_000, "styles.css must shrink below 78 KB");

  for (const rel of [
    "app/(locale)/loc/[lang]/clubs/page.jsx",
    "app/(locale)/loc/[lang]/clubs/d/page.jsx",
    "app/(locale)/loc/[lang]/clubs/e/[id]/page.jsx",
  ]) {
    assert.match(read(rel), /club-profile\.css/, `${rel} must import club-profile.css`);
  }
});

/* ----------------------------------------------------------- OPT-4F */

test("OPT-4F: ApiImage.jsx sets decoding='async' alongside DirectMediaImage.jsx", () => {
  const apiImg = read("src/components/ApiImage.jsx");
  assert.match(apiImg, /decoding="async"/, "ApiImage.jsx must render decoding='async'");
});
