// Tests-first suite for GH #394 / VI-207 (SP-4, SP-5, SP-6, SP-7):
// - /api/read/home & /api/read/home-local semantic 304 across 5-min rollover + singleflight coalescing
// - /api/read/club?played=1&detail=preview + /api/read/player?detail=summary SQL teamStats skip
// - /api/fixtures/season?detail=nav edition-versioned 304 & compact payload
// - /api/clubs/europe/summary single-request European pool aggregates with parity
// - /api/read/players minTotalMinutes, teams, and versioned directory 304
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import pg from "pg";
import { context, get, skip } from "./context.mjs";
import { createHandler } from "../src/handler.mjs";
import { homeReadQuery } from "../src/routes/home.mjs";
import { actorQuery } from "../src/routes/actors.mjs";
import { seasonFixtures } from "../src/routes/matches.mjs";

const queries = (response) => {
  const st = response.headers.get("server-timing") || "";
  const m = /desc="(\d+) quer/.exec(st);
  return m ? Number(m[1]) : null;
};

let owner;
before(async () => {
  if (skip) return;
  owner = new pg.Client({ connectionString: process.env.VEGA_V2_API_NODE_TEST_DSN });
  await owner.connect();
});
after(() => owner?.end());

test("SP-4: /api/read/home returns 304 across 5-min rollover, invalidates on kickoff/midnight/edition, and coalesces concurrent cold calls", { skip }, async () => {
  // Verify homeReadQuery uses rules.upcoming_days rather than hardcoded 7 days in next_change
  const { sql } = homeReadQuery(
    { scope: { season: "2025/2026", leagueIds: ["l_3FJFUl"] }, archive: false },
    new URLSearchParams({ season: "2025/2026", leagues: "l_3FJFUl" }),
    context.now,
    { seasonId: 2025, ids: [1] },
  );
  assert.doesNotMatch(sql, /kickoff\s*-\s*interval\s*'7 days'/, "next_change must use rules.upcoming_days, not literal 7 days");

  const path = "/api/read/home?season=2025/2026&leagues=l_3FJFUl";
  const first = await get(path);
  assert.equal(first.response.status, 200);
  const etag = first.response.headers.get("etag");
  assert.ok(etag);

  const savedNow = context.now;
  try {
    // Advance clock by 6 minutes (across 5-min bucket boundary!), still before 19:00 UTC kickoff & same Paris day
    context.now = savedNow + 6 * 60_000;
    const rollover = await get(path, { "if-none-match": etag });
    assert.equal(rollover.response.status, 304, "Unchanged home across 5-min bucket MUST return 304");
    assert.equal(rollover.response.headers.get("etag"), etag);
    assert.ok(queries(rollover.response) <= 2, `304 validator should run <= 2 queries, ran ${queries(rollover.response)}`);

    // Advance past m_aaaaa6 kickoff (2025-09-06T19:00:00Z): ETag MUST change -> 200!
    context.now = Date.parse("2025-09-06T19:05:00Z");
    const afterKickoff = await get(path, { "if-none-match": etag });
    assert.equal(afterKickoff.response.status, 200, "Crossing a match kickoff MUST invalidate ETag");
    assert.notEqual(afterKickoff.response.headers.get("etag"), etag);

    // Generation-pinned home MUST ALSO invalidate across kickoff (not return stale 304 on same Paris day)!
    context.now = savedNow;
    const gen = first.body.meta.generation;
    const pinnedPath = `${path}&generation=${gen}`;
    const pinnedFirst = await get(pinnedPath);
    assert.equal(pinnedFirst.response.status, 200);
    const pinnedEtag = pinnedFirst.response.headers.get("etag");
    context.now = Date.parse("2025-09-06T19:05:00Z");
    const pinnedAfterKickoff = await get(pinnedPath, { "if-none-match": pinnedEtag });
    assert.equal(pinnedAfterKickoff.response.status, 200, "Generation-pinned home MUST invalidate across kickoff");
    assert.notEqual(pinnedAfterKickoff.response.headers.get("etag"), pinnedEtag);

    // Advance across Paris midnight (2025-09-07T00:05:00+02:00 = 2025-09-06T22:05:00Z): ETag MUST change -> 200!
    context.now = Date.parse("2025-09-06T22:05:00Z");
    const afterMidnight = await get(path, { "if-none-match": afterKickoff.response.headers.get("etag") });
    assert.equal(afterMidnight.response.status, 200, "Crossing Paris midnight MUST invalidate ETag");
  } finally {
    context.now = savedNow;
  }

  // Singleflight coalescing: two concurrent cold calls on a fresh handler run only 1 home payload query!
  let homeSqlCalls = 0;
  const countingRead = {
    read: async (q, values, opts) => {
      if (String(q).includes("/*vega:v2:home*/")) homeSqlCalls += 1;
      return context.reader.read(q, values, opts);
    },
  };
  const handler = createHandler({ read: countingRead.read, clock: () => context.now });
  const req1 = new Request(`https://api.test${path}`);
  const req2 = new Request(`https://api.test${path}`);
  const [r1, r2] = await Promise.all([handler(req1), handler(req2)]);
  assert.equal(r1.status, 200);
  assert.equal(r2.status, 200);
  assert.equal(homeSqlCalls, 1, `Concurrent cold home reads should coalesce into 1 SQL query, ran ${homeSqlCalls}`);

  // home-local: also returns 304 across 5-min rollover!
  const localPath = "/api/read/home-local?season=2025/2026&country=FRA";
  const l1 = await get(localPath);
  assert.equal(l1.response.status, 200);
  const localEtag = l1.response.headers.get("etag");
  try {
    context.now = savedNow + 6 * 60_000;
    const l2 = await get(localPath, { "if-none-match": localEtag });
    assert.equal(l2.response.status, 304, "Unchanged home-local across 5-min rollover MUST return 304");
  } finally {
    context.now = savedNow;
  }
});

