import test from "node:test";
import assert from "node:assert/strict";

import { createRankingRoute } from "../src/routes/rankings.mjs";
import { createProfileRoute } from "../src/routes/profiles.mjs";
import { createPlayerFormRoute } from "../src/routes/player-form.mjs";
import { replace as replacePlayer } from "../src/lineup.mjs";

const passthrough = (read) => async (_req, _params, _spec, build) => ({ status: 200, body: await build(read) });

test("CB-413-1 & CB-413-6: swap uses ownRate consistently (matching lineup.py fit scale) and applies GK_WEIGHT=0.5 for measured GKs", async () => {
  const forecast = { home_base: 0.35, home_slope: 1.1, away_base: 0.05, away_slope: 1.1, rho: -0.05 };
  const model = { version: "lineup-v2", fitted_at: "2026-12-05T00:00:00Z", matches: 5000, elo_per_unit: 80.0, elo_per_unit_error: 5.0 };

  let queryCount = 0;
  const readOutfield = async () => {
    queryCount += 1;
    if (queryCount === 1) {
      return [{
        forecast,
        model,
        rows: [
          { player_id: "p_out001", player_key: 1, name: "Out Player", role: "centre_forward", season_id: 2026, present: true, team_key: 10, team_id: "t_club1", team: "Club A", own_total: 10, minutes: 900, v10_own: 20.0, v10_measured: true },
          { player_id: "p_in0002", player_key: 2, name: "In Player", role: "centre_forward", season_id: 2026, present: true, team_key: 20, team_id: "t_club2", team: "Club B", own_total: 15, minutes: 900, v10_own: null, v10_measured: true },
        ],
      }];
    }
    return [{
      club_elo: 1700,
      league_matches: 38,
      level: { level: 1650, teams: 20, name: "League", competition_id: "l_1" },
      opponent_elos: [1600, 1650, 1700],
    }];
  };
  const route = createRankingRoute(readOutfield, { versioned: passthrough(readOutfield) });
  const res = (await route({}, "/api/forecasts/swap", new URLSearchParams({ season: "2026/2027", out: "p_out001", in: "p_in0002" }))).body;
  assert.ok(res.estimate, "swap estimate should be produced");
  assert.ok(res.out.rate < 2.0, `out.rate must be ownRate scale, got ${res.out.rate}`);
  assert.ok(res.in.rate < 2.0, `in.rate must be ownRate scale, got ${res.in.rate}`);
  assert.ok(res.estimate.rateGap > 0, `better player should yield positive rateGap, got ${res.estimate.rateGap}`);

  let gkQuery = 0;
  const readGk = async () => {
    gkQuery += 1;
    if (gkQuery === 1) {
      return [{
        forecast,
        model,
        rows: [
          { player_id: "p_gk0001", player_key: 11, name: "GK Out", role: "goalkeeper", season_id: 2026, present: true, team_key: 10, team_id: "t_club1", team: "Club A", own_total: 5, minutes: 900, v10_own: 10.0, v10_measured: true },
          { player_id: "p_gk0002", player_key: 12, name: "GK In", role: "goalkeeper", season_id: 2026, present: true, team_key: 20, team_id: "t_club2", team: "Club B", own_total: 15, minutes: 900, v10_own: 25.0, v10_measured: true },
        ],
      }];
    }
    return [{
      club_elo: 1700,
      league_matches: 38,
      level: { level: 1650, teams: 20, name: "League", competition_id: "l_1" },
      opponent_elos: [1600, 1650, 1700],
    }];
  };
  const gkRoute = createRankingRoute(readGk, { versioned: passthrough(readGk) });
  const gkRes = (await gkRoute({}, "/api/forecasts/swap", new URLSearchParams({ season: "2026/2027", out: "p_gk0001", in: "p_gk0002" }))).body;
  assert.ok(gkRes.estimate, "measured GK swap must produce estimate");
  const fullShift = replacePlayer(forecast, model.elo_per_unit, 1700, [1600, 1650, 1700], gkRes.in.rate, gkRes.out.rate).shift;
  assert.ok(Math.abs(gkRes.estimate.elo - fullShift * 0.5) < 0.2,
    `measured GK swap elo (${gkRes.estimate.elo}) must equal 0.5 * outfield shift (${(fullShift * 0.5).toFixed(2)})`);
});

test("CB-413-3: /api/players/:id/return filters api.return_curves by role_group", async () => {
  const queries = [];
  const read = async (sql, args) => {
    queries.push({ sql, args });
    if (sql.includes("api.player_returns")) {
      return [{
        team_id: "t_1", team: "Club A", absent_from: "2026-09-01", returned_on: "2026-10-15",
        days: 44, matches_missed: 6, matches_back: 2, minutes_back: 60, usual_minutes: 90,
        bucket: "1_to_2_months", role_group: "goalkeeper",
      }];
    }
    return [{ match_no: 1, returns: 20, minutes: 90, usual_minutes: 90 }];
  };
  const route = createProfileRoute(read, { versioned: passthrough(read) });
  await route({}, "/api/players/p_gk0001/return", new URLSearchParams());
  const curveQ = queries.find((q) => q.sql.includes("api.return_curves"));
  assert.ok(curveQ, "should query api.return_curves");
  assert.match(curveQ.sql, /role_group/i, "return_curves query must filter by role_group");
  assert.equal(curveQ.args[1], "goalkeeper");
});

test("CB-413-4: /api/player-form restricts injury_return flag to absence_source = 'injury'", async () => {
  const queries = [];
  const read = async (sql, args) => {
    queries.push({ sql, args });
    if (sql.includes("api.season_keys")) return [{ season_id: 2026 }];
    return [];
  };
  const route = createPlayerFormRoute(read, { versioned: passthrough(read) });
  await route({}, "/api/player-form", new URLSearchParams({ season: "2026/2027" }));
  const formQ = queries.find((q) => q.sql.includes("api.player_returns"));
  assert.ok(formQ, "should query api.player_returns");
  assert.match(formQ.sql, /absence_source\s*=\s*'injury'/i, "injury_return must require absence_source = 'injury'");
});
