"""Strict TDD tests for GH #411 / VI-215 (Phase 2 RDS model upgrades).

Written BEFORE implementing Phase 2 changes, directly from docs/FAILURE_MODES_GH411_PHASE2_RDS_MODELS.md.
"""

from datetime import date, timedelta
from math import isclose
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vega import actions, club_indicators, embedding, forecast, inplay, models, xg


class ForecastV4Test(unittest.TestCase):
    def test_p2_1a_attack_defense_neutral_symmetry_and_time_decay(self):
        # Construct symmetric league where team 1 is strong attack/weak defense, team 2 weak attack/strong defense
        today = date(2026, 5, 1)
        matches = []
        rng = random.Random(42)
        for day_off in range(0, 300, 10):
            d = today - timedelta(days=day_off)
            for h, a, hg, ag in ((1, 2, 3, 1), (2, 1, 1, 2), (1, 3, 4, 2), (3, 1, 2, 3), (2, 3, 1, 0), (3, 2, 0, 1)):
                matches.append((100, h, a, False, hg, ag, d))
        model = forecast.fit_attack_defense(matches, as_of=today)
        self.assertEqual(model["version"], "forecast-ad-v4")
        # Neutral ground exact symmetry: swapping home & away swaps (lh, la) and (P_home, P_away)
        lh1, la1 = forecast.ad_rates(model, 100, 1, 2, neutral=True)
        lh2, la2 = forecast.ad_rates(model, 100, 2, 1, neutral=True)
        self.assertAlmostEqual(lh1, la2, places=9)
        self.assertAlmostEqual(la1, lh2, places=9)
        # Team 1 attacks strictly stronger than team 2
        self.assertGreater(model["attack"][1], model["attack"][2])
        # Home advantage positive on non-neutral ground
        self.assertGreater(model["home_adv"], 0.0)

    def test_p2_1b_exact_dixon_coles_enforces_positivity_across_all_matches(self):
        # High-lambda match (lh=3.5, la=2.0) => 1 - 7*rho > 0 requires rho < 1/7 ≈ 0.1428
        # Even if only low-scoring outcomes are (0,0) and (1,1), rho must remain feasible for ALL matches!
        pairs = [(3.5, 2.0, 4, 2)] * 50 + [(0.9, 0.9, 0, 0)] * 30 + [(0.9, 0.9, 1, 0)] * 20
        rho = forecast.fit_dixon_coles_rho(pairs)
        for lh, la, _, _ in pairs:
            for i in (0, 1):
                for j in (0, 1):
                    self.assertGreater(forecast.tau(i, j, lh, la, rho), 0.0)

    def test_p2_1c_national_model_and_prematch_probable_shift(self):
        today = date(2026, 6, 1)
        nat_matches = [
            (999, 10, 11, True, 2, 0, today - timedelta(days=30)),
            (999, 11, 10, True, 0, 1, today - timedelta(days=60)),
            (999, 10, 12, True, 3, 1, today - timedelta(days=90)),
            (999, 12, 10, True, 1, 2, today - timedelta(days=120)),
            (999, 11, 12, True, 1, 1, today - timedelta(days=150)),
            (999, 12, 11, True, 0, 0, today - timedelta(days=180)),
        ] * 5
        nat = forecast.fit_national_model(nat_matches, as_of=today)
        self.assertEqual(nat["scope"], "nations")
        self.assertGreater(nat["attack"][10], nat["attack"][11])
        # Probable shift shrinks vs official confirmed shift
        shift_prob = forecast.prematch_lineup_shift([1, 2, 3], 1.5, {1: 0.2, 2: 0.3, 3: 0.4}, 40.0, confirmed=False)
        shift_conf = forecast.prematch_lineup_shift([1, 2, 3], 1.5, {1: 0.2, 2: 0.3, 3: 0.4}, 40.0, confirmed=True)
        self.assertLess(abs(shift_prob), abs(shift_conf))
        self.assertAlmostEqual(shift_prob, 0.65 * shift_conf, places=9)


