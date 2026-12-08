/**
 * Red-before-code tests for OPT-5C:
 * - Publication-keyed LRU total-count cache in levelRanking & awardRanking
 * - Zero redundant correlated count(*) scans on warm repeat/page-2 reads
 * - Instant atomic invalidation when (version, computedAt) changes on a new publication
 * - Raised LONG_RANKING_PATHS edge TTL (600 s) while keeping /api/rankings/index at 120 s & /api/forecasts/live at 60 s
 */
import assert from "node:assert/strict";
import test from "node:test";
import {
  RANKING_SPECS,
  createRankingRoute,
  __resetRankingCountCacheForTests,
} from "../src/routes/rankings.mjs";

const passthroughVersioned = (read) => async (_req, _params, _spec, build) => {
  const body = await build(read);
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
};

function makeLevelRow(rank, { total, version = "score-vega-v10.1", computedAt = "2026-12-07T06:00:00.000Z" } = {}) {
  return {
    rank,
    position_rank: rank,
    player_id: `p_${String(rank).padStart(6, "0")}`,
    name: `Player ${rank}`,
    image_url: null,
    team_id: "t_000001",
    team: "Club A",
    team_image_url: null,
    position: "centre_forward",
    score: 85.2,
    level: 85.2,
    own: 82.0,
    club: 78.0,
    minutes: 1200,
    eligible: true,
    linked: true,
    measured: true,
    universe: "men",
    version,
    computed_at: computedAt,
    ...(total !== undefined ? { total } : {}),
  };
}

function makeAwardRow(rank, { total, version = "vega-award-v2.1", computedAt = "2026-12-07T06:00:00.000Z" } = {}) {
  return {
    rank,
    player_id: `p_${String(rank).padStart(6, "0")}`,
    name: `Player ${rank}`,
    image_url: null,
    team_id: "t_000001",
    team: "Club A",
    team_image_url: null,
    position: "winger",
    score: 88.4,
    individual: 86.0,
    collective: 1.4,
    fair_play: 0.2,
    level: 86.0,
    version,
    computed_at: computedAt,
    ...(total !== undefined ? { total } : {}),
  };
}

test("OPT-5C: LONG_RANKING_PATHS TTL raised to 600 s while /api/rankings/index stays 120 s and /api/forecasts/live stays 60 s", () => {
  for (const p of [
    "/api/rankings/level",
    "/api/rankings/award",
    "/api/rankings/power",
    "/api/rankings/breakouts",
    "/api/rankings/leagues",
  ]) {
    assert.equal(RANKING_SPECS[p].ttl, 600, `${p} TTL must be 600 s`);
  }
  assert.equal(RANKING_SPECS["/api/rankings/index"].ttl, 120, "/api/rankings/index must stay 120 s (edge-ttl contract)");
  assert.equal(RANKING_SPECS["/api/forecasts/live"].ttl, 60, "/api/forecasts/live must stay 60 s");
});

