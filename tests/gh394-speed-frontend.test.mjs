// Tests-first suite for GH #394 / VI-207 Frontend speed contracts (SP-5, SP-6, SP-7, SP-8).
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { buildEuropePoolFromSummary, summarizeEuropeMatches } from "../dashboard/shared/europe-pool.js";
import { playerReadParams, readCompactPages } from "../dashboard/frontend/src/services/compact-reads.js";
import { EMPTY_ADVANCED } from "../dashboard/frontend/src/services/advanced-filters.js";
import { actorReadParams } from "../dashboard/frontend/src/services/actor-reads.js";
import { navRounds, navPosition } from "../dashboard/frontend/src/services/match-nav.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const readSrc = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");

function loadClubScout() {
  const requireLocal = createRequire(path.join(ROOT, "dashboard/package.json"));
  const React = requireLocal("react");
  const babel = requireLocal("next/dist/compiled/babel/core");
  const preset = requireLocal("next/dist/compiled/babel/preset-react");
  const commonjs = requireLocal("next/dist/compiled/babel/plugin-transform-modules-commonjs");
  const stubs = {
    react: React,
    "../hooks/FootballContext.jsx": { useFootball: () => null },
    "../data-url.js": { apiUrl: (p) => p },
    "./public-api-fetch.js": { publicApiFetch: async () => assert.fail("no network in unit parity test") },
    "./publication-change.js": { isExplicitPublication: () => false },
    "./compact-reads.js": {
      compactGeneration: (m) => m?.publicationVersion || "",
      compactScope: (ids) => ids.join(","),
      supportsCompactRead: () => true,
      readCompact: async () => assert.fail("no network"),
      readCompactPages: async () => assert.fail("no network"),
    },
  };
  const cache = new Map();
  const load = (file) => {
    if (cache.has(file)) return cache.get(file).exports;
    const mod = { exports: {} };
    cache.set(file, mod);
    const code = babel.transformSync(fs.readFileSync(file, "utf8"), {
      presets: [[preset, { runtime: "classic" }]],
      plugins: [commonjs],
      babelrc: false,
      configFile: false,
      filename: file,
    }).code;
    vm.runInThisContext("(function(require,module,exports,process){" + code + "\n})", { filename: file })(
      (name) => {
        if (name in stubs && (file.endsWith("club-scout.js") || name === "react")) return stubs[name];
        if (!name.startsWith(".")) return requireLocal(name);
        return load(path.resolve(path.dirname(file), name));
      },
      mod,
      mod.exports,
      process,
    );
    return mod.exports;
  };
  return load(path.join(ROOT, "dashboard/frontend/src/services/club-scout.js"));
}

test("SP-8: SiteNavigation has no duplicate prefetch attribute overriding prefetch={false}", () => {
  const src = readSrc("dashboard/frontend/src/components/SiteNavigation.jsx");
  // Match every <Link ...> opening tag and verify prefetch appears at most once
  const links = src.match(/<Link\b[\s\S]*?>/g) || [];
  assert.ok(links.length > 0);
  for (const tag of links) {
    const matches = tag.match(/\bprefetch\s*=/g) || [];
    assert.ok(matches.length <= 1, `Duplicate prefetch prop in SiteNavigation.jsx: ${tag}`);
  }
});

test("SP-8: LeagueRoundCards does not fire empty round request while rounds list is loading", () => {
  const src = readSrc("dashboard/frontend/src/components/LeagueRoundCards.jsx");
  assert.match(src, /rounds\.loading|rounds\.value\?\.latest/, "LeagueRoundCards must gate useLeagueRound on rounds readiness");
  assert.doesNotMatch(
    src,
    /useLeagueRound\(\s*activeCompetition\s*,\s*season\s*,\s*picked\s*\|\|\s*rounds\.value\?\.latest\s*\|\|\s*""\s*\)/,
    "Must not unconditionally pass empty string while rounds are still loading",
  );
});