class InplayCTMCV3Test(unittest.TestCase):
    def test_p2_2a_ctmc_probabilities_unit_sum_state_reactivity_and_red_cards(self):
        self.assertEqual(inplay.MODEL_VERSION, "inplay-v3")
        model = {
            "profile": [0.14, 0.15, 0.16, 0.16, 0.17, 0.17, 0.05],
            "down": 0.65,
            "up": 1.35,
            "ahead": 0.85,
            "behind": 1.15,
        }
        # Kick-off 0-0: exact unit sum, symmetric for equal rates
        h0, d0, a0 = inplay.ctmc_outcome(1.3, 1.3, 0, 0, 0, 0, 0, model)
        self.assertAlmostEqual(h0 + d0 + a0, 1.0, places=9)
        self.assertAlmostEqual(h0, a0, places=9)
        # Home red card strictly reduces P(home) and increases P(away)
        hr, dr, ar = inplay.ctmc_outcome(1.3, 1.3, 30, 0, 0, 1, 0, model)
        self.assertAlmostEqual(hr + dr + ar, 1.0, places=9)
        self.assertLess(hr, h0)
        self.assertGreater(ar, a0)
        # Leading 1-0 at 75' has high home win prob and differs from static v2 (markovian equalizer transition)
        h75, d75, a75 = inplay.ctmc_outcome(1.3, 1.3, 75, 1, 0, 0, 0, model)
        self.assertAlmostEqual(h75 + d75 + a75, 1.0, places=9)
        self.assertGreater(h75, 0.70)
        # Full time (90 + 10 added) converges to exact match outcome
        hf, df, af = inplay.ctmc_outcome(1.3, 1.3, 90, 2, 1, 0, 0, model, added=10)
        self.assertAlmostEqual(hf, 1.0, places=6)
        self.assertAlmostEqual(df, 0.0, places=6)


class XptsPoissonBinomialTest(unittest.TestCase):
    def test_p2_3a_and_3b_zero_shots_exact_and_rebound_collapse(self):
        from vega import xpts

        # 0 shots vs 0 shots => exact xW=0, xD=1, xL=0, xPts=1.0 (NOT 1.01!)
        xw, xd, xl, pts = xpts.match_xpts_from_shots([], [])
        self.assertEqual((xw, xd, xl, pts), (0.0, 1.0, 0.0, 1.0))
        # 0 shots vs 1 shot (0.50) => exact xW=0.0, xD=0.5, xL=0.5, xPts=0.5
        xw, xd, xl, pts = xpts.match_xpts_from_shots([], [(100, 0.50)])
        self.assertAlmostEqual(xw, 0.0, places=9)
        self.assertAlmostEqual(xd, 0.5, places=9)
        self.assertAlmostEqual(xl, 0.5, places=9)
        self.assertAlmostEqual(pts, 0.5, places=9)
        # Single penalty (0.78) has P(>=2 goals) == 0.0 (unlike Poisson!)
        dist = xpts.goal_distribution([(600, 0.78)])
        self.assertEqual(len(dist), 2)
        self.assertAlmostEqual(dist[0], 0.22, places=9)
        self.assertAlmostEqual(dist[1], 0.78, places=9)
        # Rebound collapse within 6s: (1200s, 0.40) + (1203s, 0.50) => single chance 0.70, P(2 goals) == 0
        reb = xpts.collapse_rebounds([(1200, 0.40), (1203, 0.50), (1500, 0.20)])
        self.assertEqual(len(reb), 2)
        self.assertAlmostEqual(reb[0], 0.70, places=9)
        self.assertAlmostEqual(reb[1], 0.20, places=9)


class ZonalPPDAAndClubIndicatorsTest(unittest.TestCase):
    def test_p2_4a_and_4b_zonal_ppda_red_pm_and_min_covered_matches(self):
        # Actions: (team_id, type_code, outcome_code, x)
        # Opponent (team 2) passes in x <= 60: 3 successful, 1 unsuccessful (ignored), 1 at x=75 (ignored)
        # Team 1 defensive actions in x >= 40: 1 tackle (7) at x=55, 1 interception (8) at x=70, 1 tackle at x=15 (ignored!)
        acts = [
            (2, 1, 1, 25.0), (2, 1, 1, 45.0), (2, 1, 1, 60.0), (2, 1, 0, 35.0), (2, 1, 1, 75.0),
            (1, 7, 1, 55.0), (1, 8, 1, 70.0), (1, 7, 1, 15.0),
        ]
        self.assertAlmostEqual(club_indicators.zonal_ppda(acts, team_id=1, opponent_id=2), 3.0 / 2.0, places=9)
        self.assertIsNone(club_indicators.zonal_ppda([(2, 1, 1, 30.0)], team_id=1, opponent_id=2))
        self.assertIn("red_pm", club_indicators.INDICATORS)
        self.assertIn("red_pm", models.TEAM_INDICATORS)
        self.assertGreaterEqual(models.MIN_COVERED_MATCHES, 5)