test("SP-5: /api/read/club supports played=1 and detail=preview with parity & smaller payload; read/player?detail=summary skips teamStats in SQL", { skip }, async () => {
  // Team t_aaaaa2 plays finished matches AND upcoming m_aaaaa6 in seed
  const full = await get("/api/read/club?season=2025/2026&leagues=all&team=t_aaaaa2&include=appearances&limit=100");
  assert.equal(full.response.status, 200);
  const fullIds = full.body.data.fixtures.map((f) => f.id);
  assert.ok(fullIds.includes("m_aaaaa6"), "seed t_aaaaa2 should include upcoming m_aaaaa6 without played=1");

  const playedOnly = await get("/api/read/club?season=2025/2026&leagues=all&team=t_aaaaa2&played=1&include=appearances&detail=preview&limit=100");
  assert.equal(playedOnly.response.status, 200);
  assert.ok(playedOnly.body.data.fixtures.every((f) => f.status === "finished"), "played=1 must exclude not_started fixtures");
  assert.ok(!playedOnly.body.data.fixtures.some((f) => f.id === "m_aaaaa6"));
  assert.equal(playedOnly.body.data.meta.detail, "preview");
  assert.equal(playedOnly.body.data.meta.appearancesLoaded, true);
  assert.ok(playedOnly.body.data.matches.some((m) => m.stats.length > 0), "preview must retain club match team stats");
  assert.ok(playedOnly.body.data.appearances.length > 0, "preview with include=appearances must return compact appearances");
  // Required fields for inForm / greatAbsent / clubSquad on each appearance
  const sampleApp = playedOnly.body.data.appearances[0];
  for (const field of ["id", "matchId", "playerId", "teamId", "name", "minutes", "date"]) {
    assert.ok(Object.hasOwn(sampleApp, field), `preview appearance missing field ${field}`);
  }
  // Validation: played=0 -> 400; player played=1 -> 400; invalid detail -> 400; preview+shots -> 400
  assert.equal((await get("/api/read/club?season=2025/2026&leagues=all&team=t_aaaaa2&played=0")).response.status, 400);
  assert.equal((await get("/api/read/player?season=2025/2026&leagues=all&player=p_aaaab1&played=1")).response.status, 400);
  assert.equal((await get("/api/read/club?season=2025/2026&leagues=all&team=t_aaaaa2&detail=bogus")).response.status, 400);
  assert.equal((await get("/api/read/club?season=2025/2026&leagues=all&team=t_aaaaa2&detail=preview&include=shots")).response.status, 400);

  // Opening-day parity: a club with 0 finished matches under played=1 MUST still return its own row in teams!
  const emptyClub = await get("/api/read/club?season=2025/2026&leagues=l_999999&team=t_aaaaa2&played=1&detail=preview&limit=100");
  assert.equal(emptyClub.response.status, 200);
  assert.equal(emptyClub.body.data.fixtures.length, 0);
  assert.ok(emptyClub.body.data.teams.some((t) => t.id === "t_aaaaa2" && t.name), "played=1 with 0 finished matches must still return the club in teams");

  // read/player?detail=summary must NOT query match_team_sides in SQL!
  const playerSummaryReq = actorQuery("player", { season: "2025/2026", leagueIds: null }, "p_aaaab1", new Set(), { page: 1, limit: 100, offset: 0 }, null, { seasonId: 2025, ids: [], actorId: 1 }, { detail: "summary" });
  assert.doesNotMatch(playerSummaryReq.sql, /api\.match_team_sides/, "read/player?detail=summary must skip match_team_sides in SQL");
  const ps = await get("/api/read/player?season=2025/2026&leagues=all&player=p_aaaab1&detail=summary&limit=100");
  assert.equal(ps.response.status, 200);
  assert.ok(ps.body.data.matches.every((m) => m.stats.length === 0));
});

