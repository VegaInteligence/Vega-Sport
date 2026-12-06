/**
 * GH #441 / VI-227 — Backend Read API tests (written BEFORE implementation):
 *  - GET /api/read/players accepts smin (Score Vega minimal, 0..100) on both
 *    indexed rollup (playerRollupQuery) and appearance (playerReadQuery) paths,
 *    joining api.player_levels / api.power_players even when ranking="" or sort!="score",
 *    while preserving backward compatibility for legacy gmin.
 *  - GET /api/read/club with include=appearances returns playerScores (season Score Vega
 *    from api.player_levels with api.power_players fallback) in a single round-trip.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  parsePlayerRead,
  playerReadQuery,
  playerRollupQuery,
} from "../src/routes/players.mjs";
import { actorQuery, createActorRoute } from "../src/routes/actors.mjs";
import { CAPABILITIES } from "../src/routes/system.mjs";

const EDITIONS = { seasonId: 6, ids: [101, 102] };

test("parsePlayerRead validates smin (0..100) and keeps legacy gmin backward-compatible", () => {
  assert.equal(CAPABILITIES.playerScoreMin, true, "system.mjs must advertise playerScoreMin capability");
  const ok = parsePlayerRead(new URLSearchParams("season=2025/2026&leagues=all&minutes=60&smin=70"));
  assert.equal(ok.minScore, 70);
  assert.equal(ok.minutes, 60);

  const boundsLow = parsePlayerRead(new URLSearchParams("season=2025/2026&leagues=all&smin=0"));
  assert.equal(boundsLow.minScore, 0);
  const boundsHigh = parsePlayerRead(new URLSearchParams("season=2025/2026&leagues=all&smin=100"));
  assert.equal(boundsHigh.minScore, 100);

  const legacy = parsePlayerRead(new URLSearchParams("season=2025/2026&leagues=all&gmin=65"));
  assert.equal(legacy.grade, 65);
  assert.equal(legacy.minScore, null);

  for (const bad of ["-1", "101", "abc"]) {
    assert.throws(
      () => parsePlayerRead(new URLSearchParams(`season=2025/2026&leagues=all&smin=${bad}`)),
      (err) => err?.status === 400,
      `Expected HTTP 400 for smin=${bad}`,
    );
  }
});

test("playerRollupQuery and playerReadQuery join vegaScore and enforce d.vega_score >= smin even when sorting by goals", () => {
  const params = new URLSearchParams("season=2025/2026&leagues=all&minutes=60&smin=72&sort=goals&direction=desc");
  const filters = parsePlayerRead(params);

  const rollup = playerRollupQuery(filters, params, EDITIONS, { fromAppearances: false, includePower: true });
  assert.match(rollup.sql, /api\.player_levels/, "playerRollupQuery must join api.player_levels when smin is set");
  assert.match(rollup.sql, /d\.vega_score/, "playerRollupQuery must filter on d.vega_score when smin is set");
  assert.ok(rollup.values.includes(72), "playerRollupQuery must bind smin value");

  const appear = playerReadQuery(filters, params, EDITIONS, { includePower: true });
  assert.match(appear.sql, /api\.player_levels/, "playerReadQuery must join api.player_levels when smin is set");
  assert.match(appear.sql, /d\.vega_score/, "playerReadQuery must filter on d.vega_score when smin is set");
  assert.ok(appear.values.includes(72), "playerReadQuery must bind smin value");
});

test("actorQuery attaches player_scores only for club reads with appearances and createActorRoute exposes playerScores", async () => {
  const scope = { season: "2025/2026", leagueIds: null };
  const resolved = { seasonId: 6, ids: [], actorId: 42 };
  const page = { page: 1, limit: 25, offset: 0 };

  const clubApps = actorQuery("club", scope, "t_barca1", new Set(["appearances"]), page, null, resolved, { detail: "summary" });
  assert.match(clubApps.sql, /player_scores/, "club query with appearances must project player_scores");
  assert.match(clubApps.sql, /api\.player_levels/, "club player_scores must read api.player_levels");

  const clubPreview = actorQuery("club", scope, "t_barca1", new Set(["appearances"]), page, null, resolved, { played: true, detail: "preview" });
  assert.match(clubPreview.sql, /player_scores/, "club preview query with appearances must project player_scores");

  const clubNoApps = actorQuery("club", scope, "t_barca1", new Set(["shots"]), page, null, resolved, { detail: "summary" });
  assert.doesNotMatch(clubNoApps.sql, /api\.player_levels/, "club query without appearances should skip player_levels lookup");

  const playerApps = actorQuery("player", scope, "p_yamal1", new Set(["appearances"]), page, null, resolved, { detail: "summary" });
  assert.doesNotMatch(playerApps.sql, /api\.player_levels/, "player actor query should not add club player_scores");

  // End-to-end route handler formatting check via mock reader
  const read = async (sql) => {
    if (sql.includes("EDITIONS") || sql.includes("api.internal_id")) {
      return [{ season_id: 6, ids: [101], actor: 42 }];
    }
    if (sql.includes("player_scores")) {
      return [
        {
          generation: "1",
          total: 0,
          fixtures: [],
          records: [],
          appearances: [],
          teams: [],
          competitions: [],
          player_scores: { p_yamal1: 84.5, p_pedri1: 79.1 },
        },
      ];
    }
    return [{ version: "v-test", generation: "1" }];
  };
  const route = createActorRoute(read, { clock: () => Date.parse("2026-12-06T12:00:00Z") });
  const req = new Request("https://api.test/api/read/club?season=2025/2026&team=t_barca1&leagues=all&include=appearances&generation=1");
  const res = await route(req, "/api/read/club", new URL(req.url).searchParams);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.deepEqual(body.data.playerScores, { p_yamal1: 84.5, p_pedri1: 79.1 });
});
