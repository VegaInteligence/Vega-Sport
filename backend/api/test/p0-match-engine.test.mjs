// TDD tests for GH #402 / VI-210 (JS neutral symmetry, Opta clock & women powerHistory provisional).
// Failure modes documented first in docs/FAILURE_MODES_GH402_MATCH_ENGINE.md.
import { test } from "node:test";
import assert from "node:assert/strict";
import { rates } from "../../../dashboard/shared/inplay.js";
import { createHandler } from "../src/handler.mjs";

const ASYM_MODEL = { home_base: 0.26, home_slope: 0.93, away_base: 0.02, away_slope: 0.87 };

test("ME-1a: shared/inplay.js rates() is strictly symmetric on neutral ground", () => {
  const [lh, la] = rates(ASYM_MODEL, 1700, 1700, true);
  assert.ok(Math.abs(lh - la) < 1e-12, `expected symmetric neutral rates, got ${lh} vs ${la}`);
  const [abH, abA] = rates(ASYM_MODEL, 1820, 1640, true);
  const [baH, baA] = rates(ASYM_MODEL, 1640, 1820, true);
  assert.ok(Math.abs(abH - baA) < 1e-12 && Math.abs(abA - baH) < 1e-12);
});

test("ME-7c: /api/rankings/power/history uses provisionalReason so women's unlinked rows are not provisional", async () => {
  const read = async (sql) => {
    if (sql.includes("FROM api.power_players")) {
      return [
        { season: "2025/2026", rank: 1, role_rank: 1, role: "centre_forward", team: "OL Féminin", score: 82.1,
          index_season: 1.2, minutes: 900, matches: 10, eligible: true, linked: false, universe: "women",
          team_is_national: false, in_league: true },
      ];
    }
    return [{ v: "1" }];
  };
  const handle = createHandler({ read });
  const res = await handle(new Request("https://api.test/api/rankings/power/history?player=p_aaaab1"));
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.seasons[0].provisional, false);
});

test("ME-2b: /api/forecasts/live does not treat Opta second_half minute=94 as extraTime and aligns minute-0 form", async () => {
  const read = async (sql) => {
    if (sql.includes("FROM api.match_strengths")) {
      return [{
        match_key: 1, season_id: 2025, status: "finished", neutral: false,
        home_score: 1, away_score: 0, home_elo: 1600, away_elo: 1600,
        home_score_et: null, away_score_et: null, home_penalty_score: null, away_penalty_score: null,
        has_forecast: true, home_base: 0.26, home_slope: 0.93, away_base: 0.32, away_slope: 0.91, rho: -0.03,
        has_model: true, version: "inplay-v2", fitted_at: new Date("2025-09-06T00:00:00Z"), matches: 1000,
        q1: 0.13, q2: 0.14, q3: 0.18, q4: 0.16, q5: 0.16, q6: 0.16, after_90: 0.07,
        down: 0.6, up: 1.7, ahead: 0.85, behind: 1.15,
        has_lineups: null,
        home_form: 25, away_form: -15,
        clock_minute: 95,
        events: [{ kind: "goal", minute: 94, added: 0, side: "home", period: "second_half" }],
      }];
    }
    return [{ v: "1" }];
  };
  const handle = createHandler({ read });
  const res = await handle(new Request("https://api.test/api/forecasts/live?match=m_aaaaa1"));
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal("extraTime" in body, false);
  assert.equal(body.points.length, 91);
  assert.deepEqual(Object.keys(body.events[0]), ["minute", "added", "kind", "side"]);
  assert.deepEqual([body.events[0].minute, body.events[0].added], [90, 4]);
  // Minute-0 rates must reflect home_form (+25) and away_form (-15), i.e. 1625 vs 1585 instead of 1600 vs 1600.
  const [noFormHome] = rates({ home_base: 0.26, home_slope: 0.93, away_base: 0.32, away_slope: 0.91 }, 1600, 1600, false);
  assert.ok(body.rates.home > noFormHome + 0.05, `expected form-adjusted home rate > ${noFormHome}, got ${body.rates.home}`);
});