class XgV3Test(unittest.TestCase):
    def test_p2_5a_and_5b_opta_piecewise_coords_monotone_basis_and_no_postshot_leakage(self):
        self.assertEqual(xg.MODEL_VERSION, "xg-v3")
        # Exact penalty spot (88.5, 50.0) -> (94.0m, 34.0m) => 11.0m from goal center (105, 34)
        px, py = xg.opta_to_meters(88.5, 50.0)
        self.assertAlmostEqual(px, 94.0, places=6)
        self.assertAlmostEqual(py, 34.0, places=6)
        # Exact 18-yard box corner (83.0, 21.1) -> (88.5m, 13.84m) => 16.5m from goal line
        bx, by = xg.opta_to_meters(83.0, 21.1)
        self.assertAlmostEqual(bx, 88.5, places=6)
        self.assertAlmostEqual(by, 13.84, places=6)
        # Pre-shot qualifier extractor strips ALL post-shot & hindsight-leaked qualifiers
        # (Opta Leak #6 big_chance 214, strong 113, intentional_assist 154, goalmouth 102/103,
        # blocked 82/146/147, woodwork 138, saved 100/101, GK coords 230/231)
        q = xg.extract_preshot_qualifiers("214:1,113:1,154:1,146:95.0,147:50.0,15:1,108:1,29:1,102:51.2,103:18.4,82:1,138:1")
        self.assertTrue(q["header"])
        self.assertTrue(q["volley"])
        self.assertTrue(q["assisted"])
        for leaked in (
            "214", "113", "154", "146", "147", "102", "103", "82", "138",
            "big_chance", "strong", "intentional_assist", "goalmouth_y", "goalmouth_z", "blocked", "woodwork",
        ):
            self.assertNotIn(leaked, q)
        # Monotone convex basis includes log_distance with non-positive constraint
        self.assertIn("log_distance", xg.TERMS)
        self.assertLessEqual(xg.CONSTRAINTS["log_distance"][1], 0.0)


class ActionsAndEmbeddingV3Test(unittest.TestCase):
    def test_p2_6a_actions_eb_shrinkage_and_opta_xmetrics_labelled(self):
        self.assertEqual(actions.MODEL_VERSION, "actions-v3")
        # EB shrinkage pulls small-minute high outlier toward prior mean more than full-season player
        low = actions.eb_shrink(sum_val=2.5, minutes=450.0, prior_mean=0.10)
        high = actions.eb_shrink(sum_val=15.0, minutes=2700.0, prior_mean=0.10)
        self.assertLess(low, 0.50)
        self.assertGreater(high, low)
        # Opta xMetrics exposed under distinct source label (never blended silently into VAEP/PV/xT)
        self.assertIn("opta_xmetrics", actions.OPTA_SOURCE_LABEL)
        self.assertIn("chain_xg", actions.OPTA_XMETRICS)

    def test_p2_6b_embedding_orthonormal_axes_and_gk_outfield_split(self):
        self.assertEqual(embedding.MODEL_VERSION, "profile-embedding-v3")
        # Orthonormalization produces strictly orthonormal basis
        raw_axes = [[1.0, 0.2, 0.0], [0.3, 1.0, 0.1], [0.1, 0.2, 1.0]]
        ortho = embedding.orthonormalise(raw_axes)
        self.assertEqual(len(ortho), 3)
        for i in range(3):
            for j in range(3):
                dot = sum(a * b for a, b in zip(ortho[i], ortho[j]))
                self.assertAlmostEqual(dot, 1.0 if i == j else 0.0, places=9)
        # Separate GK vs outfield subspace helper exists
        self.assertTrue(callable(embedding.embed_by_subspace))


if __name__ == "__main__":
    unittest.main()