test("OPT-5C: levelRanking skips correlated count(*) on warm hits and invalidates atomically on publication change", async () => {
  __resetRankingCountCacheForTests();
  const sqlLog = [];
  let pub = { version: "score-vega-v10.1", computedAt: "2026-12-07T06:00:00.000Z", total: 24296 };

  const read = async (sql, values) => {
    sqlLog.push(sql);
    if (/FROM api\.player_levels p/i.test(sql)) {
      const hasCount = /count\(\*\)/i.test(sql);
      const offset = values.at(-1);
      if (offset >= pub.total) return [];
      return [makeLevelRow(offset + 1, { ...pub, total: hasCount ? pub.total : undefined })];
    }
    if (/SELECT count\(\*\)::int AS total/i.test(sql)) {
      return [{ total: pub.total, version: pub.version, computed_at: pub.computedAt }];
    }
    throw new Error(`Unexpected SQL: ${sql}`);
  };

  const route = createRankingRoute(read, { versioned: passthroughVersioned(read) });
  const call = async (qs) => {
    const url = new URL(`https://api.test/api/rankings/level?${qs}`);
    const res = await route(new Request(url), url.pathname, url.searchParams);
    return res.json();
  };

  // 1. Cold miss: includes count(*) once and caches total
  const p1 = await call("season=2026/2027&universe=men&limit=50&page=1");
  assert.equal(p1.total, 24296);
  assert.equal(sqlLog.length, 1);
  assert.match(sqlLog[0], /count\(\*\)/i, "cold miss must compute total in single query");

  // 2. Warm page 2 hit: skips count(*) subquery completely!
  sqlLog.length = 0;
  const p2 = await call("season=2026/2027&universe=men&limit=50&page=2");
  assert.equal(p2.total, 24296);
  assert.equal(p2.rows[0].rank, 51);
  assert.equal(sqlLog.length, 1, "warm hit must run exactly 1 query");
  assert.doesNotMatch(sqlLog[0], /count\(\*\)/i, "warm hit must omit correlated count(*) subquery");

  // 3. New publication lands: version/computedAt changed -> refreshes count atomically
  pub = { version: "score-vega-v11", computedAt: "2026-12-07T18:00:00.000Z", total: 25001 };
  sqlLog.length = 0;
  const p1New = await call("season=2026/2027&universe=men&limit=50&page=1");
  assert.equal(p1New.total, 25001, "must immediately reflect new publication total (zero staleness)");
  assert.equal(p1New.method.version, "score-vega-v11");
  assert.equal(sqlLog.length, 2, "publication change runs page query + 1 count refresh");
  assert.match(sqlLog[1], /SELECT count\(\*\)::int AS total/i);

  // 4. Subsequent hit on new publication is fast again (no count subquery)
  sqlLog.length = 0;
  const p2New = await call("season=2026/2027&universe=men&limit=50&page=2");
  assert.equal(p2New.total, 25001);
  assert.equal(sqlLog.length, 1);
  assert.doesNotMatch(sqlLog[0], /count\(\*\)/i);

  // 5. Out-of-range page still returns 200 with empty rows and true total
  const pOut = await call("season=2026/2027&universe=men&limit=50&page=999");
  assert.equal(pOut.total, 25001);
  assert.deepEqual(pOut.rows, []);
});

test("OPT-5C: awardRanking skips correlated count(*) on warm hits and invalidates on publication change", async () => {
  __resetRankingCountCacheForTests();
  const sqlLog = [];
  let pub = { version: "vega-award-v2.1", computedAt: "2026-12-07T06:00:00.000Z", total: 1420 };

  const read = async (sql, values) => {
    sqlLog.push(sql);
    if (/FROM api\.award_race p/i.test(sql)) {
      const hasCount = /count\(\*\)/i.test(sql);
      const offset = values.at(-1);
      if (offset >= pub.total) return [];
      return [makeAwardRow(offset + 1, { ...pub, total: hasCount ? pub.total : undefined })];
    }
    if (/SELECT count\(\*\)::int AS total/i.test(sql)) {
      return [{ total: pub.total, version: pub.version, computed_at: pub.computedAt }];
    }
    throw new Error(`Unexpected SQL: ${sql}`);
  };

  const route = createRankingRoute(read, { versioned: passthroughVersioned(read) });
  const call = async (qs) => {
    const url = new URL(`https://api.test/api/rankings/award?${qs}`);
    const res = await route(new Request(url), url.pathname, url.searchParams);
    return res.json();
  };

  const a1 = await call("season=2026/2027&limit=30&page=1");
  assert.equal(a1.total, 1420);
  assert.match(sqlLog[0], /count\(\*\)/i);

  sqlLog.length = 0;
  const a2 = await call("season=2026/2027&limit=30&page=2");
  assert.equal(a2.total, 1420);
  assert.equal(sqlLog.length, 1);
  assert.doesNotMatch(sqlLog[0], /count\(\*\)/i);

  pub = { version: "vega-award-v3", computedAt: "2026-12-07T18:00:00.000Z", total: 1495 };
  sqlLog.length = 0;
  const a1New = await call("season=2026/2027&limit=30&page=1");
  assert.equal(a1New.total, 1495);
  assert.equal(sqlLog.length, 2);
});
