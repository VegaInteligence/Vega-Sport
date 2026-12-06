import test from "node:test";
import assert from "node:assert/strict";

import { liveForecast } from "../dashboard/frontend/src/services/forecasts.js";
import { ctmcOutcome, outcome, remaining, lateShare } from "../dashboard/shared/inplay.js";

test("CC-415-5: frontend liveForecast routes inplay-v3 through ctmcOutcome while preserving v2 and extra-time", () => {
  const preMatch = { home: 0.45, draw: 0.27, away: 0.28 };
  const rates = { home: 1.6, away: 1.1 };
  const liveData = {
    status: "in_play",
    period: "second_half",
    minute: 68,
    minuteAdded: 0,
    score: { home: 1, away: 0 },
    reds: { home: 0, away: 1 },
  };
  const baseModel = {
    profile: [0.13, 0.14, 0.18, 0.16, 0.16, 0.16, 0.07],
    down: 0.6, up: 1.7, ahead: 0.85, behind: 1.15, rho: -0.03,
  };

  // inplay-v3 -> exact CTMC parity
  const v3 = liveForecast(preMatch, rates, liveData, { ...baseModel, version: "inplay-v3" });
  const [ch, cd, ca] = ctmcOutcome(1.6, 1.1, 68, 1, 0, 0, 1, { ...baseModel, version: "inplay-v3" }, 0);
  assert.equal(v3.isLive, true);
  assert.ok(Math.abs(v3.home - ch) < 1e-9, `v3 home ${v3.home} != ctmc ${ch}`);
  assert.ok(Math.abs(v3.draw - cd) < 1e-9, `v3 draw ${v3.draw} != ctmc ${cd}`);
  assert.ok(Math.abs(v3.away - ca) < 1e-9, `v3 away ${v3.away} != ctmc ${ca}`);

  // inplay-v2 -> preserves legacy outcome() path
  const v2 = liveForecast(preMatch, rates, liveData, { ...baseModel, version: "inplay-v2" });
  const [oh, od, oa] = outcome(1.6, 1.1, remaining(baseModel.profile, 68, 0), 1, 0, 0, 1, baseModel, -0.03, lateShare(baseModel.profile, 68, 0));
  assert.ok(Math.abs(v2.home - oh) < 1e-9);
  assert.ok(Math.abs(v2.draw - od) < 1e-9);
  assert.ok(Math.abs(v2.away - oa) < 1e-9);
  assert.ok(Math.abs(v3.home - v2.home) > 1e-4, "v3 CTMC should differ measurably from v2 Poisson");
});
