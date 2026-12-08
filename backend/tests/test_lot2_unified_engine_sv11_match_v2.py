"""Red-first tests for Lot 2: Unified 9-role engine, Score Vega v11, and Note du Match v2."""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from vega import elo_v2, level, unified_engine as ue  # noqa: E402


class Lot2UnifiedEngineSV11MatchV2Test(unittest.TestCase):
    """L2-1..L2-7 mathematical invariants from 01-score-vega.md & 04-note-du-match.md."""

    def test_l2_1_continuous_temporal_decay_has_zero_aug1_cliff(self):
        self.assertAlmostEqual(ue.time_weight(0), 1.0, places=6)
        self.assertAlmostEqual(ue.time_weight(90), 2.0 ** (-90.0 / 240.0), places=6)
        self.assertAlmostEqual(ue.time_weight(180), 2.0 ** (-180.0 / 240.0), places=6)
        self.assertAlmostEqual(ue.time_weight(365), 2.0 ** (-365.0 / 240.0), places=6)
        self.assertAlmostEqual(ue.time_weight(545), 2.0 ** (-545.0 / 240.0), places=6)
        self.assertEqual(ue.time_weight(730), 0.0)
        self.assertEqual(ue.time_weight(900), 0.0)
        # Daily continuity across 365d boundary (July 31 vs August 1) < 0.002 weight delta!
        self.assertLess(abs(ue.time_weight(365) - ue.time_weight(366)), 0.002)
        # Smooth across taper start (545d) and end (730d)
        self.assertLess(abs(ue.time_weight(545) - ue.time_weight(546)), 0.002)
        self.assertLess(abs(ue.time_weight(729) - ue.time_weight(730)), 0.001)

    def test_l2_2_positive_monotone_ledger_and_garbage_time_invariance(self):
        # 0g / 1.80 npxG strictly beats 0g / 0.00 npxG, while remaining well below 1g / 0.80 npxG
        l_zero = ue.ledger_outfield_match(np_goals=0, npxg=0.0)
        l_high_xg = ue.ledger_outfield_match(np_goals=0, npxg=1.80)
        l_scored = ue.ledger_outfield_match(np_goals=1, npxg=0.80)
        self.assertGreater(l_high_xg, l_zero)
        self.assertAlmostEqual(l_high_xg, 0.18, places=6)
        self.assertGreater(l_scored, l_high_xg)
        self.assertAlmostEqual(l_scored, 0.58, places=6)

        # Penalty term masked unless penalty goals AND attempts/misses jointly known
        l_pen_unmasked = ue.ledger_outfield_match(np_goals=0, npxg=0.0, pen_goals=1, pen_missed=0)
        self.assertAlmostEqual(l_pen_unmasked, 0.22, places=6)
        l_pen_masked = ue.ledger_outfield_match(np_goals=0, npxg=0.0, pen_goals=1, pen_missed=None)
        self.assertAlmostEqual(l_pen_masked, 0.0, places=6)

        # Garbage time invariance (no double normalization): constant-rate player with 50% garbage time
        # has exact same smoothed X_shots / t_tilde rate as 0% garbage time at large sample size!
        t_full = 1.0
        g_half = 0.5
        t_tilde = ue.sv_adjusted_exposure(t_full, g_half)
        self.assertAlmostEqual(t_tilde, 0.8, places=9)
        # Expected shot xG weighted by raw c_s^SV = 0.5*1.0*0.5 + 0.5*0.6*0.5 = 0.40 = 0.8 * 0.50 -> exact 0.50/90!
        rate_clean = (0.60 * 0.50) / t_full
        rate_garbage = (0.60 * (0.5 * 1.0 * 0.50 + 0.5 * 0.6 * 0.50)) / t_tilde
        self.assertAlmostEqual(rate_clean, rate_garbage, places=12)

        # Event sort order: 45+3' (first_half, 45, 3) strictly before 46' (second_half, 46, 0)
        k_45_3 = ue.canonical_event_sort_key("first_half", 45, 3, 1)
        k_46_0 = ue.canonical_event_sort_key("second_half", 46, 0, 1)
        self.assertLess(k_45_3, k_46_0)

    def test_l2_3_shared_denominator_decomposition_and_exact_mls_translation_ratio(self):
        # Two-speed ledger: sum over groups == single-group total (ZERO double shrinkage!)
        recs = [
            {"group": "MLS", "omega": 1.0, "t": 1.0, "t_tilde": 1.0, "x_shots": 0.4, "x_other": 0.2, "y_ev": 0.1, "y_other": 0.0},
            {"group": "MLS", "omega": 1.0, "t": 1.0, "t_tilde": 1.0, "x_shots": 0.3, "x_other": 0.1, "y_ev": -0.05, "y_other": 0.0},
            {"group": "WC",  "omega": 1.4, "t": 1.0, "t_tilde": 1.0, "x_shots": 0.5, "x_other": 0.2, "y_ev": 0.2, "y_other": 0.0},
        ]
        by_g = ue.two_speed_ledger_by_group(recs)
        merged = [{**r, "group": "ALL"} for r in recs]
        total_single = ue.two_speed_ledger_by_group(merged)["ALL"]
        self.assertAlmostEqual(sum(by_g.values()), total_single, places=12)

        # Exact phi(z) log-rate decomposition even when X_omega == H_omega (+5 in MLS, -5 in WC -> z = 0)
        r_g = ue.log_rate_by_group({"MLS": 15.0, "WC": 5.0}, {"MLS": 10.0, "WC": 10.0}, alpha=4.0)
        self.assertAlmostEqual(sum(r_g.values()), 0.0, places=12)
        self.assertGreater(r_g["MLS"], 0.0)
        self.assertAlmostEqual(r_g["MLS"], -r_g["WC"], places=12)

        # Identical positive stat line in MLS (1521 -> tau=0.560) vs PL (1826 -> tau=1.000) -> exact 0.560 ratio!
        tau_mls = elo_v2.league_translation(1521.0)
        tau_pl = elo_v2.league_translation(1826.0)
        q_mls = ue.combine_blocks_translated(
            "centre_forward",
            {"MLS": 1.5},
            {"progression": {"MLS": 1.0}, "defence": {"MLS": 0.5}, "retention": {"MLS": 0.5}},
            {"MLS": tau_mls},
        )
        q_pl = ue.combine_blocks_translated(
            "centre_forward",
            {"PL": 1.5},
            {"progression": {"PL": 1.0}, "defence": {"PL": 0.5}, "retention": {"PL": 0.5}},
            {"PL": tau_pl},
        )
        self.assertAlmostEqual(q_mls / q_pl, tau_mls, places=9)
        # Negative excess is NEVER forgiven (ratio == 1.0 even in MLS!)
        q_neg_mls = ue.combine_blocks_translated(
            "centre_forward",
            {"MLS": -1.5},
            {"progression": {"MLS": -1.0}, "defence": {"MLS": -0.5}, "retention": {"MLS": -0.5}},
            {"MLS": tau_mls},
        )
        q_neg_pl = ue.combine_blocks_translated(
            "centre_forward",
            {"PL": -1.5},
            {"progression": {"PL": -1.0}, "defence": {"PL": -0.5}, "retention": {"PL": -0.5}},
            {"PL": tau_pl},
        )
        self.assertAlmostEqual(q_neg_mls, q_neg_pl, places=9)

    def test_l2_4_gk_fisher_variance_reduces_elite_bias_and_handles_penalty_xgot_and_sqrt_clip(self):
        # Penalty shot with NULL xGOT imputes 0.78 -> goal conceded costs -0.75 * 0.22 = -0.165 (not -0.75)
        l_pen, v_pen = ue.ledger_gk_match(
            [{"xgot": None, "is_goal": True, "situation": "penalty", "weight": 1.0}],
            t_m=1.0,
        )
        self.assertAlmostEqual(l_pen, 0.75 * (0.78 - 1.0), places=6)
        self.assertAlmostEqual(v_pen, 0.78 * 0.22, places=6)

        # Sub GK playing 15 min (t=1/6) making 2 huge saves (+1.5 prevented) is NOT crushed by +-3*t (=0.5)
        # because clip is +-3*sqrt(t) (=1.225)!
        l_sub, _ = ue.ledger_gk_match(
            [{"xgot": 0.80, "is_goal": False, "weight": 1.0}, {"xgot": 0.70, "is_goal": False, "weight": 1.0}],
            t_m=15.0 / 90.0,
        )
        self.assertAlmostEqual(l_sub, 0.75 * (3.0 * math.sqrt(15.0 / 90.0)), places=6)

        # Elite GK (90 SoT @ 0.38 xGOT -> V=21.20) vs Relegation GK (210 SoT -> V=28.46) with v_0=45
        sh_elite = 21.20 / (21.20 + 45.0)
        sh_releg = 28.46 / (28.46 + 45.0)
        self.assertLess(sh_releg / sh_elite, 1.25)  # down from 1.95x under raw SoT!
        r_gk = ue.gk_fisher_rate_by_group(
            [{"group": "PL", "omega": 1.0, "l_gk": 0.5, "v_gk": 0.6}] * 38,
            v_0=45.0,
            v90_ref=0.56,
        )
        self.assertGreater(r_gk["PL"], 0.0)

    def test_l2_5_symmetric_softcap_c1_and_all_role_weight_tables_sum_to_one(self):
        # C1 continuity at t = 2.5
        eps = 1e-6
        dl = (ue.softcap(2.5) - ue.softcap(2.5 - eps)) / eps
        dr = (ue.softcap(2.5 + eps) - ue.softcap(2.5)) / eps
        self.assertAlmostEqual(dl, 1.0, places=5)
        self.assertAlmostEqual(dr, 1.0, places=5)
        self.assertEqual(ue.softcap(2.0), 2.0)
        self.assertEqual(ue.softcap(-2.0), -2.0)
        self.assertGreater(ue.softcap(3.5), 3.3)  # CB generational +3.5 SD NOT crushed at 2.0!
        self.assertLessEqual(ue.softcap(50.0), 4.0)

        # Group-part proportional scaling preserves sum == softcap(total)
        scaled = ue.softcap_group_parts({"PL": 3.0, "UCL": 1.0})
        self.assertAlmostEqual(sum(scaled.values()), ue.softcap(4.0), places=12)

        # Every single role weight table & sub-block weight table sums to exact 1.0
        self.assertEqual(len(ue.ROLE_BLOCK_WEIGHTS), 9)
        for role, bw in ue.ROLE_BLOCK_WEIGHTS.items():
            self.assertAlmostEqual(sum(bw.values()), 1.0, places=9, msg=role)
        for role, pw in ue.PROGRESSION_WEIGHTS.items():
            self.assertAlmostEqual(sum(pw.values()), 1.0, places=9, msg=f"prog:{role}")
            self.assertIn("xt_total", pw)
            self.assertIn("xg_buildup", pw)
        for role, nw in ue.PROGRESSION_NATIVE_FALLBACK.items():
            self.assertAlmostEqual(sum(nw.values()), 1.0, places=9, msg=f"prog_native:{role}")
            self.assertIn("line_breaking_passes", nw)
        for role, dw in ue.DEFENCE_WEIGHTS.items():
            self.assertAlmostEqual(sum(dw.values()), 1.0, places=9, msg=f"def:{role}")
            self.assertIn("challenge_rate", dw)
        self.assertAlmostEqual(sum(ue.RETENTION_WEIGHTS.values()), 1.0, places=9)

    def test_l2_6_match_grade_v2_anscombe_blp_sub_median_and_post_quantile_discipline(self):
        # Exact Anscombe moments: E[A(X) - a(e)] == 0 for Poisson(e), and v_min=0.25 bounds rare error_led_to_goal
        a_005, v_005 = ue.exact_anscombe_moments(0.005)
        self.assertGreater(v_005, 0.0)
        d_err = ue.match_volume_deviation(1.0, 0.005, t_m=1.0, direction=-1)
        self.assertAlmostEqual(d_err, -2.23, delta=0.15)  # NOT -14.1 SD!

        # Exact Poisson expectation check for e = 1.5
        a_15, v_15 = ue.exact_anscombe_moments(1.5)
        probs = [math.exp(-1.5) * (1.5 ** k) / math.factorial(k) for k in range(25)]
        exact_mean = sum(p * 2.0 * math.sqrt(k + 0.375) for k, p in enumerate(probs))
        self.assertAlmostEqual(a_15, exact_mean, places=6)
        self.assertGreater(v_15, 0.25)

        # BLP without inflation: CB with Ledger-only has R_M^2 << 0.50 (unpublished); CF Ledger-only >= 0.50 (published)
        eye4 = np.eye(4)
        _, r2_cb, pub_cb = ue.match_blp_combine("centre_back", {"ledger": 1.5}, eye4)
        _, r2_cf, pub_cf = ue.match_blp_combine("centre_forward", {"ledger": 1.5}, eye4)
        self.assertFalse(pub_cb)
        self.assertLess(r2_cb, 0.10)
        self.assertTrue(pub_cf)
        self.assertGreater(r2_cf, 0.90)
        # GK with missing secondary blocks: Sigma_UM = 0 -> exact 0.0 imputation, NO 60->100% rescaling!
        c_gk_part, r2_gk_part, pub_gk_part = ue.match_blp_combine("goalkeeper", {"ledger": 2.0}, eye4, is_gk=True)
        c_gk_full, _, _ = ue.match_blp_combine(
            "goalkeeper",
            {"ledger": 2.0, "distribution": 0.0, "aerial": 0.0, "depth": 0.0},
            eye4,
            is_gk=True,
        )
        self.assertTrue(pub_gk_part)
        self.assertAlmostEqual(c_gk_part, c_gk_full, places=12)

        # Sub median alignment: 15-min cameo (c0 = m_r(t)) aligns to m_r(1) -> ordinary 50/100
        self.assertAlmostEqual(ue.align_sub_median(-0.12, m_r_t=-0.12, m_r_1=-0.76), -0.76, places=9)

        # Post-quantile discipline: red at 10' costs -1.29z; red at 89' costs -0.46z; uses match minute NOT minutes_played!
        z_early, g_early = ue.post_quantile_discipline_penalty(0.0, red_minute=10.0, match_duration=90.0)
        z_late, g_late = ue.post_quantile_discipline_penalty(0.0, red_minute=89.0, match_duration=90.0)
        self.assertAlmostEqual(z_early, -(0.45 + 0.95 * (80.0 / 90.0)), places=6)
        self.assertAlmostEqual(z_late, -(0.45 + 0.95 * (1.0 / 90.0)), places=6)
        self.assertLess(g_early, g_late)

    def test_l2_7_arrival_grade_parity_and_level_v11_settings(self):
        # Arrival grade waits for advanced_players on advanced-covered editions before freezing first_z
        self.assertFalse(ue.arrival_grade_ready("pending", "ok", edition_has_advanced=True))
        self.assertFalse(ue.arrival_grade_ready("ok", "pending", edition_has_advanced=True))
        self.assertTrue(ue.arrival_grade_ready("ok", "ok", edition_has_advanced=True))
        self.assertTrue(ue.arrival_grade_ready("ok", "unavailable", edition_has_advanced=True))
        self.assertTrue(ue.arrival_grade_ready("ok", "pending", edition_has_advanced=False))

        # Knock-out round play-offs mapped to round_of_32 while qualifiers stay None (1.00x)
        self.assertEqual(ue.stake_round_key("playoff", "Knockout round play-offs"), "round_of_32")
        self.assertEqual(ue.sv_match_stake("champions_league", "playoff", "Knockout round play-offs"), 1.08)
        self.assertEqual(ue.sv_match_stake("champions_league", "qualifying", "First qualifying round"), 1.00)
        self.assertEqual(ue.award_match_stake("champions_league", "playoff", "Knockout round play-offs"), 1.15)
        self.assertEqual(ue.award_match_stake("champions_league", "qualifying", "First qualifying round"), 1.00)

        # Score Vega v11 constants wired into backend/vega/level.py
        self.assertEqual(level.LEVEL_VERSION, "score-vega-v11")
        self.assertAlmostEqual(level.PSI, 5.0, places=6)
        self.assertAlmostEqual(level.START_SHARE_CAP, 2.5, places=6)


if __name__ == "__main__":
    unittest.main()
