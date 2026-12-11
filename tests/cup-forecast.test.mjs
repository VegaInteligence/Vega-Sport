// Every competition has its predictions (VI-19, 17 Nov 2026; mockup validated): a match still to play in a cup or a
// complementary league's list carries the model's forecast (the API's `forecast`: home, draw, away), drawn as a bar of
// three parts and the three shares. A played match never shows one; a forecast that is not three shares is ignored.
import test from "node:test";
import assert from "node:assert/strict";
import { matchForecast, normalizeOpenCup, normalizeSupplementalCup } from "../dashboard/frontend/src/services/cup-matches.js";

const forecast = { home: 0.9112, draw: 0.0634, away: 0.0254 };

test("a forecast is three shares or nothing", () => {
  assert.deepEqual(matchForecast(forecast), forecast);
  assert.equal(matchForecast(null), null);
  assert.equal(matchForecast({ home: 0.5, draw: 0.5 }), null);
  assert.equal(matchForecast({ home: 0.9, draw: 0.9, away: 0.9 }), null); // not a law of three outcomes
  assert.equal(matchForecast({ home: "0.5", draw: 0.25, away: 0.25 }), null);
});

test("the normalised matches keep a fixture's forecast, never a result's", () => {
  const [result, fixture] = normalizeSupplementalCup(
    [{ home: "Aldershot", away: "Yeovil", date: "2026-11-14", ft_home: "1", ft_away: "0", forecast }],
    [{ home: "Yeovil", away: "Aldershot", date: "2026-11-21", gw: "16", forecast }],
  );
  assert.equal(result.forecast, undefined);
  assert.deepEqual(fixture.forecast, forecast);
  const [played, coming] = normalizeOpenCup([
    { date: "2026-08-12", team1: "A", team2: "B", score: { ft: [1, 0] }, forecast },
    { date: "2026-12-02", team1: "C", team2: "D", forecast },
  ]);
  assert.equal(played.forecast, undefined);
  assert.deepEqual(coming.forecast, forecast);
  assert.equal(normalizeOpenCup([{ date: "2026-12-02", team1: "C", team2: "D" }])[0].forecast, undefined);
});
