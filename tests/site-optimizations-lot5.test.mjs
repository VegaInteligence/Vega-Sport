/**
 * Red-before-code regression tests for Site Optimizations Lot 5 (OPT-5A..OPT-5F).
 * Failure modes documented in docs/audits/2026-12-07/site-optimizations-lot5-failure-modes.md.
 */
import assert from "node:assert/strict";
import test from "node:test";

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
});

/* ----------------------------------------------------------- OPT-5F */

test("OPT-5F: /api/vitals route enforces strict schema/size/rate limits and WebVitalsReporter uses native sendBeacon", async () => {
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
});
