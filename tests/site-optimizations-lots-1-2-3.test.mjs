/**
 * Red-before-code regression tests for Site Optimizations (Lots 1, 2 & 3).
 * Failure modes documented in docs/audits/2026-12-05/site-optimizations-failure-modes.md.
 */
import test from "node:test";
import assert from "node:assert/strict";

/* ----------------------------------------------------------- Lot 1: OPT-1D */

test("OPT-1D: safe-card-image allowlists origins and blocks SSRF; CSP supports opt-in CSP_ENFORCE without breaking Report-Only default", async () => {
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

  // CSP enforcement toggle
  const { securityHeaders } = await import("../dashboard/frontend/security-headers.mjs");
  const defaultHeaders = Object.fromEntries(
    securityHeaders({ NODE_ENV: "production" }).map(({ key, value }) => [key, value]),
  );
  assert.equal(defaultHeaders["Content-Security-Policy"], undefined, "Default must remain Report-Only");
  assert.ok(defaultHeaders["Content-Security-Policy-Report-Only"]);

  const enforcedHeaders = Object.fromEntries(
    securityHeaders({ NODE_ENV: "production", CSP_ENFORCE: "1" }).map(({ key, value }) => [key, value]),
  );
  assert.ok(enforcedHeaders["Content-Security-Policy"], "CSP_ENFORCE=1 must emit active Content-Security-Policy");
  assert.equal(enforcedHeaders["Content-Security-Policy-Report-Only"], undefined, "CSP_ENFORCE=1 must not duplicate Report-Only");
});

/* ----------------------------------------------------------- Lot 3: OPT-3A */

test("OPT-3A: directory-bootstrap & directory-route provide SSR+ISR hydration for the 6 strategic directory pages", async () => {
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
});
