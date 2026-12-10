// Read API batching, version caching, home compaction & cache-control optimisations (GH #340 / VI-187), red-before-code.
// Failure modes: docs/audits/2026-12-01/perf-backend-failure-modes.md (PERF-API-1..5).
import { test } from "node:test";
import assert from "node:assert/strict";
import { context, get, skip } from "./context.mjs";
import { createHandler } from "../src/handler.mjs";
import { createDataVersions, VERSION_SQL } from "../src/data-versions.mjs";
import { cacheHeaders, send, staleHeaders } from "../src/http.mjs";
import { HOME_STALE } from "../src/routes/home.mjs";
import { playerRollupQuery } from "../src/routes/players.mjs";

const NOW = Date.parse("2025-09-06T12:00:00Z");

function traced(read = context.reader.read, opts = {}) {
  const statements = [];
  const handle = createHandler({
    read: async (sql, ...rest) => {
      statements.push(sql);
      return read(sql, ...rest);
    },
    mediaBase: "https://media.test/",
    clock: () => NOW,
    versions: { strict: true, ...opts.versions },
  });
  const ask = async (path, headers = {}, method = "GET") => {
    statements.length = 0;
    const response = await handle(new Request("https://api.test" + path, { headers, method }));
    const text = response.status === 304 || method === "HEAD" ? "" : await response.text();
    const body = text ? JSON.parse(text) : null;
    return { status: response.status, headers: response.headers, body, statements: [...statements] };
  };
  return { ask };
}