test("SP-5: /api/fixtures/season?detail=nav returns compact nav payload and edition-versioned 304 in 1 statement", { skip }, async () => {
  const full = await get("/api/fixtures/season?league=l_3FJFUl&season=2025/2026");
  const nav = await get("/api/fixtures/season?league=l_3FJFUl&season=2025/2026&detail=nav");
  assert.equal(nav.response.status, 200);
  assert.equal(nav.body.data.matches.length, full.body.data.matches.length);
  assert.deepEqual(
    nav.body.data.matches.map((m) => [m.id, m.status, m.score_home, m.score_away, m.home_team.id, m.away_team.id]),
    full.body.data.matches.map((m) => [m.id, m.status, m.score_home, m.score_away, m.home_team.id, m.away_team.id]),
  );
  assert.ok(JSON.stringify(nav.body).length < JSON.stringify(full.body).length, "detail=nav must be smaller than full");
  assert.match(nav.body.meta.version, /^[a-f0-9]{16}$/);
  assert.equal((await get("/api/fixtures/season?league=l_3FJFUl&season=2025/2026&detail=bogus")).response.status, 400);

  // Conditional 304 in 1 statement, surviving an unrelated global publication bump!
  const etag = nav.response.headers.get("etag");
  await owner.query("UPDATE ops.publication SET generation = generation + 1");
  try {
    const again = await get("/api/fixtures/season?league=l_3FJFUl&season=2025/2026&detail=nav", { "if-none-match": etag });
    assert.equal(again.response.status, 304, "detail=nav must return 304 after unrelated publication bump");
    assert.equal(queries(again.response), 1, "detail=nav 304 must take 1 SQL statement");
  } finally {
    await owner.query("UPDATE ops.publication SET generation = generation - 1");
  }
  // HEAD on >1000 fixtures must return 413 just like GET (GH129-l/o)
  const overRows = Array.from({ length: 1001 }, (_, i) => ({
    id: `m_${String(i).padStart(6, "0")}`,
    season: "2025/2026",
    native_season: "2025/2026",
    day: "2025-09-01",
    time_utc: "2025-09-01T19:00:00Z",
    status: "finished",
    round_name: "1",
    has_playoff: false,
    home_team_id: "t_aaaaa1",
    home_name: "A",
    home_image_url: null,
    away_team_id: "t_aaaaa2",
    away_name: "B",
    away_image_url: null,
    score_home: 1,
    score_away: 0,
    score_penalty_home: null,
    score_penalty_away: null,
  }));
  const mockRead = async (sql) =>
    sql.includes("FROM api.editions e")
      ? [{ editions: [[1, 1, null, 1001, 1001, 1001, 20]], total_matches: 1001 }]
      : [{ version: "1", rows: overRows }];
  const headParams = new URLSearchParams({ league: "l_3FJFUl", season: "2025/2026", detail: "nav" });
  await assert.rejects(
    () => seasonFixtures(new Request("https://api.test/api/fixtures/season?" + headParams, { method: "HEAD" }), headParams, mockRead),
    (err) => err?.status === 413,
    "HEAD on >1000 nav fixtures must reject with 413 matching GET",
  );
});

