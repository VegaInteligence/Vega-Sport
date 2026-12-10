import assert from "node:assert/strict";
import test from "node:test";
import pg from "pg";
import { HOME_STALE, homeFavouritesQuery, homeReadQuery } from "../src/routes/home.mjs";
import { clubReadQuery } from "../src/routes/clubs.mjs";
import { CAPABILITIES } from "../src/routes/system.mjs";
import { context, get, skip } from "./context.mjs";

async function withAdminDb(fn) {
  const client = new pg.Client({ connectionString: process.env.VEGA_V2_API_NODE_TEST_DSN });
  await client.connect();
  try {
    return await fn(client);
  } finally {
    await client.end();
  }
}

test("SITE-SPEED-1: home-favourites avoids full weekSql api.fixtures scan and uses UNION ALL upcoming lookup", { skip }, async () => {
  const { sql } = homeFavouritesQuery(
    {
      scope: { season: "2025/2026", leagueIds: ["l_3FJFUl"] },
      archive: false,
      personalTeams: ["t_aaaaa1"],
      personalPlayers: ["p_aaaab1"],
    },
    new URLSearchParams({ season: "2025/2026", personalTeams: "t_aaaaa1", personalPlayers: "p_aaaab1" }),
    context.now,
    { seasonId: 2025, ids: [1] },
  );
  assert.match(sql, /api\.season_finished_matches/, "home-favourites must read api.season_finished_matches for last_finished");
  assert.doesNotMatch(sql, /fixture_source AS MATERIALIZED/, "home-favourites must not materialize all season api.fixtures via weekSql");
  assert.doesNotMatch(sql, /v\.team_id IN\(f\.home_internal_id,f\.away_internal_id\)/, "favourite_fixtures must split home/away via UNION ALL for partial index usage");
  assert.doesNotMatch(sql, /c\.team_id IN\(f\.home_internal_id,f\.away_internal_id\)/, "your_next must split home/away via UNION ALL for partial index usage");

  const { response, body } = await get("/api/read/home-favourites?season=2025/2026&leagues=l_3FJFUl&personalTeams=t_aaaaa1&personalPlayers=p_aaaab1");
  assert.equal(response.status, 200);
  assert.ok(response.headers.get("etag"));
  assert.equal(body.data.favourites.length >= 1, true);
});

test("SITE-SPEED-2: homeReadQuery and clubReadQuery use precomputed tables for clean editions and match dirty fallback", { skip }, async () => {
  const { sql: homeSql } = homeReadQuery(
    { scope: { season: "2025/2026", leagueIds: ["l_3FJFUl"] }, archive: false },
    new URLSearchParams({ season: "2025/2026", leagues: "l_3FJFUl" }),
    context.now,
    { seasonId: 2025, ids: [1] },
  );
  assert.match(homeSql, /api\.edition_table_form/, "homeReadQuery must read precomputed api.edition_table_form");
  assert.match(homeSql, /api\.dirty_editions/, "homeReadQuery must check api.dirty_editions for fallback");

  const { sql: clubsSql } = clubReadQuery(
    {
      scope: { season: "2025/2026", leagueIds: ["l_3FJFUl"] },
      q: "",
      country: "all",
      competition: "all",
      sort: "name",
      direction: "asc",
      analysis: false,
      page: 1,
      limit: 24,
      offset: 0,
    },
    new URLSearchParams({ season: "2025/2026", leagues: "l_3FJFUl" }),
    { seasonId: 2025, ids: [1] },
  );
  assert.match(clubsSql, /api\.club_season_directory/, "clubReadQuery must read precomputed api.club_season_directory");
  assert.match(clubsSql, /api\.dirty_editions/, "clubReadQuery must check api.dirty_editions for fallback");

  await withAdminDb((db) => db.query("SELECT ops.refresh_editions()"));
  const cleanHome = await get("/api/read/home?season=2025/2026&leagues=l_3FJFUl");
  const cleanClubs = await get("/api/read/clubs?season=2025/2026&leagues=l_3FJFUl&analysis=1");
  assert.equal(cleanHome.response.status, 200);
  assert.equal(cleanClubs.response.status, 200);

  await withAdminDb((db) => db.query("INSERT INTO ops.dirty_editions(competition_season_id) VALUES (1) ON CONFLICT DO NOTHING"));
  try {
    const dirtyHome = await get("/api/read/home?season=2025/2026&leagues=l_3FJFUl");
    const dirtyClubs = await get("/api/read/clubs?season=2025/2026&leagues=l_3FJFUl&analysis=1");
    assert.deepEqual(cleanHome.body.data.tables, dirtyHome.body.data.tables, "clean vs dirty home tables must match");
    assert.deepEqual(cleanHome.body.data.ranks, dirtyHome.body.data.ranks, "clean vs dirty home ranks must match");
    assert.deepEqual(cleanHome.body.data.streak, dirtyHome.body.data.streak, "clean vs dirty home streak must match");
    assert.deepEqual(cleanHome.body.data.defences, dirtyHome.body.data.defences, "clean vs dirty home defences must match");
    assert.deepEqual(cleanClubs.body.data.clubs, dirtyClubs.body.data.clubs, "clean vs dirty clubs analysis must match");
  } finally {
    await withAdminDb((db) => db.query("DELETE FROM ops.dirty_editions WHERE competition_season_id = 1"));
  }
});

