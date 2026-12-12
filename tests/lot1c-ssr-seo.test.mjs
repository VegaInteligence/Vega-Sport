import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import nextConfig from "../dashboard/frontend/next.config.mjs";
import { actorReadKey, actorReadParams } from "../dashboard/frontend/src/services/actor-reads.js";
import { matchResourceKey } from "../dashboard/frontend/src/services/match-resources.js";
import { compile } from "./support/render-component.mjs";

const FRONTEND = path.resolve("dashboard/frontend");

const MANIFEST = {
  storage: "aws-relational",
  publicationVersion: "77",
  retrievedAt: "2026-11-29T12:00:00Z",
  defaultSeason: "2026/2027",
  capabilities: {
    compactReads: { home: true, player: true, club: true, players: true, clubs: true },
    versionedReads: { home: true, player: true, club: true, clubs: true },
    actorSummary: true,
    resolvedMedia: true,
  },
  competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
  seasons: [{ id: "2026/2027", chunks: [] }],
};

test("LOT1C-1: prepareEntityBootstrap handles player/club/match, Vega-native IDs, cache keys, versioned reads, and fallbacks", async () => {
  const { prepareEntityBootstrap, resolveEntityId } = await import(
    "../dashboard/frontend/src/server/entity-bootstrap.js"
  );

  // Supports both PitchAPI 6-char IDs and Vega-native [ptm]_v\d{7} IDs
  assert.equal(resolveEntityId("player", "p_2e0FPo"), "p_2e0FPo");
  assert.equal(resolveEntityId("player", "p_v0000123"), "p_v0000123");
  assert.equal(resolveEntityId("club", "t_0tnX1I"), "t_0tnX1I");
  assert.equal(resolveEntityId("club", "t_v0000456"), "t_v0000456");
  assert.equal(resolveEntityId("match", "m_8kQ2pL"), "m_8kQ2pL");
  assert.equal(resolveEntityId("match", "m_v0000789"), "m_v0000789");
  assert.equal(resolveEntityId("player", "t_0tnX1I"), null);
  assert.equal(resolveEntityId("club", "bad"), null);

  // Zero fetches when id is absent, invalid, or ?v= is explicit
  let zeroCalls = 0;
  const countFetch = async () => {
    zeroCalls += 1;
    return MANIFEST;
  };
  assert.equal(await prepareEntityBootstrap("player", new URLSearchParams(), countFetch), null);
  assert.equal(await prepareEntityBootstrap("player", new URLSearchParams("id=bad"), countFetch), null);
  assert.equal(await prepareEntityBootstrap("player", new URLSearchParams("id=p_2e0FPo&v=old"), countFetch), null);
  assert.equal(zeroCalls, 0, "must perform 0 API calls when id missing/invalid or ?v= set");

  // Player bootstrap: exact actorReadKey, omits generation= on HTTP when versioned, sets entityReady + seo
  const playerCalls = [];
  const playerFetch = async (url) => {
    playerCalls.push(url);
    if (url.startsWith("/api/dashboard/manifest")) return MANIFEST;
    if (url.startsWith("/api/read/player?")) {
      return {
        meta: { generation: "75", actor: { kind: "player", id: "p_v0000123" }, complete: true },
        media: { "asset-1": "https://cdn.test/p.png" },
        data: {
          competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
          matches: [
            {
              id: "m_111111",
              date: "2026-10-12",
              status: "finished",
              leagueId: "l_3FJFUl",
              league: "Ligue 1",
              home: { id: "t_0tnX1I", name: "Paris SG", score: 2 },
              away: { id: "t_222222", name: "Lyon", score: 0 },
            },
          ],
          appearances: [
            {
              id: "m_111111:p_v0000123",
              playerId: "p_v0000123",
              name: "Kylian Test",
              matchId: "m_111111",
              teamId: "t_0tnX1I",
              team: "Paris SG",
              leagueId: "l_3FJFUl",
              league: "Ligue 1",
              minutes: 90,
              goals: 2,
              assists: 1,
              xg: 1.4,
              xa: 0.5,
              grade: 86,
              gradeZ: 2.1,
              position: "ATT",
            },
          ],
        },
      };
    }
    if (url.startsWith("/api/players/p_v0000123")) {
      return { data: { name: "Kylian Test", image_url: "https://cdn.test/p.png", country_code: "FRA" } };
    }
    if (url.startsWith("/api/rankings/level/player")) {
      return { player: { score: 86.2, rank: 2, position: "Attaquant" } };
    }
    return null;
  };
  const pBoot = await prepareEntityBootstrap("player", new URLSearchParams("id=p_v0000123"), playerFetch, 1700000000000);
  assert.ok(pBoot && pBoot.entityReady, "player bootstrap must succeed");
  assert.equal(pBoot.entityReady.kind, "player");
  assert.equal(pBoot.entityReady.id, "p_v0000123");
  assert.equal(pBoot.entityReady.seo.name, "Kylian Test");
  assert.equal(pBoot.entityReady.seo.goals, 2);
  assert.equal(pBoot.state.page, "/joueurs");
  assert.equal(pBoot.state.season, "2026/2027");
  const expectedPlayerKey = actorReadKey(
    "player",
    actorReadParams(MANIFEST, "player", { id: "p_v0000123", season: "2026/2027", leagues: "all", include: "" }),
  );
  assert.ok(pBoot.resources[expectedPlayerKey], `must seed exact FootballContext key: ${expectedPlayerKey}`);
  assert.equal(pBoot.resources[expectedPlayerKey].meta.actorScope, "all");
  const readUrl = playerCalls.find((u) => u.startsWith("/api/read/player?"));
  assert.ok(readUrl && !readUrl.includes("generation="), `versioned player read must omit generation=: ${readUrl}`);

  // Club bootstrap: exact actorReadKey + seo summary
  const clubFetch = async (url) => {
    if (url.startsWith("/api/dashboard/manifest")) return MANIFEST;
    if (url.startsWith("/api/read/club?")) {
      return {
        meta: { generation: "77", actor: { kind: "club", id: "t_0tnX1I" }, complete: true },
        data: {
          competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
          teams: [{ id: "t_0tnX1I", name: "Paris Saint-Germain", country: "FRA", imageUrl: "https://cdn.test/psg.png" }],
          matches: [
            {
              id: "m_111111",
              date: "2026-10-12",
              status: "finished",
              leagueId: "l_3FJFUl",
              league: "Ligue 1",
              home: { id: "t_0tnX1I", name: "Paris Saint-Germain", score: 3, xg: 2.4 },
              away: { id: "t_222222", name: "Lyon", score: 1, xg: 0.9 },
            },
          ],
          fixtures: [],
          appearances: [],
        },
      };
    }
    if (url.startsWith("/api/rankings/power?")) {
      return { rows: [{ teamId: "t_0tnX1I", elo: 1942, rank: 2 }] };
    }
    return null;
  };
  const cBoot = await prepareEntityBootstrap("club", new URLSearchParams("id=t_0tnX1I"), clubFetch, 1700000000000);
  assert.equal(cBoot?.entityReady?.kind, "club");
  assert.equal(cBoot.entityReady.seo.name, "Paris Saint-Germain");
  assert.equal(cBoot.entityReady.seo.wins, 1);
  assert.equal(cBoot.entityReady.seo.power, 1942);
  const expectedClubKey = actorReadKey(
    "club",
    actorReadParams(MANIFEST, "club", { id: "t_0tnX1I", season: "2026/2027", leagues: "all", include: "" }),
  );
  assert.ok(cBoot.resources[expectedClubKey], `must seed exact club actorReadKey: ${expectedClubKey}`);

  // Match bootstrap: exact matchResourceKey("summary", id)
  const matchFetch = async (url) => {
    if (url.startsWith("/api/dashboard/manifest")) return MANIFEST;
    if (url.startsWith("/api/matches/m_8kQ2pL/summary")) {
      return {
        data: {
          match: {
            id: "m_8kQ2pL",
            date: "2026-10-15",
            status: "finished",
            league: "Ligue des Champions",
            round: "Quart de finale",
            stadium: "Parc des Princes",
            home: { id: "t_0tnX1I", name: "Paris SG", score: 3, xg: 2.41 },
            away: { id: "t_2ihyjC", name: "Liverpool", score: 1, xg: 1.12 },
          },
        },
      };
    }
    return null;
  };
  const mBoot = await prepareEntityBootstrap("match", new URLSearchParams("id=m_8kQ2pL"), matchFetch, 1700000000000);
  assert.equal(mBoot?.entityReady?.kind, "match");
  assert.equal(mBoot.entityReady.seo.homeName, "Paris SG");
  assert.equal(mBoot.entityReady.seo.awayName, "Liverpool");
  const expectedMatchKey = matchResourceKey(MANIFEST, "summary", "m_8kQ2pL");
  assert.equal(mBoot.resources[expectedMatchKey]?.id, "m_8kQ2pL");

  // Graceful null fallback when API fails
  const failingFetch = async () => {
    throw new Error("timeout");
  };
  assert.equal(await prepareEntityBootstrap("match", new URLSearchParams("id=m_8kQ2pL"), failingFetch), null);
});

