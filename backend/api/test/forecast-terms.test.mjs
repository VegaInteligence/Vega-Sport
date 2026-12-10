// A forecast read everywhere as it was published (docs/calculs/09-audit-2026-11/FAILURE_MODES.md §92.3, 92k–92q).
// Written before the code: the live read starts from the published expected goals and their rho, not from the
// latest model's coefficients; a match's grid is drawn with the rho its forecast was published with.
import { test } from "node:test";
import assert from "node:assert/strict";
import { rates, scoreGrid, timeline } from "../../../dashboard/shared/inplay.js";
import pg from "pg";
import { createHandler } from "../src/handler.mjs";
import { LIVE_SQL, RANKING_SPECS } from "../src/routes/rankings.mjs";
import { get, skip } from "./context.mjs";

const COEFFICIENTS = { home_base: 0.26, home_slope: 0.93, away_base: 0.32, away_slope: 0.91 };
const STRENGTHS = {
  match_key: 1, season_id: 2026, status: "not_started", neutral: false, home_score: null, away_score: null,
  home_elo: 1600, away_elo: 1600, home_score_et: null, away_score_et: null, home_penalty_score: null, away_penalty_score: null,
  has_forecast: true, ...COEFFICIENTS, rho: -0.03,
  has_model: true, version: "inplay-v2", fitted_at: new Date("2026-12-06T00:00:00Z"), matches: 1000,
  q1: 0.13, q2: 0.14, q3: 0.18, q4: 0.16, q5: 0.16, q6: 0.16, after_90: 0.07, down: 0.6, up: 1.7, ahead: 0.85, behind: 1.15,
  has_lineups: null, home_form: 25, away_form: -15, clock_minute: null, events: [],
};
const INPLAY = { profile: [0.13, 0.14, 0.18, 0.16, 0.16, 0.16, 0.07], down: 0.6, up: 1.7, ahead: 0.85, behind: 1.15, version: "inplay-v2" };

const live = async (row) => {
  const read = async (sql) => (sql.includes("FROM api.match_strengths") ? [{ ...STRENGTHS, ...row }] : [{ v: "1" }]);
  const res = await createHandler({ read })(new Request("https://api.test/api/forecasts/live?match=m_aaaaa1"));
  assert.equal(res.status, 200);
  return res.json();
};
const kickOff = (home, away, rho) => timeline(home, away, [], INPLAY, rho, 0, false)[0];
const near = (a, b) => Math.abs(a - b) < 6e-5;

test("92k: a match with its forecast starts from the published expected goals and their rho", async () => {
  const body = await live({ forecast_home_goals: 1.5234, forecast_away_goals: 0.8712, terms_rho: -0.08 });
  assert.deepEqual(body.rates, { home: 1.5234, away: 0.8712 });
  assert.equal(body.rho, -0.08);
  const p = kickOff(1.5234, 0.8712, -0.08);
  assert.ok(near(body.points[0].home, p.home) && near(body.points[0].draw, p.draw) && near(body.points[0].away, p.away));
  // Not the Elo's from the coefficients, which this read gave before.
  const [elo] = rates(COEFFICIENTS, 1625, 1585, false);
  assert.ok(Math.abs(body.rates.home - elo) > 0.05, `the coefficients give ${elo}`);
});

test("92l: a match whose line-ups were read starts from the line-up forecast's own expected goals", async () => {
  const lineups = { has_lineups: true, home_shift: 12, away_shift: -8, home_strength: 1625, away_strength: 1585,
    lineup_home_goals: 1.61, lineup_away_goals: 0.84 };
  const body = await live({ ...lineups, forecast_home_goals: 1.5234, forecast_away_goals: 0.8712, terms_rho: -0.08 });
  assert.deepEqual([body.rates, body.rho, body.lineups], [{ home: 1.61, away: 0.84 }, -0.08, true]);
  // The forecast gone after the kick-off: the kept forecast's rho, the line-up forecast's expected goals still.
  const played = await live({ ...lineups, status: "in_play", clock_minute: 3, kept_home_goals: 1.5234, kept_away_goals: 0.8712, kept_rho: -0.07 });
  assert.deepEqual([played.rates, played.rho], [{ home: 1.61, away: 0.84 }, -0.07]);
});

test("92m: a match played, its forecast emptied, starts from the kept forecast", async () => {
  const body = await live({ status: "finished", home_score: 0, away_score: 0, home_form: null, away_form: null,
    kept_home_goals: 1.44, kept_away_goals: 1.02, kept_rho: -0.06 });
  assert.deepEqual([body.rates, body.rho], [{ home: 1.44, away: 1.02 }, -0.06]);
  const p = kickOff(1.44, 1.02, -0.06);
  assert.ok(near(body.points[0].home, p.home) && near(body.points[0].away, p.away));
});

test("92n–92o: without a published forecast, or with expected goals that are no rates, the coefficients as before", async () => {
  const [home, away] = rates(COEFFICIENTS, 1625, 1585, false);
  const expected = { home: Math.round(home * 1e4) / 1e4, away: Math.round(away * 1e4) / 1e4 };
  assert.deepEqual([(await live({})).rates, (await live({})).rho], [expected, -0.03]);
  for (const bad of [{ forecast_home_goals: 0, forecast_away_goals: 1.1 }, { forecast_home_goals: null, forecast_away_goals: 1.1 },
    { forecast_home_goals: Number.NaN, forecast_away_goals: 1.1 }, { forecast_home_goals: "1.2", forecast_away_goals: 1.1 }]) {
    assert.deepEqual((await live(bad)).rates, expected, JSON.stringify(bad));
  }
  // A forecast that is no rate is passed over for the kept one.
  const kept = await live({ forecast_home_goals: 0, forecast_away_goals: 1.1, kept_home_goals: 1.3, kept_away_goals: 1.2, kept_rho: -0.05 });
  assert.deepEqual([kept.rates, kept.rho], [{ home: 1.3, away: 1.2 }, -0.05]);
  // A rho that is no number: the next one.
  assert.equal((await live({ forecast_home_goals: 1.3, forecast_away_goals: 1.2, terms_rho: null, kept_rho: -0.05 })).rho, -0.05);
});