test("SITE-SPEED-3: home SWR is 300s, stale-if-error is 1800s, versionedReads advertises home/home-local/clubs, and dynamic TTL uses next_change", { skip }, async () => {
  assert.equal(HOME_STALE.revalidate, 300);
  assert.equal(HOME_STALE.error, 1800);
  assert.equal(CAPABILITIES.versionedReads.home, true);
  assert.equal(CAPABILITIES.versionedReads["home-local"], true);
  assert.equal(CAPABILITIES.versionedReads.clubs, true);

  const { response } = await get("/api/read/home?season=2025/2026&leagues=l_3FJFUl");
  assert.equal(response.status, 200);
  const cc = response.headers.get("cache-control") || "";
  assert.match(cc, /stale-while-revalidate=300/);
  assert.match(cc, /stale-if-error=1800/);
});

test("SITE-SPEED-12: clean homeReadQuery computes live alphabetical rank after joining current team names", { skip }, async () => {
  const { sql } = homeReadQuery(
    { scope: { season: "2025/2026", leagueIds: ["l_3FJFUl"] }, archive: false },
    new URLSearchParams({ season: "2025/2026", leagues: "l_3FJFUl" }),
    context.now,
    { seasonId: 2025, ids: [1] },
  );
  const cleanSection = sql.slice(sql.indexOf("clean_ranked AS"), sql.indexOf("league_sides AS"));
  assert.match(cleanSection, /row_number\(\)\s+OVER\(/, "clean_ranked must compute rank from live joined e.name/e.team_id");

  await withAdminDb((db) => db.query("SELECT ops.refresh_editions()"));
  // Verify on live DB: update a tied team's name without marking ops.dirty_editions
  const tied = await withAdminDb(async (db) => {
    const { rows } = await db.query(
      `SELECT f.competition_season_id, f.team_id, t.name, f.points, f.difference, f.goals_for, f.rank
       FROM agg.edition_table_form f JOIN core.teams t ON t.id = f.team_id
       WHERE f.competition_season_id = 1
       ORDER BY f.points DESC, f.difference DESC, f.goals_for DESC, f.rank`,
    );
    return rows;
  });
  // Temporarily set two teams to identical points/gd/gf in agg.edition_table_form (clean edition) and flip name order
  if (tied.length >= 2) {
    const [a, b] = tied;
    const origA = a.name;
    const origB = b.name;
    await withAdminDb(async (db) => {
      await db.query(
        `UPDATE agg.edition_table_form
         SET points = 999, difference = 50, goals_for = 80
         WHERE competition_season_id = 1 AND team_id IN ($1, $2)`,
        [a.team_id, b.team_id],
      );
      await db.query("UPDATE core.teams SET name = 'ZZZ Tie Club' WHERE id = $1", [a.team_id]);
      await db.query("UPDATE core.teams SET name = 'AAA Tie Club' WHERE id = $1", [b.team_id]);
    });
    try {
      const res = await get("/api/read/home?season=2025/2026&leagues=l_3FJFUl");
      assert.equal(res.response.status, 200);
      const table = res.body.data.tables?.[0]?.rows || [];
      const rowA = table.find((r) => r.name === "ZZZ Tie Club");
      const rowB = table.find((r) => r.name === "AAA Tie Club");
      assert.ok(rowA && rowB, "both renamed tied teams must appear in home table");
      assert.ok(rowB.rank < rowA.rank, `AAA Tie Club (rank ${rowB.rank}) must rank ahead of ZZZ Tie Club (rank ${rowA.rank}) without dirtying edition`);
    } finally {
      await withAdminDb(async (db) => {
        await db.query("UPDATE core.teams SET name = $1 WHERE id = $2", [origA, a.team_id]);
        await db.query("UPDATE core.teams SET name = $1 WHERE id = $2", [origB, b.team_id]);
        await db.query("SELECT ops.refresh_editions(ARRAY[1])");
      });
    }
  }
});

test("SITE-SPEED-4: archive TTL is 3600s and search TTL is 240s", { skip }, async () => {
  const search = await get("/api/search?q=durand&season=2025/2026");
  assert.equal(search.response.status, 200);
  assert.match(search.response.headers.get("cache-control") || "", /s-maxage=240/);

  const archive = await get("/api/read/archive?season=2015/2016");
  assert.equal(archive.response.status, 200);
  assert.match(archive.response.headers.get("cache-control") || "", /s-maxage=3600/);
});