test("SP-5: MatchContext starts club season reads in parallel with playerRoutes (no serial await before club reads)", () => {
  const src = readSrc("dashboard/frontend/src/components/MatchContext.jsx");
  const fn = src.slice(src.indexOf("async function contextData"), src.indexOf("function restDays"));
  const routesIdx = fn.indexOf("playerRoutes(");
  const clubReadIdx = fn.indexOf("loadClubSeasonDetail(");
  assert.ok(routesIdx > 0 && clubReadIdx > 0);
  // playerRoutes must NOT be awaited before loadClubSeasonDetail is kicked off!
  assert.doesNotMatch(fn.slice(0, clubReadIdx), /\bawait\s+playerRoutes\s*\(/, "contextData must not await playerRoutes before starting club reads");
});

test("SP-5: actorReadParams passes played=1 and detail=preview for upcoming match club preview when advertised", () => {
  const manifest = {
    storage: "aws-relational",
    publicationVersion: "42",
    capabilities: {
      actorSummary: true,
      playedClub: true,
      clubPreview: true,
      versionedReads: { club: true },
    },
  };
  const params = actorReadParams(manifest, "club", {
    id: "t_aaaaa1",
    season: "2026/2027",
    include: "appearances",
    preview: true,
  });
  assert.equal(params.played, 1);
  assert.equal(params.detail, "preview");
  assert.equal(params.limit, 100);
});

test("SP-5: readCompactPages preserves limit=100 for club detail=preview with appearances (no shots)", async () => {
  const seen = [];
  const fetcher = async (path) => {
    const url = new URL(path, "https://example.test");
    seen.push(Object.fromEntries(url.searchParams));
    return Response.json({
      data: { matches: [{ id: "m_aaaaa1" }], fixtures: [{ id: "m_aaaaa1" }], appearances: [], teams: [], competitions: [], metrics: [] },
      meta: { generation: "42", version: "0123456789abcdef" },
      pagination: { page: 1, limit: 100, total: 1, pages: 1, generation: "42" },
    });
  };
  await readCompactPages(
    "club",
    { season: "2026/2027", leagues: "all", team: "t_aaaaa1", include: "appearances", detail: "preview", played: 1, limit: 100, versioned: true },
    { fetcher },
  );
  assert.equal(seen.length, 1);
  assert.equal(seen[0].detail, "preview");
  assert.equal(seen[0].played, "1");
  assert.equal(seen[0].limit, "100");
});

test("SP-5: MatchNav navRounds/navPosition produce identical results from compact detail=nav fixtures", () => {
  const navRows = [
    {
      id: "m_1", date: "2026-12-01", time_utc: "2026-12-01T19:00:00Z", status: "finished",
      round_name: "14", has_playoff: false,
      home_team: { id: "t_1", name: "Club A", image_url: null },
      away_team: { id: "t_2", name: "Club B", image_url: null },
      score_home: 2, score_away: 1,
    },
    {
      id: "m_2", date: "2026-12-05", time_utc: "2026-12-05T18:00:00Z", status: "not_started",
      round_name: "14", has_playoff: false,
      home_team: { id: "t_3", name: "Club C", image_url: null },
      away_team: { id: "t_4", name: "Club D", image_url: null },
      score_home: null, score_away: null,
    },
  ];
  const fullRows = navRows.map((r) => ({ ...r, venue: "Stade", referee: "Ref", forecast: { home_win: 0.5, draw: 0.25, away_win: 0.25 } }));
  const mapRow = (row) => ({
    id: row.id, date: row.date, timeUtc: row.time_utc, status: row.status,
    round: { name: row.round_name, playoff: row.has_playoff },
    home: { ...row.home_team, score: row.score_home },
    away: { ...row.away_team, score: row.score_away },
  });
  const g1 = navRounds({ matches: navRows.map(mapRow), rounds: Object.fromEntries(navRows.map((r) => [r.id, { name: r.round_name, playoff: false }])) });
  const g2 = navRounds({ matches: fullRows.map(mapRow), rounds: Object.fromEntries(fullRows.map((r) => [r.id, { name: r.round_name, playoff: false }])) });
  assert.deepEqual(navPosition(g1, "m_2"), navPosition(g2, "m_2"));
});

test("SP-6: ClubScoutProfile gates useLeagueNeighbours to compare tab only", () => {
  const src = readSrc("dashboard/frontend/src/components/ClubScoutProfile.jsx");
  assert.match(src, /useLeagueNeighbours\(\s*dossier\s*,\s*tab\s*===\s*["']compare["']\s*\)/, "Profile must only fetch /similar when tab === 'compare'");
});

test("SP-6: summarizeEuropeMatches + buildEuropePoolFromSummary produce consistent club ranks, xPts and metrics", () => {
  const leagues = [{ id: "l_3FJFUl", name: "Ligue 1", country: "FRA" }];
  const uefa = [{ id: "l_0bfbkO", name: "UEFA Champions League", country: "UEFA" }];
  const clubs = [
    { id: "t_1", name: "Alpha", imageUrl: null, country: "FRA", leagueId: "l_3FJFUl", uefaCoefficient: 50, level: 1700, levelRank: 1 },
    { id: "t_2", name: "Beta", imageUrl: null, country: "FRA", leagueId: "l_3FJFUl", uefaCoefficient: 20, level: 1600, levelRank: 2 },
  ];
  const matches = [
    {
      id: "m_1", leagueId: "l_3FJFUl", date: "2026-09-01", timeUtc: "2026-09-01T19:00:00Z", status: "finished",
      home: { id: "t_1", name: "Alpha", imageUrl: null, score: 2, ownGoalsFor: 0, penaltyAttempts: 0 },
      away: { id: "t_2", name: "Beta", imageUrl: null, score: 1, ownGoalsFor: 0, penaltyAttempts: 0 },
      coverage: { teamStatsReliable: true },
      stats: [
        { key: "expected_goals", home: 1.8, away: 0.9 },
        { key: "total_shots", home: 14, away: 8 },
        { key: "BallPossesion", home: 58, away: 42 },
      ],
    },
  ];
  const { buildEuropePool } = loadClubScout();
  const summaryPayload = summarizeEuropeMatches({ season: "2026/2027", builtAt: "2026-12-05T00:00:00Z", leagues, uefa, clubs, levels: { t_1: 1700, t_2: 1600 }, matches });
  const fastPool = buildEuropePoolFromSummary(summaryPayload);
  const fullPool = buildEuropePool({ season: "2026/2027", builtAt: "2026-12-05T00:00:00Z", leagues, uefa, clubs, levels: { t_1: 1700, t_2: 1600 }, matches });
  assert.equal(fastPool.clubs.length, fullPool.clubs.length);
  for (const fullClub of fullPool.clubs) {
    const fastClub = fastPool.clubs.find((c) => c.id === fullClub.id);
    assert.ok(fastClub, `Missing club ${fullClub.id}`);
    assert.equal(fastClub.leaguePosition, fullClub.leaguePosition);
    assert.equal(fastClub.leagueXptsPosition, fullClub.leagueXptsPosition);
    assert.equal(fastClub.strength, fullClub.strength);
    assert.equal(fastClub.xptsTotal, fullClub.xptsTotal);
    assert.deepEqual(fastClub.record, fullClub.record);
    assert.deepEqual(fastClub.values, fullClub.values);
    assert.deepEqual(fastClub.coverage, fullClub.coverage);
    assert.equal(fastClub.cleanSheetsCount, fullClub.rows.filter((r) => r.ga === 0).length);
    assert.deepEqual(fastClub.matchIds, fullClub.rows.map((r) => r.match.id));
  }
  const alpha = fastPool.clubs.find((c) => c.id === "t_1");
  const beta = fastPool.clubs.find((c) => c.id === "t_2");
  assert.equal(alpha.leaguePosition, 1);
  assert.equal(beta.leaguePosition, 2);
  assert.equal(alpha.strength, 1700);
  assert.equal(alpha.values.ppm, 3);
  assert.equal(beta.values.ppm, 0);
  assert.ok(alpha.values.xpts > beta.values.xpts);
  assert.equal(alpha.values.possession, 58);
  assert.deepEqual(alpha.matchIds, ["m_1"]);
});

test("SP-7: playerReadParams drops generation when versionedReads.players is true and supports minTotalMinutes/teams", () => {
  const f = {
    season: "2026/2027",
    focus: "europe",
    manifest: {
      storage: "aws-relational",
      publicationVersion: "42",
      capabilities: {
        playerProfiles: true,
        wholeSelection: true,
        roleGroups: true,
        playerCohortFilters: true,
        versionedReads: { players: true },
      },
      seasons: [{ id: "2026/2027", chunks: [{ leagueId: "l_3FJFUl" }] }],
      competitions: [{ id: "l_3FJFUl", country: "FRA" }],
    },
    filters: { query: "", league: "l_3FJFUl", minutes: 1, basis: "perMatch", match: "all", ranking: "score", advanced: EMPTY_ADVANCED },
  };
  const dir = playerReadParams(f, { page: 1, limit: 20, cohort: false });
  assert.equal(dir.generation, undefined, "Versioned player directory must omit generation=");
  const cohort = playerReadParams(f, { cohort: true, minTotalMinutes: 450, teams: ["t_2", "t_1"] });
  assert.equal(cohort.minTotalMinutes, 450);
  assert.equal(cohort.teams, "t_1,t_2", "teams param must be sorted canonically for CloudFront cache hit rate");
});

test("SP-7: PlayerSeasonProfile scopes levelPeers teams hint strictly to COHORT_VIEWS (not projection)", () => {
  const src = readSrc("dashboard/frontend/src/components/PlayerSeasonProfile.jsx");
  assert.match(src, /const cohortView = COHORT_VIEWS\.has\(view\);/);
  assert.match(src, /cohortView && level && levelPeers/);
  assert.match(src, /view === ["']projection["']\s*\?\s*MIN_SEASON_MINUTES/);
});