test("SP-6: /api/clubs/europe/summary returns single-call versioned pool aggregates with 304 in 1 statement", { skip }, async () => {
  const head = await get("/api/clubs/europe?season=2025/2026");
  const summary = await get("/api/clubs/europe/summary?season=2025/2026");
  assert.equal(summary.response.status, 200);
  assert.deepEqual(summary.body.data.leagues, head.body.data.leagues);
  assert.deepEqual(summary.body.data.uefa, head.body.data.uefa);
  assert.deepEqual(summary.body.data.levels, head.body.data.levels);
  assert.equal(summary.body.data.clubs.length, head.body.data.clubs.length);
  // Each club carries pre-aggregated domestic & european match summaries matching /api/clubs/europe/matches!
  const t1 = summary.body.data.clubs.find((c) => c.id === "t_aaaaa1");
  assert.ok(t1?.domestic && t1?.european, "club summary must include domestic & european aggregates");
  assert.equal(t1.domestic.played, 3);
  assert.equal(t1.domestic.points, 4);
  assert.equal(t1.domestic.gf, 2);
  assert.equal(t1.domestic.ga, 1);
  // Parity check against raw /api/clubs/europe/matches!
  const rawMatches = (await get("/api/clubs/europe/matches?season=2025/2026&league=l_3FJFUl")).body.data.matches;
  const t1Raw = rawMatches.filter((m) => m.home.id === "t_aaaaa1" || m.away.id === "t_aaaaa1");
  assert.deepEqual(t1.european.matchIds.sort(), t1Raw.map((m) => m.id).sort());

  const etag = summary.response.headers.get("etag");
  assert.match(etag, /^W\/"versioned-/);
  const again = await get("/api/clubs/europe/summary?season=2025/2026", { "if-none-match": etag });
  assert.equal(again.response.status, 304);
  assert.equal(queries(again.response), 1);

  // Same-edition UEFA ranking resource_versions bump MUST invalidate /api/clubs/europe/summary ETag!
  const uefaEd = await owner.query("SELECT id FROM core.ranking_editions WHERE kind='uefa_clubs' AND provider='uefa' ORDER BY label DESC LIMIT 1");
  if (uefaEd.rows.length) {
    const edId = uefaEd.rows[0].id;
    await owner.query(
      `INSERT INTO ops.resource_versions(resource_kind, resource_id, version) VALUES ('ranking', $1, 1)
       ON CONFLICT (resource_kind, resource_id) DO UPDATE SET version = ops.resource_versions.version + 1`,
      [edId],
    );
    const afterUefa = await get("/api/clubs/europe/summary?season=2025/2026", { "if-none-match": etag });
    assert.equal(afterUefa.response.status, 200, "In-edition UEFA ranking version bump must invalidate summary ETag");
    assert.notEqual(afterUefa.response.headers.get("etag"), etag);
  }

  const manifest = (await get("/api/dashboard/manifest")).body;
  assert.equal(manifest.capabilities.europePoolSummary, true);
  assert.equal(manifest.capabilities.playedClub, true);
  assert.equal(manifest.capabilities.navSeasonFixtures, true);
});

test("SP-7: /api/read/players supports minTotalMinutes, teams filter, and versioned directory 304", { skip }, async () => {
  const all = await get("/api/read/players?season=2025/2026&leagues=l_3FJFUl&detail=profile&whole=1&minutes=0&basis=total&sort=name&direction=asc");
  assert.equal(all.response.status, 200);
  assert.ok(all.body.data.players.length >= 2);

  // Filter by minTotalMinutes
  const minFiltered = await get("/api/read/players?season=2025/2026&leagues=l_3FJFUl&detail=profile&whole=1&minutes=0&minTotalMinutes=200&basis=total&sort=name&direction=asc");
  assert.equal(minFiltered.response.status, 200);
  assert.ok(minFiltered.body.data.players.every((p) => p.profile.minutes >= 200));
  const expectedMin = all.body.data.players.filter((p) => p.profile.minutes >= 200).map((p) => p.id);
  assert.deepEqual(minFiltered.body.data.players.map((p) => p.id), expectedMin);

  // Filter by teams
  const teamFiltered = await get("/api/read/players?season=2025/2026&leagues=l_3FJFUl&detail=profile&whole=1&minutes=0&teams=t_aaaaa1&basis=total&sort=name&direction=asc");
  assert.equal(teamFiltered.response.status, 200);
  const expectedTeam = all.body.data.players.filter((p) => p.profile.teamIds.includes("t_aaaaa1")).map((p) => p.id);
  assert.deepEqual(teamFiltered.body.data.players.map((p) => p.id), expectedTeam);

  // Reject invalid minTotalMinutes / teams
  assert.equal((await get("/api/read/players?season=2025/2026&leagues=l_3FJFUl&minTotalMinutes=-5")).response.status, 400);
  assert.equal((await get("/api/read/players?season=2025/2026&leagues=l_3FJFUl&teams=bad_id")).response.status, 400);

  // Versioned directory read (without generation=) returns 304 on unchanged If-None-Match!
  const dir = await get("/api/read/players?season=2025/2026&leagues=l_3FJFUl&limit=20&page=1");
  assert.equal(dir.response.status, 200);
  const dirEtag = dir.response.headers.get("etag");
  assert.match(dirEtag, /^W\/"versioned-/);
  const dirAgain = await get("/api/read/players?season=2025/2026&leagues=l_3FJFUl&limit=20&page=1", { "if-none-match": dirEtag });
  assert.equal(dirAgain.response.status, 304);
  assert.ok(queries(dirAgain.response) <= 2);

  const manifest = (await get("/api/dashboard/manifest")).body;
  assert.equal(manifest.capabilities.versionedReads.players, true);
  assert.equal(manifest.capabilities.playerCohortFilters, true);
});
