// Strict TDD tests for GH #410 / VI-214 (Phase 1.2 Read API consumers & substitutions reformulation).
// Written BEFORE implementation, directly from docs/FAILURE_MODES_GH410_PHASE1_CONSUMERS.md.
import test from "node:test";
import assert from "node:assert/strict";
import { points, pointsAgainstLeague, replace } from "../src/lineup.mjs";
import { changeImpact, compatibility } from "../src/routes/profiles.mjs";
import { comingMatches, consensusOdds, FIXED_ELO_ANCHOR, outOf100, shinDevig, swapReason } from "../src/routes/rankings.mjs";

const MODEL = { home_base: 0.26, home_slope: 0.93, away_base: 0.32, away_slope: 0.91, rho: -0.03 };

test("P12-1b/1c: measured GK swap allowed and exact N-1 league opponents replace()", () => {
  assert.equal(swapReason({ role: "goalkeeper", minutes: 2000, measured: true }, { role: "goalkeeper", minutes: 2000, measured: true }), null);
  assert.equal(swapReason({ role: "goalkeeper", minutes: 2000, measured: false }, { role: "goalkeeper", minutes: 2000, measured: true }), "goalkeeper");
  const opps = [1250, 1250, 1750, 1750];
  const exact = pointsAgainstLeague(MODEL, 1750, opps, 0);
  const manual = opps.reduce((s, o) => s + points(MODEL, 1750, o, 0), 0) / opps.length;
  assert.ok(Math.abs(exact - manual) < 1e-12);
  const fromMean = points(MODEL, 1750, 1500, 0);
  assert.ok(Math.abs(exact - fromMean) > 0.005);
  const res = replace(MODEL, 44.8, 1750, opps, 0.3, 0.0);
  const expectedGain = pointsAgainstLeague(MODEL, 1750, opps, res.shift) - exact;
  assert.ok(Math.abs(res.points - expectedGain) < 1e-12);
});

test("P12-4b: compatibility() eliminates Premier League effort-renormalization bias and clamps score >= 0", () => {
  const baseRef = { role_touches: 50, role_passes: 50, role_final_third: 50, role_chances: 50, role_shots: 50, role_defensive: 50, defensive: 60, discipline: 60 };
  const baseCand = { role_touches: 80, role_passes: 80, role_final_third: 80, role_chances: 80, role_shots: 80, role_defensive: 80, defensive: 70, discipline: 70 };
  const style = { level: 1600, centiles: { possession_pct: 50, field_tilt_pct: 50, directness_pct: 50, ppda_approx: 50, crosses_pm: 50, set_share_pct: 50 } };
  const plPair = compatibility(70, { ...baseRef, effort: 70 }, { ...baseCand, effort: 75 }, style, style);
  const l1Pair = compatibility(70, { ...baseRef, effort: null }, { ...baseCand, effort: null }, style, style);
  // Identical players meeting effort bar must have IDENTICAL compatibility score in PL and Ligue 1 (zero PL inflation!)
  assert.equal(plPair.fit.score, l1Pair.fit.score);
  // Candidate BELOW ref on effort still receives a clear penalty
  const lazyPair = compatibility(70, { ...baseRef, effort: 90 }, { ...baseCand, effort: 30 }, style, style);
  assert.ok(lazyPair.fit.score < plPair.fit.score);
  // Huge league gap clamps score at 0 (never negative)
  const hugeGap = compatibility(20, baseRef, baseCand, { ...style, level: 1900 }, { ...style, level: 1300 });
  assert.ok(hugeGap.fit.score >= 0);
});

test("P12-5b: changeImpact exposes strictly descriptive non-causal framing", () => {
  const impact = changeImpact([
    { complete: true, change_minute: 62, goals_for_then: 0, goals_against_then: 1, goals_for: 1, goals_against: 1 },
  ]);
  assert.equal(impact.framing, "descriptive_non_causal");
  assert.equal(impact.matches, 1);
  assert.equal(impact.pointsThen, 0);
  assert.equal(impact.points, 1);
});

test("P12-6a/6b/6c: fixed Elo anchor 1500, Shin inverse-margin consensus, and venue-adjusted comingMatches", () => {
  assert.equal(FIXED_ELO_ANCHOR, 1500);
  assert.equal(outOf100(1500), 50);
  assert.equal(outOf100(1900), 90.9);
  // Shin devigging sums to 1 and reduces favourite-longshot distortion
  const shin = shinDevig(1.30, 5.50, 10.00);
  assert.ok(Math.abs(shin.home + shin.draw + shin.away - 1) < 1e-9);
  const propSum = 1 / 1.3 + 1 / 5.5 + 1 / 10.0;
  const propFav = (1 / 1.3) / propSum;
  // Shin gives the strong favourite a higher true probability than naive proportional devigging
  assert.ok(shin.home > propFav);
  // Inverse-margin consensus weights sharp (2% margin) bookmaker far more than soft (12% margin) bookmaker
  const cons = consensusOdds([
    { home: 2.00, draw: 3.40, away: 4.40, overround: 1.021 }, // sharp
    { home: 1.50, draw: 3.60, away: 5.50, overround: 1.126 }, // very high margin
  ]);
  assert.ok(Math.abs(cons.home + cons.draw + cons.away - 1) < 1e-3);
  const sharpOnly = shinDevig(2.00, 3.40, 4.40);
  const softOnly = shinDevig(1.50, 3.60, 5.50);
  assert.ok(Math.abs(cons.home - sharpOnly.home) < Math.abs(cons.home - softOnly.home));

  // Venue-adjusted comingMatches: 2 away games vs 1600 Elo is harder (rank 1) than 2 home games vs 1600 Elo (rank 2)
  const fixtures = [
    { home_key: 1, away_key: 10, home_elo: 1600, away_elo: 1600, home_win: 0.45, draw: 0.27, away_win: 0.28 },
    { home_key: 1, away_key: 11, home_elo: 1600, away_elo: 1600, home_win: 0.45, draw: 0.27, away_win: 0.28 },
    { home_key: 10, away_key: 2, home_elo: 1600, away_elo: 1600, home_win: 0.45, draw: 0.27, away_win: 0.28 },
    { home_key: 11, away_key: 2, home_elo: 1600, away_elo: 1600, home_win: 0.45, draw: 0.27, away_win: 0.28 },
  ];
  const runs = comingMatches(fixtures, 2);
  assert.equal(runs.get(2).rank, 1); // 2 away games = hardest schedule (1665)
  assert.ok(runs.get(1).rank > runs.get(2).rank); // 2 home games = easiest schedule (1535)
  assert.ok(runs.get(2).difficultyLevel > runs.get(1).difficultyLevel);
});