test("LOT1C-2: entityMetadata, entityJsonLd, websiteJsonLd and safeJsonLd produce clean SEO & XSS-safe JSON-LD", async () => {
  const { entityMetadata, entityJsonLd, websiteJsonLd, safeJsonLd } = await import(
    "../dashboard/frontend/src/server/seo.js"
  );

  // Directory fallback without id
  const dirMeta = entityMetadata("player", null, null);
  assert.equal(dirMeta.title, "Joueurs");
  assert.equal(dirMeta.alternates.canonical, "/joueurs");

  // Player metadata with canonical stripped of ?season=&tab= and 1200x630 /api/og
  const pMeta = entityMetadata("player", "p_2e0FPo", {
    kind: "player",
    id: "p_2e0FPo",
    season: "2026/2027",
    seo: { name: "Kylian Mbappé", club: "Real Madrid", position: "Attaquant", grade: 84, matches: 31, goals: 24, assists: 7 },
  });
  assert.match(pMeta.title, /Kylian Mbappé/);
  assert.equal(pMeta.alternates.canonical, "/joueurs?id=p_2e0FPo");
  assert.equal(pMeta.openGraph.images[0].width, 1200);
  assert.equal(pMeta.openGraph.images[0].height, 630);
  assert.match(pMeta.openGraph.images[0].url, /^\/api\/og\?kind=player&id=p_2e0FPo/);
  assert.equal(pMeta.twitter.card, "summary_large_image");

  // JSON-LD Person / SportsTeam / SportsEvent / WebSite + safe escaping
  const person = entityJsonLd("player", "p_2e0FPo", {
    kind: "player",
    id: "p_2e0FPo",
    seo: { name: "Kylian </script> Mbappé", club: "Real Madrid", position: "Attaquant" },
  });
  assert.equal(person["@type"], "Person");
  assert.equal(person.memberOf["@type"], "SportsTeam");
  assert.doesNotMatch(safeJsonLd(person), /<\/script>/);
  assert.match(safeJsonLd(person), /\\u003c\/script>/);

  const team = entityJsonLd("club", "t_0tnX1I", { kind: "club", id: "t_0tnX1I", seo: { name: "Paris SG", league: "Ligue 1" } });
  assert.equal(team["@type"], "SportsTeam");
  const event = entityJsonLd("match", "m_8kQ2pL", {
    kind: "match",
    id: "m_8kQ2pL",
    seo: { homeName: "Paris SG", awayName: "Liverpool", date: "2026-10-15", stadium: "Parc des Princes" },
  });
  assert.equal(event["@type"], "SportsEvent");
  assert.equal(websiteJsonLd()["@type"], "WebSite");
});