test("PERF-API-1: data-versions remains 100% authoritative (never caches stale versions across requests or skips v2 ETags)", async () => {
  let version = "v1";
  let versionCalls = 0;
  const read = async (sql) => {
    if (sql === VERSION_SQL) {
      versionCalls++;
      return [{ version }];
    }
    return [{ ok: 1 }];
  };
  const serve = createDataVersions(read);
  const spec = { family: "catalog", reads: ["api.probe_a"], ttl: 120 };
  const build = async (r) => ({ rows: await r("SELECT 1 FROM api.probe_a") });

  const first = await serve(new Request("https://api.test/api/p?a=1"), new URLSearchParams("a=1"), spec, build);
  assert.equal(first.status, 200);
  assert.equal(versionCalls, 1);
  const tag1 = first.headers.get("etag");
  assert.match(tag1, /^W\/"catalog-v2-/);

  // Matching conditional request answers 304 in 1 query (VERSION_SQL only).
  const hit = await serve(
    new Request("https://api.test/api/p?a=1", { headers: { "if-none-match": tag1 } }),
    new URLSearchParams("a=1"),
    spec,
    build,
  );
  assert.equal(hit.status, 304);
  assert.equal(versionCalls, 2);

  // Writer changes DB version; next cold OR conditional request immediately observes the new version (no Lambda-local drift).
  version = "v2";
  const cond = await serve(
    new Request("https://api.test/api/p?a=1", { headers: { "if-none-match": tag1 } }),
    new URLSearchParams("a=1"),
    spec,
    build,
  );
  assert.equal(cond.status, 200, "conditional request must immediately detect DB change");
  assert.equal(versionCalls, 3);
  assert.notEqual(cond.headers.get("etag"), tag1);
});

test("PERF-API-2: playerRollupQuery for detail=profile avoids correlated api.match_keys subqueries and multi-scans", () => {
  const { sql } = playerRollupQuery(
    {
      scope: { season: "2025/2026", leagueIds: null },
      page: 1, limit: 3000, offset: 0, whole: true, profiles: true, pin: null,
      q: "", positions: [], groups: ["O"], from: "", to: "", match: "all", conditions: [],
      minutes: 1, grade: null, role: "all", venue: "all", result: "all",
      basis: "perMatch", sort: "grade", direction: "desc", ranking: "",
    },
    new URLSearchParams("season=2025/2026&leagues=all&detail=profile&group=O&whole=1"),
    { seasonId: 2025, ids: [1] },
  );
  assert.doesNotMatch(sql, /\(SELECT mk\.public_id FROM api\.match_keys/, "must not run per-row correlated api.match_keys subqueries");
  assert.doesNotMatch(sql, /\(SELECT jsonb_agg\(x\.public_id.*FROM api\.team_keys/, "must not run per-row correlated api.team_keys subqueries");
  assert.match(sql, /LEFT JOIN LATERAL[\s\S]*FROM api\.player_list_editions r/, "must probe indexed player_list_editions via LATERAL to prevent O(N^2) nested loops on whole=1");
  assert.match(sql, /LEFT JOIN LATERAL[\s\S]*FROM api\.player_list_teams r/, "must probe indexed player_list_teams via LATERAL");
});

test("PERF-API-2 & PERF-API-3: batched SQL query counts across hot routes (excluding PR #287 routes)", { skip }, async () => {
  const { ask } = traced();

  // /api/read/players: inlines power into main query (no extra power_players/power_player_roles queries).
  const players = await ask("/api/read/players?season=2025/2026&leagues=all");
  assert.equal(players.status, 200);
  assert.ok(players.body.data.players.length > 0);
  assert.ok(players.statements.length <= 2, `/api/read/players ran ${players.statements.length} queries (expected <=2)`);

  // /api/read/clubs: inlines power_clubs + referenceLevel into clubReadQuery.
  const clubs = await ask("/api/read/clubs?season=2025/2026&leagues=all");
  assert.equal(clubs.status, 200);
  assert.ok(clubs.body.data.clubs.length > 0);
  assert.ok(clubs.statements.length <= 3, `/api/read/clubs ran ${clubs.statements.length} queries (expected <=3)`);
  assert.ok(!clubs.statements.some((s) => s.includes("FROM api.power_clubs") && !s.includes("/*vega:v2:clubs*/")), "power_clubs must be inlined in clubs query");

  // /api/rankings/power?scope=all, /api/rankings/level, /api/rankings/award: 1 data query after data_version (scalar count + indexed LIMIT), ORDER BY player_key.
  for (const path of [
    "/api/rankings/power?kind=players&scope=all&season=2025/2026",
    "/api/rankings/level?season=2025/2026",
    "/api/rankings/award?season=2025/2026",
  ]) {
    const r = await ask(path);
    assert.equal(r.status, 200, path);
    assert.equal(r.statements.length, 2, `${path}: expected 2 statements (data_version + 1 query), got ${r.statements.length}`);
    assert.match(r.statements[1], /SELECT count\(\*\)::int FROM/i, `${path} must compute total via scalar count in the same single statement (avoiding WindowAgg over 40k rows)`);
    assert.doesNotMatch(r.statements[1], /ORDER BY[^;]*\bplayer_id\b/, `${path} must order by player_key, not computed player_id`);
    // Out-of-range page still returns 200 with empty rows and real total > 0.
    const empty = await ask(path + "&page=999");
    assert.equal(empty.status, 200, `${path}&page=999`);
    assert.deepEqual(empty.body.rows, []);
    assert.ok(empty.body.total > 0);
  }

  // /api/forecasts/season: batched into <=2 statements (data_version + 1 query).
  const forecast = await ask("/api/forecasts/season?competition=l_3FJFUl&season=2025/2026");
  assert.equal(forecast.status, 200);
  assert.ok(forecast.statements.length <= 2, `/api/forecasts/season ran ${forecast.statements.length} queries (expected <=2)`);

  // /api/players/{id}/similar (both plain and replacement limit=10): batched into <=3 statements and zero api.public_id('team',...).
  for (const path of ["/api/players/p_aaaab1/similar?season=2025/2026", "/api/players/p_aaaab1/similar?season=2025/2026&limit=10"]) {
    const similar = await ask(path);
    assert.equal(similar.status, 200, path);
    assert.ok(similar.statements.length <= 3, `${path} ran ${similar.statements.length} queries (expected <=3)`);
    assert.ok(!similar.statements.some((s) => s.includes("api.public_id('team'")), `${path} must not call api.public_id('team', ...)`);
  }

  // /api/nations: batched into 2 statements (data_version + 1 query).
  const nations = await ask("/api/nations?season=2025/2026");
  assert.equal(nations.status, 200);
  assert.equal(nations.statements.length, 2, `/api/nations ran ${nations.statements.length} queries (expected 2)`);

  // /api/read/archive: batched into 2 statements (archiveMeta + single snapshot query).
  const archive = await ask("/api/read/archive?season=2015/2016");
  assert.equal(archive.status, 200);
  assert.equal(archive.statements.length, 2, `/api/read/archive ran ${archive.statements.length} queries (expected 2)`);
});

test("PERF-API-4: /api/read/home applies presentHome compaction without media=1 while keeping smoke/frontend fields", { skip }, async () => {
  const { response, body } = await get("/api/read/home?season=2025/2026&leagues=all");
  assert.equal(response.status, 200);
  const d = body.data;
  // Compacted: unused leaders.grade dropped, results drop empty stats/shots/coverage/players.
  assert.equal(d.leaders.grade, undefined, "compacted home must drop unused leaders.grade");
  assert.equal(d.results[0].stats, undefined, "compacted home results must drop empty stats");
  // Essential smoke-favourites & site-speed fields retained.
  assert.ok(d.potw.teamId, "potw.teamId must remain for smoke-favourites.mjs");
  assert.ok(d.potw.date, "potw.date must remain for smoke-favourites.mjs");
  assert.ok(d.leaders.goals[0].teamId, "leaders.goals[].teamId must remain for smoke-favourites.mjs");
  assert.equal(d.tables[0].rows[0].rank, 1, "tables[].rows[].rank must remain");
});

test("PERF-API-5: Cache-Control emits non-zero browser max-age for non-live 200s, preserves max-age=0 & short SWR on live/404/private, and raises SWR on versioned routes", { skip }, async () => {
  // Helper behavior: live/in-play (< 60s) keeps max-age=0 & short SWR <= 30s; current (>=60s) gets max-age=30 & SWR up to 600s; archived (>=3600s) gets max-age=300 & SWR up to 86400s.
  assert.match(cacheHeaders(2, 0)["Cache-Control"], /max-age=0,\s*s-maxage=2\b/);
  assert.match(cacheHeaders(15, 30)["Cache-Control"], /max-age=0,\s*s-maxage=15,\s*stale-while-revalidate=30\b/);
  assert.match(cacheHeaders(60, 300)["Cache-Control"], /max-age=30,\s*s-maxage=60\b/);
  assert.match(cacheHeaders(3600, 18000)["Cache-Control"], /max-age=300,\s*s-maxage=3600,\s*stale-while-revalidate=18000\b/);
  assert.match(staleHeaders(120, HOME_STALE)["Cache-Control"], /max-age=30,\s*s-maxage=120\b/);
  assert.match(staleHeaders(3600, HOME_STALE)["Cache-Control"], /max-age=300,\s*s-maxage=3600\b/);

  // send() default SWR caps: live ttl=15 -> max-age=0, swr=30; current ttl=180 -> max-age=30, swr=600; archived ttl=3600 -> max-age=300, swr=18000.
  const liveRes = send(new Request("https://api.test/api/live"), { ok: 1 }, 200, { ttl: 15 });
  assert.match(liveRes.headers.get("cache-control"), /max-age=0,\s*s-maxage=15,\s*stale-while-revalidate=30\b/);
  const curRes = send(new Request("https://api.test/api/cur"), { ok: 1 }, 200, { ttl: 180 });
  assert.match(curRes.headers.get("cache-control"), /max-age=30,\s*s-maxage=180,\s*stale-while-revalidate=600\b/);
  const archRes = send(new Request("https://api.test/api/arch"), { ok: 1 }, 200, { ttl: 3600 });
  assert.match(archRes.headers.get("cache-control"), /max-age=300,\s*s-maxage=3600,\s*stale-while-revalidate=18000\b/);

  // 404 keeps max-age=0 so errors are not stuck in browser cache.
  const err404 = send(new Request("https://api.test/api/missing"), { error: 1 }, 404, { ttl: 60 });
  assert.match(err404.headers.get("cache-control"), /max-age=0,\s*s-maxage=60\b/);

  // Real endpoints: manifest s-maxage>=60 + max-age=30; finished match >48h old s-maxage=3600 + max-age=300.
  const manifest = await get("/api/dashboard/manifest");
  assert.match(manifest.response.headers.get("cache-control"), /max-age=30,\s*s-maxage=60\b/);

  // m_aaaaa1 in seed was played 2025-09-01 vs NOW 2025-09-06 (>48h old) -> immutable-tier 3600s edge / 300s browser.
  const oldMatch = await get("/api/matches/m_aaaaa1/summary");
  assert.equal(oldMatch.response.status, 200);
  assert.match(oldMatch.response.headers.get("cache-control"), /max-age=300,\s*s-maxage=3600\b/);

  // m_aaaaa5 was played 2025-09-05 (<48h old) -> current finished tier s-maxage=120 / max-age=30.
  const recentMatch = await get("/api/matches/m_aaaaa5/summary");
  assert.equal(recentMatch.response.status, 200);
  assert.match(recentMatch.response.headers.get("cache-control"), /max-age=30,\s*s-maxage=120\b/);

  // Current players list gets s-maxage=120 + max-age=30; detail=profile gets s-maxage=300 (current) / 3600 (archived).
  const players = await get("/api/read/players?season=2025/2026&leagues=all");
  assert.match(players.response.headers.get("cache-control"), /max-age=30,\s*s-maxage=120\b/);

  const profiles = await get("/api/read/players?season=2025/2026&leagues=all&detail=profile");
  assert.equal(profiles.response.status, 200);
  assert.match(profiles.response.headers.get("cache-control"), /max-age=30,\s*s-maxage=300,\s*stale-while-revalidate=600\b/);

  const clubs = await get("/api/read/clubs?season=2025/2026&leagues=all");
  assert.match(clubs.response.headers.get("cache-control"), /max-age=30,\s*s-maxage=120\b/);
});
