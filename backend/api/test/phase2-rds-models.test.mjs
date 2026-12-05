// Strict TDD tests for GH #411 / VI-215 (Phase 2 JS CTMC In-Play v3 parity + /faced EB shrinkage).
// Written BEFORE implementation, directly from docs/FAILURE_MODES_GH411_PHASE2_RDS_MODELS.md.
import test from "node:test";
import assert from "node:assert/strict";
import { ctmcOutcome, ctmcTimeline } from "../../../dashboard/shared/inplay.js";
import { KEEPER_PRIOR_SHOTS, keeperStanding } from "../src/routes/profiles.mjs";

test("P2-2a: JS CTMC In-Play v3 unit sum, symmetry, red cards, and late-game convergence", () => {
  const model = { profile: [0.14, 0.15, 0.16, 0.16, 0.17, 0.17, 0.05], down: 0.65, up: 1.35, ahead: 0.85, behind: 1.15 };
  const [h0, d0, a0] = ctmcOutcome(1.3, 1.3, 0, 0, 0, 0, 0, model);
  assert.ok(Math.abs(h0 + d0 + a0 - 1) < 1e-9);
  assert.ok(Math.abs(h0 - a0) < 1e-9);
  const [hr, dr, ar] = ctmcOutcome(1.3, 1.3, 30, 0, 0, 1, 0, model);
  assert.ok(Math.abs(hr + dr + ar - 1) < 1e-9);
  assert.ok(hr < h0 && ar > a0);
  const pts = ctmcTimeline(1.3, 1.3, [{ minute: 20, added: 0, kind: "goal", side: "home" }], model, 90);
  assert.equal(pts.length, 91);
  assert.ok(pts[20].home > pts[19].home);
});

test("P2-6c: keeperStanding empirical Bayes shrinkage pulls small-sample keepers toward 0", () => {
  assert.equal(KEEPER_PRIOR_SHOTS, 60);
  const small = keeperStanding([
    { own: true, shots: 30, goals: 5, xgot: 8.0 }, // +10.0 per 100 raw on 30 shots
    { own: false, shots: 150, goals: 25, xgot: 40.0 }, // +10.0 per 100 raw on 150 shots
  ]);
  const large = keeperStanding([
    { own: false, shots: 30, goals: 5, xgot: 8.0 },
    { own: true, shots: 150, goals: 25, xgot: 40.0 },
  ]);
  assert.equal(small.per100, 10.0);
  assert.equal(large.per100, 10.0);
  assert.ok(large.shrunkPer100 > small.shrunkPer100);
  assert.ok(Math.abs(small.shrunkPer100 - 100 * 3.0 / 90) < 0.11);
  assert.ok(Math.abs(large.shrunkPer100 - 100 * 15.0 / 210) < 0.11);
});