test("LOT1C-3: robots.js and sitemap.js cover public routes, block private/API paths, and append dynamic entities", async () => {
  const robots = (await import("../dashboard/frontend/app/robots.js")).default;
  const { buildSitemapEntries } = await import("../dashboard/frontend/src/server/seo.js");
  assert.equal(fs.existsSync(path.join(FRONTEND, "app/sitemap.js")), true, "app/sitemap.js must exist");

  const r = robots();
  assert.equal(r.sitemap, "https://vegasport.vercel.app/sitemap.xml");
  const disallow = Array.isArray(r.rules) ? r.rules[0].disallow : r.rules.disallow;
  for (const blocked of ["/api/", "/compte", "/connexion", "/rapport", "/data/"]) {
    assert.ok(disallow.includes(blocked), `robots must disallow ${blocked}`);
  }

  const entries = buildSitemapEntries({
    clubs: [{ id: "t_0tnX1I" }],
    players: [{ id: "p_2e0FPo" }],
    now: new Date("2026-11-29T12:00:00Z"),
  });
  const urls = entries.map((e) => e.url);
  assert.ok(urls.includes("https://vegasport.vercel.app/"), "sitemap must include home");
  assert.ok(urls.includes("https://vegasport.vercel.app/joueurs"), "sitemap must include /joueurs");
  assert.ok(urls.includes("https://vegasport.vercel.app/clubs?id=t_0tnX1I"), "sitemap must include dynamic clubs");
  assert.ok(urls.includes("https://vegasport.vercel.app/joueurs?id=p_2e0FPo"), "sitemap must include dynamic players");
  assert.ok(!urls.some((u) => u.includes("/calendrier") || u.includes("/rapport")), "sitemap must exclude /calendrier and /rapport");
});

