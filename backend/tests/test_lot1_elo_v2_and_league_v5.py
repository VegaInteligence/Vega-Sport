"""Red-first tests for Lot 1: Elo v2 candidates, locked Club-Nation bridge, and League Levels v5 Kalman."""

from __future__ import annotations

import math
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from vega import elo_v2  # noqa: E402


class Lot1EloV2Test(unittest.TestCase):
    """L1-1..L1-5 & L1-8 contracts for Elo v2 and locked Club-Nation bridge."""

    def test_l1_1_normalized_margin_multiplier_bounded_positive_and_zero_bias(self):
        # Raw G_0.5 values capped at 5 goals: 1.00, 1.26, 1.41, 1.52, 1.61, and 10-0 == 5-0
        self.assertAlmostEqual(elo_v2.goal_margin_raw(1, 0.5), 1.0, places=6)
        self.assertAlmostEqual(elo_v2.goal_margin_raw(2, 0.5), math.log2(3) ** 0.5, places=6)
        self.assertAlmostEqual(elo_v2.goal_margin_raw(5, 0.5), math.log2(6) ** 0.5, places=6)
        self.assertAlmostEqual(elo_v2.goal_margin_raw(14, 0.5), elo_v2.goal_margin_raw(5, 0.5), places=12)

        # Normalizer gbar(x) = 1 + exp(a + b*clip(x,-800,800)/400) is strictly > 1 even on huge upsets
        for x in (-1200.0, -800.0, -400.0, 0.0, 400.0, 800.0, 1200.0):
            self.assertGreater(elo_v2.margin_normalizer(x, a=-1.55, b=0.55), 1.0)

        # Draws, extra-time wins, and penalty shootouts always get W_m = 1.0
        self.assertEqual(elo_v2.normalized_margin_multiplier(0, 200.0), 1.0)
        self.assertEqual(elo_v2.normalized_margin_multiplier(2, 200.0, extra_time=True), 1.0)
        self.assertEqual(elo_v2.normalized_margin_multiplier(1, 200.0, penalties=True), 1.0)

        # Fitted normalizer matches empirical mean of G_lam on decisive training matches (K_eff == K)
        train = [(1, -200.0), (1, -100.0), (2, 0.0), (1, 0.0), (3, 250.0), (2, 300.0), (4, 500.0)] * 20
        a, b = elo_v2.fit_margin_normalizer(train, lam=0.5)
        ws = [elo_v2.normalized_margin_multiplier(dg, x, lam=0.5, a=a, b=b) for dg, x in train]
        self.assertAlmostEqual(sum(ws) / len(ws), 1.0, delta=0.05)

    def test_l1_2_hybrid_result_xg_signal_strictly_zero_sum_and_graceful_fallback(self):
        for r_a in (1.0, 0.5, 0.0):
            for dxg in (-4.5, -2.4, -0.5, 0.0, 1.2, 3.8):
                for alpha in (0.0, 0.20, 0.30, 0.35):
                    ha, hb = elo_v2.hybrid_result_signal(r_a, xg_a=1.5 + dxg / 2, xg_b=1.5 - dxg / 2, alpha_xg=alpha, beta_xg=0.85)
                    self.assertAlmostEqual(ha + hb, 1.0, places=12)
                    self.assertTrue(0.0 <= ha <= 1.0 and 0.0 <= hb <= 1.0)
        # Missing xG falls back 100% to discrete result
        self.assertEqual(elo_v2.hybrid_result_signal(1.0, xg_a=None, xg_b=2.1, alpha_xg=0.30), (1.0, 0.0))
        # Hold-up win (1-0 on 0.4 xG vs 2.8 xG) is dampened below 1.0
        ha_holdup, _ = elo_v2.hybrid_result_signal(1.0, xg_a=0.4, xg_b=2.8, alpha_xg=0.30, beta_xg=0.85)
        self.assertLess(ha_holdup, 0.78)
        self.assertGreater(ha_holdup, 0.70)

    def test_l1_3_conservative_inter_season_regression_and_pooled_home_advantage(self):
        ratings = {"A": 1950.0, "B": 1820.0, "C": 1680.0, "D": 1590.0}
        regressed = elo_v2.conservative_season_regression(ratings, retained={"A", "B", "C", "D"}, gamma=0.15)
        # Exact zero-sum conservation
        self.assertAlmostEqual(sum(regressed.values()), sum(ratings.values()), places=9)
        # Gaps shrink monotonically toward cohort mean
        self.assertLess(regressed["A"] - regressed["D"], ratings["A"] - ratings["D"])
        # Early-season K boost decays smoothly with matches played
        k0 = elo_v2.early_season_k(20.0, 0, 0, kappa0=0.4)
        k10 = elo_v2.early_season_k(20.0, 5, 5, kappa0=0.4)
        k40 = elo_v2.early_season_k(20.0, 20, 20, kappa0=0.4)
        self.assertAlmostEqual(k0, 28.0, places=6)
        self.assertAlmostEqual(k10, 24.0, places=6)
        self.assertGreater(k10, k40)
        self.assertGreater(k40, 20.0)
        # Partially pooled home advantage
        h_small = elo_v2.pooled_home_advantage(group_mean=90.0, group_n=100, global_mean=60.0, prior_matches=1500.0)
        h_large = elo_v2.pooled_home_advantage(group_mean=90.0, group_n=1500, global_mean=60.0, prior_matches=1500.0)
        self.assertAlmostEqual(h_large, 75.0, places=6)
        self.assertLess(h_small, 63.0)

    def test_l1_4_attack_defence_decomposition_separates_open_vs_defensive_clubs(self):
        # OPEN scores 3 and concedes 3 every match (draws); FORTRESS scores 0 and concedes 0 every match (draws) vs AVG
        matches = []
        for i in range(1, 31):
            matches.append((i * 2 - 1, "OPEN", "AVG", 3, 3, 2.8, 2.8, False))
            matches.append((i * 2, "FORTRESS", "AVG", 0, 0, 0.3, 0.3, False))
        att, def_ = elo_v2.attack_defence_updates(matches)
        self.assertGreater(att["OPEN"], att["FORTRESS"] + 0.3)
        self.assertGreater(def_["FORTRESS"], def_["OPEN"] + 0.3)

    def test_l1_5_locked_club_nation_bridge_and_all_canonical_test_cases(self):
        # Fit WLS bridge on synthetic nations matching realistic club squad Elo Q_n
        squad_q = {"ESP": 1930.0, "FRA": 1950.0, "ARG": 1890.0, "KSA": 1540.0, "SMR": 1200.0}
        nat_elo = {"ESP": 2010.0, "FRA": 2030.0, "ARG": 1970.0, "KSA": 1560.0, "SMR": 1160.0}
        minutes = {"ESP": 10000.0, "FRA": 10000.0, "ARG": 10000.0, "KSA": 9000.0, "SMR": 8000.0}
        bridge = elo_v2.fit_club_nation_bridge(squad_q, nat_elo, minutes)
        self.assertGreater(bridge["b"], 0.7)
        self.assertLess(bridge["b"], 1.1)
        # Fallback when insufficient coverage: exact 05 §4.1 curve 1750 + 0.50 * (R_nat - 1900)
        fb = elo_v2.fit_club_nation_bridge({"A": 1700.0}, {"A": 1700.0}, {"A": 1000.0})
        self.assertAlmostEqual(elo_v2.bridge_elo(1900.0, fb), 1750.0, places=6)
        self.assertAlmostEqual(elo_v2.bridge_elo(2120.0, fb), 1860.0, places=6)
        self.assertAlmostEqual(elo_v2.bridge_elo(900.0, fb), 1250.0, places=6)

        # Case 1: Euro SF Spain-France (opp=1960, plateau=1790) -> rho=1780, tau=1.000, opp_sv=1.09
        rho_sf = elo_v2.match_translation_rho(1960.0, plateau_elo=1790.0)
        self.assertEqual(rho_sf, 1780.0)
        self.assertAlmostEqual(elo_v2.league_translation(rho_sf), 1.0, places=6)
        self.assertAlmostEqual(elo_v2.match_opp_multiplier(1960.0, rho_sf), 1.09, places=6)

        # Case 2: Qualifier France 7-0 San Marino (P_E = -inf) -> FRA player tau=0.350; SMR GK tau=1.000
        rho_fra = elo_v2.match_translation_rho(1150.0, plateau_elo=None)
        self.assertAlmostEqual(elo_v2.league_translation(rho_fra), 0.35, places=6)
        rho_smr_gk = elo_v2.match_translation_rho(1960.0, plateau_elo=None)
        self.assertAlmostEqual(elo_v2.league_translation(rho_smr_gk), 1.0, places=6)

        # Case 3: WC Group Argentina-Saudi (P_E=1740, opp=1560) -> rho=1710, tau~0.9585, opp_sv=0.925
        rho_arg = elo_v2.match_translation_rho(1560.0, plateau_elo=1740.0)
        self.assertAlmostEqual(rho_arg, 1710.0, places=6)
        self.assertAlmostEqual(elo_v2.league_translation(rho_arg), math.exp(-((70.0 / 340.0) ** 2)), places=6)
        self.assertAlmostEqual(elo_v2.match_opp_multiplier(1560.0, rho_arg), 0.925, places=6)

        # Case 4: CWC Bayern-Auckland City (P_E=1700, opp=1250) -> rho=1400, tau=0.350
        rho_cwc = elo_v2.match_translation_rho(1250.0, plateau_elo=1700.0)
        self.assertAlmostEqual(rho_cwc, 1400.0, places=6)
        self.assertAlmostEqual(elo_v2.league_translation(rho_cwc), 0.35, places=6)

        # Case 5: National cup PSG - Les Herbiers (league=1682, amateur opp=1200) -> rho=1350, tau=0.350
        rho_cdf = elo_v2.match_translation_rho(1200.0, league_elo=1682.0, is_national_cup=True)
        self.assertAlmostEqual(rho_cdf, 1350.0, places=6)
        self.assertAlmostEqual(elo_v2.league_translation(rho_cdf), 0.35, places=6)
        # National cup small-league final (league=1400, opp=1450) stays capped at league=1400 -> tau=0.350
        rho_small = elo_v2.match_translation_rho(1450.0, league_elo=1400.0, is_national_cup=True)
        self.assertAlmostEqual(rho_small, 1400.0, places=6)
        self.assertAlmostEqual(elo_v2.league_translation(rho_small), 0.35, places=6)

    def test_l1_8_inter_confederation_drift_womens_gauge_gh_and_oos_gate(self):
        # Inter-confederation drift detector
        drift = elo_v2.inter_confederation_drift(
            nation_elos={"FRA": 2000.0, "ESP": 1980.0, "EGY": 1760.0, "SEN": 1780.0},
            squad_q={"FRA": 1940.0, "ESP": 1920.0, "EGY": 1620.0, "SEN": 1700.0},
            bridge={"a": 1500.0, "b": 0.90},
            confederations={"FRA": "UEFA", "ESP": "UEFA", "EGY": "CAF", "SEN": "CAF"},
        )
        self.assertIn("UEFA", drift)
        self.assertIn("CAF", drift)
        # Women's curve anchor at 1780
        self.assertAlmostEqual(elo_v2.womens_curve_elo(1520.0, ref_elo=1520.0), 1780.0, places=6)
        self.assertAlmostEqual(elo_v2.league_translation(elo_v2.womens_curve_elo(1520.0, ref_elo=1520.0)), 1.0, places=6)
        # 7-point Gauss-Hermite posterior expectation < point estimate in concave region (and >= 0.35)
        tau_gh = elo_v2.gauss_hermite_translation(1780.0, se=45.0)
        self.assertLess(tau_gh, 1.0)
        self.assertGreater(tau_gh, 0.95)
        self.assertAlmostEqual(elo_v2.gauss_hermite_translation(1780.0, se=0.0), 1.0, places=9)
        # Out-of-sample Brier / log-loss / calibration evaluator
        metrics = elo_v2.evaluate_elo_predictions([(0.80, 1.0), (0.80, 1.0), (0.80, 0.5), (0.80, 0.5), (0.50, 0.5)] * 20)
        self.assertGreater(metrics["brier"], 0.0)
        self.assertGreater(metrics["log_loss"], 0.0)
        self.assertAlmostEqual(metrics["cal_slope_75"], 0.75 / 0.80, delta=0.05)


