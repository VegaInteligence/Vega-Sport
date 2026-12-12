import { test } from "node:test";
import assert from "node:assert/strict";
import pg from "pg";
import { get, skip } from "./context.mjs";
import { playerScoreJoinSql } from "../src/routes/rankings.mjs";

test("career history keeps older ranked seasons and gives Score Vega priority within each season", { skip }, async () => {
  const owner = new pg.Client({ connectionString: process.env.VEGA_V2_API_NODE_TEST_DSN });
  await owner.connect();
  try {
    await owner.query("UPDATE agg.player_power SET score=62.5, rank=7, role_rank=2 WHERE player_id=101 AND season_id=2024");
    const { body } = await get("/api/rankings/level/history?player=p_aaaab1");
    assert.deepEqual(body.seasons.map(({ season, score, rank, roleRank }) => [season, score, rank, roleRank]), [
      ["2024/2025", 62.5, 7, 2],
      ["2025/2026", 79.7, 1, 1],
    ]);
    assert.equal(body.seasons[0].position, "Avant-centre");
    assert.equal(body.seasons[0].minutes, 2400);
  } finally {
    await owner.end();
  }
});

test("club and directory agree when one player only has a legacy score", { skip }, async () => {
  const owner = new pg.Client({ connectionString: process.env.VEGA_V2_API_NODE_TEST_DSN });
  await owner.connect();
  try {
    await owner.query("UPDATE agg.player_power SET score=54.5, rank=4, role_rank=2 WHERE player_id=102 AND season_id=2025");
    const scope = "season=2025/2026&leagues=all";
    const club = (await get(`/api/read/club?${scope}&team=t_aaaaa1&include=appearances`)).body.data;
    assert.deepEqual(club.playerScores, { p_aaaab1: 79.7, p_aaaab2: 54.5 });
    for (const filter of ["", "&venue=home"]) {
      const result = await get(`/api/read/players?${scope}&sort=score&smin=52${filter}`);
      assert.deepEqual(result.body.data.players.map((p) => [p.id, p.power.score]), [["p_aaaab1", 79.7], ["p_aaaab2", 54.5]]);
    }
  } finally {
    await owner.end();
  }
});

test("scoring probes legacy rows only for missing levels and preserves the former full join", { skip }, async () => {
  const db = new pg.Client({ connectionString: process.env.VEGA_V2_API_NODE_TEST_DSN });
  await db.connect();
  try {
    const versions = () => db.query("SELECT player_id, xmin::text FROM agg.player_power WHERE season_id=2025 ORDER BY player_id");
    const before = await versions();
    await db.query("SET ROLE vega_read");
    const page = "SELECT unnest(ARRAY[101,102,103,104,999]) AS id";
    const current = `SELECT p.id, coalesce(lv.score,pp.score) score FROM (${page}) p ${playerScoreJoinSql("$1::smallint", "p.id")}`;
    const previous = `SELECT p.id, vs.score FROM (${page}) p LEFT JOIN (
        SELECT player_key,coalesce(lv.score,pp.score) score
        FROM (SELECT * FROM api.player_levels_keys WHERE season_id=$1::smallint) lv
        FULL JOIN (SELECT * FROM api.power_players_keys WHERE season_id=$1::smallint) pp USING(player_key)
      ) vs ON vs.player_key=p.id`;
    const diff = await db.query(`WITH a AS (${current}), b AS (${previous})
        (TABLE a EXCEPT ALL TABLE b) UNION ALL (TABLE b EXCEPT ALL TABLE a)`, [2025]);
    assert.deepEqual(diff.rows, []);
    const plan = (await db.query(`EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ${current}`, [2025])).rows[0]["QUERY PLAN"][0].Plan;
    assert.equal(plan["Temp Written Blocks"], 0);
    const nodes = (n) => [n, ...(n.Plans || []).flatMap(nodes)];
    const scans = nodes(plan).filter((n) => n["Relation Name"] === "player_power");
    assert.equal(scans.length, 1);
    assert.equal(scans[0]["Actual Loops"], 2); // 102 has no level, 999 has neither score.
    assert.ok(scans[0]["Actual Rows"] <= 1);
    await db.query("RESET ROLE");
    assert.deepEqual((await versions()).rows, before.rows);
  } finally {
    await db.end();
  }
});