test("LOT1C-4: og-cards renders 1200x630 landscape cards for player/club/match and next.config traces fonts for /api/og", async () => {
  assert.equal(fs.existsSync(path.join(FRONTEND, "app/api/og/route.jsx")), true, "app/api/og/route.jsx must exist");
  assert.deepEqual(
    nextConfig.outputFileTracingIncludes?.["/api/og"],
    ["./src/server/fonts/**"],
    "next.config.mjs must trace Inter fonts for /api/og",
  );
  const brandMark = await import("../dashboard/frontend/src/brand-mark.js");
  const format = await import("../dashboard/frontend/src/services/format.js");
  const ogMod = await compile("server/og-cards.jsx", {
    "../brand-mark.js": brandMark,
    "../services/format.js": format,
  });
  assert.equal(ogMod.WIDTH, 1200);
  assert.equal(ogMod.HEIGHT, 630);
  for (const kind of ["player", "club", "match"]) {
    const el = ogMod.ogCard(
      kind,
      {
        id: kind === "player" ? "p_2e0FPo" : kind === "club" ? "t_0tnX1I" : "m_8kQ2pL",
        season: "2026/2027",
        seo: {
          name: "Test Entity",
          club: "Test Club",
          position: "Milieu",
          league: "Ligue 1",
          grade: 82,
          matches: 20,
          goals: 8,
          assists: 6,
          wins: 14,
          draws: 4,
          losses: 2,
          points: 46,
          power: 1910,
          powerRank: 4,
          homeName: "Paris SG",
          awayName: "Liverpool",
          homeScore: 3,
          awayScore: 1,
          homeXg: 2.4,
          awayXg: 1.1,
          status: "finished",
        },
      },
      {},
    );
    assert.ok(el && (el.type === "div" || typeof el.type === "function"), `ogCard(${kind}) must return a valid React element`);
    const root = typeof el.type === "function" ? el.type(el.props) : el;
    assert.equal(root.type, "div");
    assert.equal(root.props.style.width, 1200);
    assert.equal(root.props.style.height, 630);
  }
});

test("LOT1C-6: actor bootstrap handles multi-page pagination without seeding page 1 as complete", async () => {
  const { prepareEntityBootstrap } = await import("../dashboard/frontend/src/server/entity-bootstrap.js");
  const prodManifest = { ...MANIFEST, capabilities: { ...MANIFEST.capabilities, resolvedMedia: false } };

  // Case A: 2 pages -> fetches page 2 and merges both pages cleanly
  const twoPageFetch = async (url) => {
    if (url.startsWith("/api/dashboard/manifest")) return prodManifest;
    if (url.startsWith("/api/read/player?")) {
      const page = Number(new URL(url, "https://api.test").searchParams.get("page") || "1");
      return {
        meta: { generation: "77", actor: { kind: "player", id: "p_2e0FPo" } },
        pagination: { page, pages: 2, total: 2 },
        data: {
          competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
          matches: [
            {
              id: page === 1 ? "m_111111" : "m_222222",
              date: page === 1 ? "2026-09-01" : "2026-10-01",
              status: "finished",
              leagueId: "l_3FJFUl",
              league: "Ligue 1",
              home: { id: "t_0tnX1I", name: "Paris SG", score: 2 },
              away: { id: "t_222222", name: "Lyon", score: 0 },
            },
          ],
          appearances: [
            {
              id: `${page === 1 ? "m_111111" : "m_222222"}:p_2e0FPo`,
              playerId: "p_2e0FPo",
              name: "Multi Page",
              matchId: page === 1 ? "m_111111" : "m_222222",
              teamId: "t_0tnX1I",
              team: "Paris SG",
              leagueId: "l_3FJFUl",
              league: "Ligue 1",
              minutes: 90,
              goals: 2,
              assists: 1,
              gradeZ: 0,
            },
          ],
        },
      };
    }
    return null;
  };
  const mergedBoot = await prepareEntityBootstrap("player", new URLSearchParams("id=p_2e0FPo"), twoPageFetch, Date.parse("2026-11-29T12:00:00Z"));
  const expectedKey = actorReadKey(
    "player",
    actorReadParams(prodManifest, "player", { id: "p_2e0FPo", season: "2026/2027", leagues: "all", include: "" }),
  );
  assert.equal(mergedBoot.resources[expectedKey]?.appearances?.length, 2, "must merge page 1 and page 2 appearances");
  assert.equal(mergedBoot.entityReady.seo.goals, 4, "SEO goals must reflect all merged pages");

  // Case B: > 4 pages -> must NOT seed actorReadKey as complete and must null partial season totals
  const bigPageFetch = async (url) => {
    if (url.startsWith("/api/dashboard/manifest")) return prodManifest;
    if (url.startsWith("/api/read/player?")) {
      return {
        meta: { generation: "77", actor: { kind: "player", id: "p_2e0FPo" } },
        pagination: { page: 1, pages: 6, total: 550 },
        data: {
          competitions: [],
          matches: [],
          appearances: [
            { id: "m_111111:p_2e0FPo", playerId: "p_2e0FPo", name: "Huge Season", matchId: "m_111111", teamId: "t_0tnX1I", team: "Paris SG", minutes: 90, goals: 5, assists: 2, gradeZ: 0 },
          ],
        },
      };
    }
    return null;
  };
  const partialBoot = await prepareEntityBootstrap("player", new URLSearchParams("id=p_2e0FPo"), bigPageFetch, Date.parse("2026-11-29T12:00:00Z"));
  assert.equal(partialBoot.resources[expectedKey], undefined, "must NOT seed actorReadKey when truncated (>4 pages)");
  assert.equal(partialBoot.entityReady.seo.matches, null, "must omit partial season matches count");
  assert.equal(partialBoot.entityReady.seo.goals, null, "must omit partial season goals total");
  assert.equal(partialBoot.entityReady.seo.grade, null, "must omit partial season grade");
});