class Lot1LeagueLevelsV5KalmanTest(unittest.TestCase):
    """L1-6 & L1-7 contracts for League Levels v5 Kalman state-space filter and anti-circular moves."""

    def test_l1_6_kalman_preserves_zero_sum_u_exact_club_elo_on_relegation_and_honest_se(self):
        # 2 leagues (PL=1, Champ=2), 2 seasons (2024, 2025).
        # Season 2024: PL has {A, B, C, D} (A beats all); Champ has {E, F, G, H} (E beats all).
        # Cross-league matches: PL clubs beat Champ clubs consistently -> ell[1] rises above ell[2].
        # Season 2025: D relegated to Champ, E promoted to PL!
        # Critical invariant: NO -32.4 Elo artificial drop; R_i' == R_i for every club; sum(u_i) == 0 in every league!
        matches = []
        mid = 1
        # Domestic 2024
        for _ in range(3):
            for h, a, hs, as_ in (("A", "B", 2, 0), ("C", "D", 2, 0), ("A", "D", 3, 0), ("B", "C", 1, 1)):
                matches.append((mid, 2024, h, a, hs, as_, False, 1.0, 1))
                mid += 1
            for h, a, hs, as_ in (("E", "F", 3, 0), ("G", "H", 1, 1), ("E", "H", 2, 0), ("F", "G", 1, 0)):
                matches.append((mid, 2024, h, a, hs, as_, False, 1.0, 2))
                mid += 1
        # Inter-league 2024 (PL dominates Champ)
        for h, a, hs, as_ in (("A", "F", 3, 0), ("B", "G", 2, 0), ("C", "H", 2, 0), ("B", "E", 1, 0)):
            matches.append((mid, 2024, h, a, hs, as_, False, 1.15, None))
            mid += 1
        # Domestic 2025 (E promoted to PL, D relegated to Champ)
        for h, a, hs, as_ in (("A", "E", 1, 1), ("B", "C", 1, 1)):
            matches.append((mid, 2025, h, a, hs, as_, False, 1.0, 1))
            mid += 1
        for h, a, hs, as_ in (("D", "F", 1, 1), ("G", "H", 1, 1)):
            matches.append((mid, 2025, h, a, hs, as_, False, 1.0, 2))
            mid += 1

        members = {
            (1, 2024): ["A", "B", "C", "D"],
            (2, 2024): ["E", "F", "G", "H"],
            (1, 2025): ["A", "B", "C", "E"],
            (2, 2025): ["D", "F", "G", "H"],
        }
        res = elo_v2.kalman_league_levels(matches, members)
        # 1. PL > Champ after inter-league wins
        self.assertGreater(res["levels"][1], res["levels"][2] + 30.0)
        # 2. Exact zero-sum intra-league offsets u_i in every league!
        for lg in (1, 2):
            u_sum = sum(res["u"][t] for t in members[(lg, 2025)])
            self.assertAlmostEqual(u_sum, 0.0, places=9)
        # 3. Exact club Elo identity R_i == ell_{j(i)} + u_i and exact continuity across season boundary
        for t in ("A", "B", "C", "E"):
            self.assertAlmostEqual(res["ratings"][t], res["levels"][1] + res["u"][t], places=9)
        for t in ("D", "F", "G", "H"):
            self.assertAlmostEqual(res["ratings"][t], res["levels"][2] + res["u"][t], places=9)
        # 4. Honest SE stays strictly positive (never collapses to 0)
        self.assertGreater(res["se"][1], 5.0)
        self.assertGreater(res["se"][2], 5.0)
        # 5. Promotion/relegation transition conserved exact club Elos (check logged pre/post transition max delta == 0)
        self.assertAlmostEqual(res["transition_max_club_delta"], 0.0, places=9)

    def test_l1_7_move_evidence_v11_controls_age_curve_and_computes_rms_gate(self):
        # Construct stayers with realistic quadratic age curve: young players (+0.08/yr at 20) improve,
        # veterans (-0.08/yr at 34) decline. Moving players at age 20 moving league 1->2 should not bias league gap!
        stints = []
        d = lambda y, m: date(y, m, 1)
        for k in range(30):
            age = 19 + (k % 16)  # 19..34
            base = 0.2 if (k % 2 == 0) else -0.2
            age_effect = -0.012 * (age - 27) - 0.0015 * ((age - 27) ** 2)
            nxt = 0.5 * base + age_effect
            stints.append((2024, 1000 + k, 1, "winger", 1800.0, base * 20.0, d(2023, 8), d(2024, 5), float(age)))
            stints.append((2025, 1000 + k, 1, "winger", 1800.0, nxt * 20.0, d(2024, 8), d(2025, 5), float(age + 1)))
        # 6 young movers (age 20) from league 1 to equally strong league 2: raw change is positive due to age,
        # age-controlled change must be near 0!
        for k in range(6):
            age = 20.0
            age_effect = -0.012 * (age - 27) - 0.0015 * ((age - 27) ** 2)
            stints.append((2024, 2000 + k, 1, "winger", 1800.0, 0.0, d(2023, 8), d(2024, 5), age))
            stints.append((2025, 2000 + k, 2, "winger", 1800.0, age_effect * 20.0, d(2024, 8), d(2025, 5), age + 1.0))

        pairs, var, facts = elo_v2.move_evidence_v11(stints, leagues={1, 2})
        self.assertEqual(facts["moves"], 6)
        self.assertEqual(len(pairs), 1)
        _, _, n_movers, mean_change = pairs[0]
        self.assertEqual(n_movers, 6)
        self.assertAlmostEqual(mean_change, 0.0, delta=0.025)

        # RMS gate check
        rms_good = elo_v2.rms_transfer_gate([100.0, -50.0, 20.0], [90.0, -40.0, 25.0], [400.0, 400.0, 400.0])
        self.assertLessEqual(rms_good, 1.3)
        rms_bad = elo_v2.rms_transfer_gate([100.0, -50.0], [0.0, 50.0], [400.0, 400.0])
        self.assertGreater(rms_bad, 1.3)


if __name__ == "__main__":
    unittest.main()