test("92p: a match's grid is drawn with the rho its forecast was published with", async () => {
  const match = async (row) => {
    const read = async (sql) => (sql.includes("FROM api.match_forecasts f") ? [{
      match_key: 1, season_id: 2026, home_win: 0.5, draw: 0.26, away_win: 0.24, home_goals: 1.5234, away_goals: 0.8712, likely_home: 1, likely_away: 0,
      model_version: "forecast-v4", fitted_at: new Date("2026-12-09T01:24:57Z"), model_matches: 113988, home_form: 0, away_form: 0, lineup_row: null, ...row,
    }] : [{ v: "1" }]);
    const res = await createHandler({ read })(new Request("https://api.test/api/forecasts/match?match=m_aaaaa1"));
    assert.equal(res.status, 200);
    return (await res.json()).forecast.grid;
  };
  const drawn = (rho) => scoreGrid(1.5234, 0.8712, rho).map((r) => r.map((v) => Math.round(v * 1e4) / 1e4));
  assert.deepEqual(await match({ model_rho: -0.03, terms_rho: -0.08 }), drawn(-0.08));
  assert.deepEqual(await match({ model_rho: -0.03, terms_rho: null }), drawn(-0.03));
  assert.notDeepEqual(drawn(-0.08), drawn(-0.03));
});

test("92q: the live read is one statement that names what it reads", () => {
  for (const relation of ["api.match_forecast_log", "api.match_forecast_terms"]) {
    assert.ok(LIVE_SQL.includes(relation), `${relation} in the statement`);
    assert.ok(RANKING_SPECS["/api/forecasts/live"].reads.includes(relation), `${relation} declared`);
  }
  assert.ok(RANKING_SPECS["/api/forecasts/match"].reads.includes("api.match_forecast_terms"));
  for (const column of ["lineup_home_goals", "lineup_away_goals", "forecast_home_goals", "forecast_away_goals", "kept_home_goals", "kept_away_goals", "kept_rho", "terms_rho"]) {
    assert.ok(LIVE_SQL.includes(column), column);
  }
});

// On the seeded base, through the read role: the three reads of one match agree (the production gap of §92, in small).
test("92k–92p on the base: a match's minute-by-minute read starts from the forecast its fixture shows, its grid from the terms' rho", { skip }, async () => {
  const fixtures = await get("/api/fixtures?league=l_3FJFUl&season=2025/2026&status=all");
  const fixture = fixtures.body.data.matches.find((m) => m.id === "m_aaaaa6");
  assert.ok(fixture?.rates, "the seeded match to come has its published expected goals");
  const live = await get("/api/forecasts/live?match=m_aaaaa6");
  assert.equal(live.response.status, 200);
  assert.deepEqual(live.body.rates, fixture.rates);
  const owner = new pg.Client({ connectionString: process.env.VEGA_V2_API_NODE_TEST_DSN });
  await owner.connect();
  try {
    const { rows: [f] } = await owner.query("SELECT match_id, season_id, model_id FROM agg.match_forecasts WHERE match_id = api.internal_id('match', 'm_aaaaa6')");
    // The model's rho as the read gives it: the latest model's, through its view.
    const { rows: [model] } = await owner.query("SELECT x.rho FROM api.forecast_models x ORDER BY x.fitted_at DESC, x.id DESC LIMIT 1");
    // Without terms: the model's rho, as before.
    assert.equal(live.body.rho, model.rho);
    // Terms of the forecast's own model: their rho, in the live read and in the match's grid.
    await owner.query("INSERT INTO agg.match_forecast_terms(match_id, season_id, model_id, rho, home_scale, away_scale) VALUES ($1, $2, $3, -0.125, 1.1, 0.9)",
      [f.match_id, f.season_id, f.model_id]);
    const withTerms = await get("/api/forecasts/live?match=m_aaaaa6");
    assert.deepEqual([withTerms.body.rho, withTerms.body.rates], [-0.125, fixture.rates]);
    assert.notEqual(withTerms.response.headers.get("etag"), live.response.headers.get("etag"), "the terms are part of the read's version");
    const match = (await get("/api/forecasts/match?match=m_aaaaa6")).body;
    const { rows: [goals] } = await owner.query("SELECT home_goals::numeric::float8 AS home, away_goals::numeric::float8 AS away FROM agg.match_forecasts WHERE match_id = $1", [f.match_id]);
    assert.deepEqual(match.forecast.grid, scoreGrid(goals.home, goals.away, -0.125).map((row) => row.map((v) => Math.round(v * 1e4) / 1e4)));
    // Terms of another model than the forecast's: read by nobody (92e′).
    await owner.query("UPDATE agg.match_forecast_terms SET model_id = model_id + 1000000 WHERE match_id = $1", [f.match_id]);
    assert.equal((await get("/api/forecasts/live?match=m_aaaaa6")).body.rho, model.rho);
  } finally {
    await owner.query("DELETE FROM agg.match_forecast_terms WHERE match_id = api.internal_id('match', 'm_aaaaa6')");
    await owner.end();
  }
});