test("LOT1C-7: og-cards follows shared mediaInitials contract and official Media sizes (96/64)", async () => {
  const brandMark = await import("../dashboard/frontend/src/brand-mark.js");
  const format = await import("../dashboard/frontend/src/services/format.js");
  const ogMod = await compile("server/og-cards.jsx", {
    "../brand-mark.js": brandMark,
    "../services/format.js": format,
  });

  const walkText = (node) => {
    if (node == null || typeof node === "boolean") return "";
    if (typeof node === "string" || typeof node === "number") return String(node);
    if (Array.isArray(node)) return node.map(walkText).join(" ");
    if (typeof node.type === "function") return walkText(node.type(node.props));
    return walkText(node.props?.children);
  };

  // Kevin De Bruyne must produce "KD" (surname particle rule), NOT "KB"
  const kdbTree = ogMod.ogCard("player", { id: "p_111111", season: "2026/2027", seo: { name: "Kevin De Bruyne" } }, {});
  const kdbText = walkText(kdbTree);
  assert.match(kdbText, /\bKD\b/, `Kevin De Bruyne must render KD initials, got: ${kdbText}`);
  assert.doesNotMatch(kdbText, /\bKB\b/, "must not render wrong KB initials");

  // Non-alphanumeric name renders neutral shell (never "?" or "—")
  const emptyTree = ogMod.ogCard("player", { id: "p_111111", season: "2026/2027", seo: { name: "---" } }, {});
  const emptyText = walkText(emptyTree);
  assert.doesNotMatch(emptyText, /\?/, "neutral shell must never render '?'");
});

test("LOT1C-8: match JSON-LD startDate uses ISO timeUtc directly without double date prefix", async () => {
  const { entityJsonLd } = await import("../dashboard/frontend/src/server/seo.js");
  const ld = entityJsonLd("match", "m_1LWSAq", {
    kind: "match",
    id: "m_1LWSAq",
    seo: {
      homeName: "Paris SG",
      awayName: "Lorient",
      date: "2026-11-28",
      time: "2026-11-28T19:45:00Z",
    },
  });
  assert.equal(ld.startDate, "2026-11-28T19:45:00Z");
});

test("LOT1C-9: prepareEntityBootstrap reuses optimistic read in 1 RTT when resolvedMedia is false", async () => {
  const { prepareEntityBootstrap } = await import("../dashboard/frontend/src/server/entity-bootstrap.js");
  const prodManifest = { ...MANIFEST, capabilities: { ...MANIFEST.capabilities, resolvedMedia: false } };
  const playerReads = [];
  const fetchImpl = async (url) => {
    if (url.startsWith("/api/dashboard/manifest")) return prodManifest;
    if (url.startsWith("/api/read/player?")) {
      playerReads.push(url);
      return {
        meta: { generation: "77" },
        pagination: { page: 1, pages: 1, total: 1 },
        data: {
          competitions: [],
          matches: [],
          appearances: [
            { id: "m1:p_2e0FPo", playerId: "p_2e0FPo", name: "Lamine Yamal", matchId: "m1", teamId: "t1", team: "Barça", minutes: 90, goals: 1, assists: 1, gradeZ: 0 },
          ],
        },
      };
    }
    return null;
  };
  const boot = await prepareEntityBootstrap("player", new URLSearchParams("id=p_2e0FPo"), fetchImpl, Date.parse("2026-11-29T12:00:00Z"));
  assert.ok(boot?.entityReady);
  assert.equal(playerReads.length, 1, `expected 1 /api/read/player call, got ${playerReads.length}: ${playerReads.join(" | ")}`);
});

