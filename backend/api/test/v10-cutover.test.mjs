// Strict TDD tests for #426 / VI-220 (Final cutover to Score Vega v10 & Award v2).
// Covers CUT-1 (/api/rankings/level/player positionCount + breakout),
// CUT-2 (/api/rankings/level/history), and CUT-3 (/api/read/players preferring api.player_levels).
import { test } from "node:test";
import assert from "node:assert/strict";
import { get, skip } from "./context.mjs";

test("CUT-1: /api/rankings/level/player returns positionCount and breakout (including breakout-only fallback)", { skip }, async () => {
  const { response, body } = await get("/api/rankings/level/player?season=2025/2026&player=p_aaaab1");
  assert.equal(response.status, 200);
  assert.equal(body.player.positionCount, 1, "p_aaaab1 is 1 of 1 centre_forward in men's universe");
  assert.equal(body.player.breakout, null, "p_aaaab1 is not flagged as a breakout");

  // p_aaaab3 is both in player_levels (goalkeeper, measured=false) AND flagged as breakout in seed.py
  const keeperRes = await get("/api/rankings/level/player?season=2025/2026&player=p_aaaab3");
  assert.equal(keeperRes.response.status, 200);
  assert.equal(keeperRes.body.player.positionCount, 1);
  assert.equal(keeperRes.body.player.provisionalReason, "keeper_data");
  assert.ok(keeperRes.body.player.breakout, "flagged keeper must expose breakout metadata on /api/rankings/level/player");
  assert.equal(keeperRes.body.player.breakout.percentile, 91.3);
  assert.equal(keeperRes.body.player.breakout.minutes, 180);
});

test("CUT-2: /api/rankings/level/history returns multi-season level rows ordered by season and validates params", { skip }, async () => {
  const { response, body } = await get("/api/rankings/level/history?player=p_aaaab1");
  assert.equal(response.status, 200);
  assert.equal(body.id, "p_aaaab1");
  assert.equal(body.seasons.length, 1);
  assert.deepEqual(body.seasons[0], {
    season: "2025/2026",
    score: 79.7,
    rank: 1,
    positionRank: 1,
    roleRank: 1,
    position: "Avant-centre",
    positionKey: "centre_forward",
    team: "Olympique Été",
    minutes: 260,
    provisional: false,
    provisionalReason: null,
  });

  // Unmeasured keeper marks provisional=true with keeper_data
  const keeper = (await get("/api/rankings/level/history?player=p_aaaab3")).body;
  assert.equal(keeper.seasons[0].provisional, true);
  assert.equal(keeper.seasons[0].provisionalReason, "keeper_data");

  // Player without level rows -> 404; invalid/missing params -> 400
  assert.equal((await get("/api/rankings/level/history?player=p_aaaab2")).response.status, 404);
  assert.equal((await get("/api/rankings/level/history?player=bad")).response.status, 400);
  assert.equal((await get("/api/rankings/level/history")).response.status, 400);
});

test("CUT-3: /api/read/players serves Score Vega from api.player_levels with fallback to api.power_players", { skip }, async () => {
  const { response, body } = await get("/api/read/players?season=2025/2026&leagues=all");
  assert.equal(response.status, 200);
  const byId = new Map(body.data.players.map((p) => [p.id, p]));
  // p_aaaab1 has score 79.7 in api.player_levels (vs 87.5 in legacy api.power_players)
  assert.equal(byId.get("p_aaaab1").power.score, 79.7);
  assert.equal(byId.get("p_aaaab1").power.position, "Avant-centre");
  assert.equal(byId.get("p_aaaab1").power.ownContribution, 14.2);
  assert.equal(byId.get("p_aaaab1").power.clubLevel, 7.2);
  // p_aaaab4 has attacking_midfielder in api.player_levels (vs winger in legacy api.power_players)
  assert.equal(byId.get("p_aaaab4").power.position, "Milieu offensif");
  assert.equal(byId.get("p_aaaab4").power.role, "attacking_midfielder");
  // p_aaaab3 has score 40.5 in api.player_levels with keeper_data (null in legacy power_players)
  assert.equal(byId.get("p_aaaab3").power.score, 40.5);
  assert.equal(byId.get("p_aaaab3").power.provisionalReason, "keeper_data");

  // ranking=score orders by player_levels score descending
  const ranked = (await get("/api/read/players?season=2025/2026&leagues=all&ranking=score")).body;
  assert.deepEqual(ranked.data.players.map((p) => p.id), ["p_aaaab1", "p_aaaab4", "p_aaaab3"]);
});
