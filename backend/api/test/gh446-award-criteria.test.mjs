/**
 * GH #446 / VI-230 — Backend TDD tests (RED before implementation):
 *  - awardCriteriaScores() computes the exact bounded 0..100 Ballon d'Or sub-scores
 *    matching backend/vega/award.py (0.60 * I* + 0.30 * C* + 0.10 * F* = score).
 *  - GET /api/rankings/award and GET /api/rankings/award/player include
 *    individualScore, collectiveScore, fairPlayScore, and fairPlayCovered.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { awardCriteriaScores, createRankingRoute } from "../src/routes/rankings.mjs";

test("BD-1a: awardCriteriaScores matches award.py bounded [0..100] sub-scores and weighted total", () => {
  // Real 2024/2025 #1 Ousmane Dembélé row from api.award_race
  const dembele = awardCriteriaScores({
    z_individual: 6.82,
    collective: 0.67,
    z_collective: 0.5454,
    z_fair_play: 0.54,
    fair_play_minutes: 4023,
  });
  assert.equal(dembele.individualScore, 95.1);
  assert.equal(dembele.collectiveScore, 54.5);
  assert.equal(dembele.fairPlayScore, 57.4);
  assert.equal(dembele.fairPlayCovered, true);
  const combined = 0.6 * dembele.individualScore + 0.3 * dembele.collectiveScore + 0.1 * dembele.fairPlayScore;
  assert.ok(Math.abs(combined - 79.1) <= 0.2, `Weighted sum ${combined} should match 79.1`);

  // Missing fair-play coverage -> strictly neutral 50.0 and fairPlayCovered: false
  const uncovered = awardCriteriaScores({
    z_individual: 3.3,
    collective: 0.0,
    z_collective: 0.0,
    z_fair_play: 0.0,
    fair_play_minutes: 0,
  });
  assert.equal(uncovered.individualScore, 73.1);
  assert.equal(uncovered.collectiveScore, 0);
  assert.equal(uncovered.fairPlayScore, 50);
  assert.equal(uncovered.fairPlayCovered, false);

  // Legacy/non-[0..1] z_collective falls back cleanly to 1 - exp(-collective / 0.85)
  const legacyCollective = awardCriteriaScores({
    z_individual: 1.5,
    collective: 0.85,
    z_collective: 2.4,
    z_fair_play: 0.0,
    fair_play_minutes: 900,
  });
  assert.equal(legacyCollective.individualScore, 50);
  assert.equal(legacyCollective.collectiveScore, 63.2);
  assert.equal(legacyCollective.fairPlayScore, 50);
  assert.equal(legacyCollective.fairPlayCovered, true);

  // Null / missing values never produce NaN
  const empty = awardCriteriaScores({});
  assert.deepEqual(empty, {
    individualScore: null,
    collectiveScore: null,
    fairPlayScore: null,
    fairPlayCovered: false,
  });

  // Persisted api.award_race columns (205_score_v10_and_award_v2.sql) take precedence over z_* fallback
  const persisted = awardCriteriaScores({
    individual_score: 0.884,
    collective_score: 0.612,
    fair_play_score: 0.725,
    fair_play_covered: true,
    z_individual: 0,
    collective: 0,
    z_collective: 0,
    z_fair_play: 0,
    fair_play_minutes: 0,
  });
  assert.deepEqual(persisted, {
    individualScore: 88.4,
    collectiveScore: 61.2,
    fairPlayScore: 72.5,
    fairPlayCovered: true,
  });

  // Unbackfilled legacy row upgraded by migration 205: fair_play_covered defaults to false
  // while persisted sub-scores are null -> must use fair_play_minutes > 0 & z_fair_play
  const legacyDefaultCoverage = awardCriteriaScores({
    individual_score: null,
    collective_score: null,
    fair_play_score: null,
    fair_play_covered: false,
    z_individual: 6.82,
    collective: 0.67,
    z_collective: 0.5454,
    z_fair_play: 0.54,
    fair_play_minutes: 4023,
  });
  assert.equal(legacyDefaultCoverage.fairPlayCovered, true);
  assert.equal(legacyDefaultCoverage.fairPlayScore, 57.4);

  // Version-aware raw collective fallback: v2.2 uses c=1.00, while legacy v2.1 keeps c=0.85
  const v22Fallback = awardCriteriaScores({
    version: "vega-award-v2.2",
    z_individual: 1.5,
    collective: 1.0,
    z_collective: 2.0,
    z_fair_play: 0,
    fair_play_minutes: 900,
  });
  assert.equal(v22Fallback.collectiveScore, 63.2);
  const v21Fallback = awardCriteriaScores({
    version: "vega-award-v2.1",
    z_individual: 1.5,
    collective: 1.0,
    z_collective: 2.0,
    z_fair_play: 0,
    fair_play_minutes: 900,
  });
  assert.equal(v21Fallback.collectiveScore, 69.2);
});

test("BD-1b: /api/rankings/award and /api/rankings/award/player expose 3-criteria sub-scores", async () => {
  const sampleRow = {
    rank: 1,
    player_id: "p_1xKTvn",
    name: "Ousmane Dembélé",
    image_url: null,
    team_id: "t_41iFW3",
    team: "Paris Saint-Germain FC",
    team_image_url: null,
    position: "winger",
    score: 79.1,
    individual: 1297.2,
    collective: 0.67,
    fair_play: -0.14,
    level: 794.1,
    z_individual: 6.82,
    z_collective: 0.5454,
    z_fair_play: 0.54,
    card_points: 6,
    fair_play_minutes: 4023,
    eligible: true,
    linked: true,
    top_division: true,
    measured: true,
    version: "vega-award-v2.1",
    computed_at: "2026-12-06T12:17:55.596Z",
    total: 9389,
    honour_rows: [],
  };
  const read = async (sql) => {
    if (sql.includes("FROM api.award_race")) return [sampleRow];
    return [{ version: "v-test" }];
  };
  const route = createRankingRoute(read);

  const listReq = new Request("https://api.test/api/rankings/award?season=2024/2025&limit=30");
  const listRes = await route(listReq, "/api/rankings/award", new URL(listReq.url).searchParams);
  assert.equal(listRes.status, 200);
  const listBody = await listRes.json();
  assert.equal(listBody.rows[0].individualScore, 95.1);
  assert.equal(listBody.rows[0].collectiveScore, 54.5);
  assert.equal(listBody.rows[0].fairPlayScore, 57.4);
  assert.equal(listBody.rows[0].fairPlayCovered, true);

  const playerReq = new Request("https://api.test/api/rankings/award/player?season=2024/2025&player=p_1xKTvn");
  const playerRes = await route(playerReq, "/api/rankings/award/player", new URL(playerReq.url).searchParams);
  assert.equal(playerRes.status, 200);
  const playerBody = await playerRes.json();
  assert.equal(playerBody.player.individualScore, 95.1);
  assert.equal(playerBody.player.collectiveScore, 54.5);
  assert.equal(playerBody.player.fairPlayScore, 57.4);
  assert.equal(playerBody.player.fairPlayCovered, true);
});