test("LOT1C-10: player season grade stays separate from power ranking score", async () => {
  const { prepareEntityBootstrap } = await import("../dashboard/frontend/src/server/entity-bootstrap.js");
  const prodManifest = { ...MANIFEST, capabilities: { ...MANIFEST.capabilities, resolvedMedia: false } };
  const fetchImpl = async (url) => {
    if (url.startsWith("/api/dashboard/manifest")) return prodManifest;
    if (url.startsWith("/api/read/player?")) {
      return {
        meta: { generation: "77" },
        pagination: { page: 1, pages: 1, total: 1 },
        data: {
          competitions: [],
          matches: [{ id: "m1", status: "finished", home: { id: "t1", score: 1 }, away: { id: "t2", score: 0 } }],
          appearances: [
            { id: "m1:p_2e0FPo", playerId: "p_2e0FPo", name: "Grade Check", matchId: "m1", teamId: "t1", team: "Barça", minutes: 90, goals: 1, assists: 0, gradeZ: 0 },
          ],
        },
      };
    }
    if (url.startsWith("/api/rankings/level/player")) {
      return { player: { score: 90, rank: 1, position: "Ailier" } };
    }
    return null;
  };
  const boot = await prepareEntityBootstrap("player", new URLSearchParams("id=p_2e0FPo"), fetchImpl, Date.parse("2026-11-29T12:00:00Z"));
  assert.equal(boot.entityReady.seo.grade, 50, "season grade from gradeZ=0 must be 50, not overwritten by power.score=90");
  assert.equal(boot.entityReady.seo.powerScore, 90, "powerScore must expose power.score separately");
});

test("LOT1C-11: season summaries count strictly finished matches and include finished fixtures without detail records", async () => {
  const { prepareEntityBootstrap } = await import("../dashboard/frontend/src/server/entity-bootstrap.js");
  const prodManifest = { ...MANIFEST, capabilities: { ...MANIFEST.capabilities, resolvedMedia: false } };

  // Player: 1 finished (1 goal, gradeZ 0), 1 in_play with live score (2 goals, gradeZ 4), 1 missing match record (3 goals)
  const playerFetch = async (url) => {
    if (url.startsWith("/api/dashboard/manifest")) return prodManifest;
    if (url.startsWith("/api/read/player?")) {
      return {
        meta: { generation: "77" },
        pagination: { page: 1, pages: 1, total: 3 },
        data: {
          competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
          fixtures: [
            { id: "m_fin", status: "finished", date: "2026-10-01", home: { id: "t1", name: "PSG", score: 2 }, away: { id: "t2", name: "OL", score: 0 } },
            { id: "m_live", status: "in_play", date: "2026-11-29", home: { id: "t1", name: "PSG", score: 2 }, away: { id: "t3", name: "OM", score: 1 } },
          ],
          matches: [
            { id: "m_fin", status: "finished", date: "2026-10-01", home: { id: "t1", name: "PSG", score: 2 }, away: { id: "t2", name: "OL", score: 0 } },
            { id: "m_live", status: "in_play", date: "2026-11-29", home: { id: "t1", name: "PSG", score: 2 }, away: { id: "t3", name: "OM", score: 1 } },
          ],
          appearances: [
            { id: "m_fin:p_2e0FPo", playerId: "p_2e0FPo", name: "Strict Player", matchId: "m_fin", teamId: "t1", team: "PSG", minutes: 90, goals: 1, assists: 0, gradeZ: 0 },
            { id: "m_live:p_2e0FPo", playerId: "p_2e0FPo", name: "Strict Player", matchId: "m_live", teamId: "t1", team: "PSG", minutes: 60, goals: 2, assists: 1, gradeZ: 4 },
            { id: "m_unknown:p_2e0FPo", playerId: "p_2e0FPo", name: "Strict Player", matchId: "m_unknown", teamId: "t1", team: "PSG", minutes: 90, goals: 3, assists: 0, gradeZ: 4 },
          ],
        },
      };
    }
    return null;
  };
  const pBoot = await prepareEntityBootstrap("player", new URLSearchParams("id=p_2e0FPo"), playerFetch, Date.parse("2026-11-29T12:00:00Z"));
  assert.equal(pBoot.entityReady.seo.matches, 1, "must count only explicitly finished matches");
  assert.equal(pBoot.entityReady.seo.goals, 1, "must exclude in_play and unknown-status goals");
  assert.equal(pBoot.entityReady.seo.grade, 50, "must compute grade strictly from finished appearances");

  // Club: 1 finished fixture NOT in matches (3-0), 1 in_play match in matches (1-0)
  const clubFetch = async (url) => {
    if (url.startsWith("/api/dashboard/manifest")) return prodManifest;
    if (url.startsWith("/api/read/club?")) {
      return {
        meta: { generation: "77" },
        pagination: { page: 1, pages: 1, total: 2 },
        data: {
          competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
          teams: [{ id: "t_0tnX1I", name: "Paris SG", country: "FRA" }],
          fixtures: [
            { id: "m_fix_only", status: "finished", date: "2026-10-01", league: "Ligue 1", home: { id: "t_0tnX1I", name: "Paris SG", score: 3 }, away: { id: "t2", name: "OL", score: 0 } },
            { id: "m_live", status: "in_play", date: "2026-11-29", league: "Ligue 1", home: { id: "t_0tnX1I", name: "Paris SG", score: 1 }, away: { id: "t3", name: "OM", score: 0 } },
          ],
          matches: [
            { id: "m_live", status: "in_play", date: "2026-11-29", league: "Ligue 1", home: { id: "t_0tnX1I", name: "Paris SG", score: 1, xg: 0.9 }, away: { id: "t3", name: "OM", score: 0, xg: 0.2 } },
          ],
          appearances: [],
        },
      };
    }
    return null;
  };
  const cBoot = await prepareEntityBootstrap("club", new URLSearchParams("id=t_0tnX1I"), clubFetch, Date.parse("2026-11-29T12:00:00Z"));
  assert.equal(cBoot.entityReady.seo.played, 1, "must count finished fixture absent from matches and exclude in_play");
  assert.equal(cBoot.entityReady.seo.wins, 1);
  assert.equal(cBoot.entityReady.seo.points, 3);
  assert.equal(cBoot.entityReady.seo.goalsFor, 3);
  assert.equal(cBoot.entityReady.seo.goalsAgainst, 0);
});

