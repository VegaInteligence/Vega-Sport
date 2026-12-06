import test from "node:test";
import assert from "node:assert/strict";

import { timeline, ctmcTimeline, ctmcOutcome } from "../../../dashboard/shared/inplay.js";
import { createProfileRoute } from "../src/routes/profiles.mjs";
import { createRankingRoute } from "../src/routes/rankings.mjs";

const passthrough = (read) => async (_req, _params, _spec, build) => ({ status: 200, body: await build(read) });

test("CC-415-5: shared/inplay.js timeline and /api/forecasts/live route inplay-v3 through CTMC", async () => {
  const modelV3 = { version: "inplay-v3", profile: [0.13, 0.14, 0.18, 0.16, 0.16, 0.16, 0.07], down: 0.6, up: 1.7, ahead: 0.85, behind: 1.15 };
  const events = [{ minute: 23, added: 0, kind: "goal", side: "home" }, { minute: 65, added: 0, kind: "red", side: "away" }];
  const got = timeline(1.6, 1.1, events, modelV3, -0.03);
  const expected = ctmcTimeline(1.6, 1.1, events, modelV3);
  assert.equal(got.length, expected.length);
  for (let i = 0; i < got.length; i++) {
    assert.ok(Math.abs(got[i].home - expected[i].home) < 1e-9, `minute ${i} home mismatch`);
    assert.ok(Math.abs(got[i].draw - expected[i].draw) < 1e-9, `minute ${i} draw mismatch`);
    assert.ok(Math.abs(got[i].away - expected[i].away) < 1e-9, `minute ${i} away mismatch`);
  }

  // /api/forecasts/live must expose model.version === "inplay-v3" and compute CTMC points without breaking inplay key shape
  const read = async () => [{
    status: "in_play", clock_minute: 70, home_elo: 1650, away_elo: 1550, neutral: false,
    home_form: 0, away_form: 0, home_score: 1, away_score: 0,
    has_forecast: true, home_base: 0.3, home_slope: 1.0, away_base: 0.0, away_slope: 1.0, rho: -0.03,
    has_model: true, version: "inplay-v3", fitted_at: "2026-12-05T00:00:00Z", matches: 5000,
    q1: 0.13, q2: 0.14, q3: 0.18, q4: 0.16, q5: 0.16, q6: 0.16, after_90: 0.07,
    down: 0.6, up: 1.7, ahead: 0.85, behind: 1.15,
    has_lineups: false,
    events: [{ minute: 23, added: 0, kind: "goal", side: "home" }],
  }];
  const route = createRankingRoute(read, { versioned: passthrough(read) });
  const body = (await route({}, "/api/forecasts/live", new URLSearchParams({ match: "m_test01" }))).body;
  assert.equal(body.model.version, "inplay-v3");
  assert.deepEqual(Object.keys(body.inplay), ["profile", "down", "up", "ahead", "behind"]);
  const [eh, ed, ea] = ctmcOutcome(body.rates.home, body.rates.away, 70, 1, 0, 0, 0, { ...body.inplay, version: body.model.version }, 0);
  const lastPt = body.points.at(-1);
  assert.ok(Math.abs(lastPt.home - eh) < 1e-3, `live API minute 70 home (${lastPt.home}) should match CTMC (${eh})`);
  assert.ok(Math.abs(lastPt.draw - ed) < 1e-3);
  assert.ok(Math.abs(lastPt.away - ea) < 1e-3);
});

test("CC-415-6: /api/players/:id/similar and replacements filter by o.subspace = me.subspace", async () => {
  const queries = [];
  const read = async (sql, args) => {
    queries.push({ sql, args });
    if (sql.includes("api.player_embedding_vectors")) {
      if (sql.includes("ref_fit")) {
        return [{ compared: 0, matched: 0, reference: null, rows: [], people: [] }];
      }
      return [{ player_id: "p_0002", name: "Peer", image_url: null, minutes: 1000, role: "winger", team_id: "t_1", team: "Club", score: 80, distance: 1.0, median: 2.0, players: 100 }];
    }
    return [];
  };
  const route = createProfileRoute(read, { versioned: passthrough(read) });
  await route({}, "/api/players/p_000001/similar", new URLSearchParams({ season: "2026/2027" }));
  const simQ = queries.find((q) => q.sql.includes("api.player_embedding_vectors"));
  assert.ok(simQ, "should query api.player_embedding_vectors for /similar");
  assert.match(simQ.sql, /o\.subspace\s*=\s*me\.subspace/i, "/similar must join on o.subspace=me.subspace");

  queries.length = 0;
  try {
    await route({}, "/api/players/p_000001/similar", new URLSearchParams({ season: "2026/2027", maxAge: "25" }));
  } catch {
    // 404 expected when mock returns empty reference
  }
  const repQ = queries.find((q) => q.sql.includes("ref_fit"));
  assert.ok(repQ, "should query api.player_embedding_vectors for replacements");
  assert.match(repQ.sql, /o\.subspace\s*=\s*me\.subspace/i, "replacements must join on o.subspace=me.subspace");
});