test("LOT1C-12: unobserved player stats stay null (matching seasonMetric) while observed 0 stays 0", async () => {
  const { prepareEntityBootstrap } = await import("../dashboard/frontend/src/server/entity-bootstrap.js");
  const { entityMetadata } = await import("../dashboard/frontend/src/server/seo.js");
  const brandMark = await import("../dashboard/frontend/src/brand-mark.js");
  const format = await import("../dashboard/frontend/src/services/format.js");
  const ogMod = await compile("server/og-cards.jsx", {
    "../brand-mark.js": brandMark,
    "../services/format.js": format,
  });
  const walkText = (node) => {
    if (node == null || typeof node === "boolean") return "";
    if (typeof node === "string" || typeof node === "number") return String(node);
    if (Array.isArray(node)) return node.map(walkText).join(" ");
    if (typeof node.type === "function") return walkText(node.type(node.props));
    return walkText(node.props?.children);
  };
  const mls = { season: "2026/2027", seo: { name: "Lionel Messi", club: "Inter Miami", league: "MLS", powerScore: 59.7, powerRank: 204 } };
  for (const lang of ["fr", "en", "es", "de", "it", "nl", "pt", "ru"]) {
    const text = walkText(ogMod.ogCard("player", mls, {}, lang));
    assert.match(text, /#204/);
    assert.doesNotMatch(text, /Europ[ae]|Европа/u);
  }

  const prodManifest = { ...MANIFEST, capabilities: { ...MANIFEST.capabilities, resolvedMedia: false } };

  // Case 1: finished appearance with goals=2, minutes=90, but assists/xg/xa unobserved (null/undefined)
  const unobservedFetch = async (url) => {
    if (url.startsWith("/api/dashboard/manifest")) return prodManifest;
    if (url.startsWith("/api/read/player?")) {
      return {
        meta: { generation: "77" },
        pagination: { page: 1, pages: 1, total: 1 },
        data: {
          competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
          matches: [{ id: "m1", status: "finished", date: "2026-10-01", home: { id: "t1", score: 2 }, away: { id: "t2", score: 0 } }],
          appearances: [
            { id: "m1:p_2e0FPo", playerId: "p_2e0FPo", name: "No Xg Player", matchId: "m1", teamId: "t1", team: "PSG", minutes: 90, goals: 2, assists: null, xa: null },
          ],
        },
      };
    }
    return null;
  };
  const uBoot = await prepareEntityBootstrap("player", new URLSearchParams("id=p_2e0FPo"), unobservedFetch, Date.parse("2026-11-29T12:00:00Z"));
  assert.equal(uBoot.entityReady.seo.minutes, 90);
  assert.equal(uBoot.entityReady.seo.goals, 2);
  assert.equal(uBoot.entityReady.seo.assists, null, "unobserved assists must stay null, not 0");
  assert.equal(uBoot.entityReady.seo.xg, null, "unobserved xg must stay null, not 0");
  assert.equal(uBoot.entityReady.seo.xa, null, "unobserved xa must stay null, not 0");

  const uMeta = entityMetadata("player", "p_2e0FPo", uBoot.entityReady);
  assert.match(uMeta.description, /2 buts/, `description should keep observed goals: ${uMeta.description}`);
  assert.doesNotMatch(uMeta.description, /0 passes/, `description must not fabricate 0 assists: ${uMeta.description}`);

  const uOgText = walkText(ogMod.ogCard("player", uBoot.entityReady, {}));
  assert.doesNotMatch(uOgText, /xG/, `OG card must omit xG when unobserved, got: ${uOgText}`);
  assert.match(uOgText, /Passes décisives\s+—/, `OG card must display — for unobserved assists, got: ${uOgText}`);

  // Case 2: explicitly observed 0 goals, 0 assists, 0 xg
  const zeroFetch = async (url) => {
    if (url.startsWith("/api/dashboard/manifest")) return prodManifest;
    if (url.startsWith("/api/read/player?")) {
      return {
        meta: { generation: "77" },
        pagination: { page: 1, pages: 1, total: 1 },
        data: {
          competitions: [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }],
          matches: [{ id: "m1", status: "finished", date: "2026-10-01", home: { id: "t1", score: 0 }, away: { id: "t2", score: 0 } }],
          appearances: [
            { id: "m1:p_2e0FPo", playerId: "p_2e0FPo", name: "Zero Stat Player", matchId: "m1", teamId: "t1", team: "PSG", minutes: 90, goals: 0, assists: 0, xg: 0, xa: 0 },
          ],
        },
      };
    }
    return null;
  };
  const zBoot = await prepareEntityBootstrap("player", new URLSearchParams("id=p_2e0FPo"), zeroFetch, Date.parse("2026-11-29T12:00:00Z"));
  assert.equal(zBoot.entityReady.seo.goals, 0, "explicitly observed 0 goals must stay 0");
  assert.equal(zBoot.entityReady.seo.assists, 0, "explicitly observed 0 assists must stay 0");
  assert.equal(zBoot.entityReady.seo.xg, 0, "explicitly observed 0 xg must stay 0");
  assert.equal(zBoot.entityReady.seo.xa, 0, "explicitly observed 0 xa must stay 0");
  const zMeta = entityMetadata("player", "p_2e0FPo", zBoot.entityReady);
  assert.match(zMeta.description, /0 buts, 0 passes décisives/, `description should keep explicitly observed zeros: ${zMeta.description}`);
});

test("player page seeds only the requested player's identity and season level, preserving response age", async () => {
  const { prepareEntityBootstrap } = await import("../dashboard/frontend/src/server/entity-bootstrap.js");
  const { playerPowerResource } = await import("../dashboard/frontend/src/services/ballon-dor.js");
  const { playerRecordResource } = await import("../dashboard/frontend/src/services/player-prefetch.js");
  const id = "p_2e0FPo", season = MANIFEST.defaultSeason;
  const now = Date.parse("2026-11-29T12:00:00Z");
  const [recordKey] = playerRecordResource(id);
  const [levelKey] = playerPowerResource(season, id);
  const run = (profile, power, headers) =>
    prepareEntityBootstrap("player", new URLSearchParams({ id, season }), async (path, opts) => {
      if (path.startsWith("/api/dashboard/manifest")) return MANIFEST;
      if (path.startsWith("/api/read/player?"))
        return { data: { appearances: [{ playerId: id, name: "Player" }], matches: [], teams: [] } };
      opts.onHeaders?.(new Headers(headers));
      if (path.startsWith("/api/players/")) return profile;
      if (path.startsWith("/api/rankings/level/player?")) return power;
      throw new Error(path);
    }, now);
  const profile = { data: { id, name: "Player", height_cm: 180 } };
  const level = { season, player: { id, score: 0, positionKey: "winger", positionRank: 4, own: 0, club: 2 } };
  const seeded = await run(profile, level, { date: new Date(now - 45_000).toUTCString(), age: "20" });
  assert.deepEqual(seeded.resources[recordKey], profile.data);
  assert.equal(seeded.resources[levelKey].role, "winger");
  assert.equal(seeded.resources[levelKey].ownContribution, 0);
  assert.equal(seeded.resources[levelKey].clubLevel, 2);
  assert.equal(seeded.resourceTimes[recordKey], now - 45_000);
  assert.equal(seeded.resourceTimes[levelKey], now - 45_000);
  const wrong = await run({ data: { id: "p_000002", name: "Other" } }, { ...level, season: "2025/2026" }, { date: new Date(now).toUTCString() });
  assert.equal(wrong.resources[recordKey], undefined);
  assert.equal(wrong.resources[levelKey], undefined);
  const missing = await run(profile, null, {});
  assert.equal(missing.resources[recordKey], undefined);
  assert.equal(missing.resources[levelKey], undefined);
});
