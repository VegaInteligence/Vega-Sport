"""Red-first tests for Lot 5: Quantitative v12 Upgrades (PAdj Defence, Covariance Parity,
Empirical Bayes GK v0, Transfer Fixed-Effects, Ternary Davidson RPS + Glicko RD,
Probabilistic Title Difficulty) and Complete Live Wiring (award J_p, level continuous + GK 4-block,
rounds v11 edition engine)."""

from __future__ import annotations

import math
import random
import sys
import unittest
from datetime import date
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from vega import award, elo_v2, level, rounds, unified_engine as ue  # noqa: E402


class Lot5QuantUpgradesUnitTest(unittest.TestCase):
    """L5-1..L5-6 quantitative research upgrades."""

    def test_l5_1_possession_adjusted_defence_padj(self):
        # Exact identity at 50% possession or missing possession
        self.assertAlmostEqual(ue.possession_adjusted_defence(10.0, 0.50), 10.0, places=9)
        self.assertAlmostEqual(ue.possession_adjusted_defence(10.0, None), 10.0, places=9)
        # 68% possession team defends far less -> raw count scaled UP; 38% team -> scaled DOWN
        adj_dom = ue.possession_adjusted_defence(10.0, 0.68)
        adj_low = ue.possession_adjusted_defence(10.0, 0.38)
        self.assertGreater(adj_dom, 10.0)
        self.assertLess(adj_low, 10.0)
        # Extreme possession values clamped cleanly (no blowup at 95% possession)
        self.assertAlmostEqual(
            ue.possession_adjusted_defence(10.0, 0.95),
            ue.possession_adjusted_defence(10.0, 0.78),
            places=9,
        )

    def test_l5_2_inter_block_covariance_normalization_unit_variance_parity(self):
        # Simulate correlated 4-block vectors (high correlation between block 0 & 1 like Ledger/Progression)
        rng = np.random.default_rng(123)
        cov = np.array([
            [1.00, 0.60, 0.10, 0.25],
            [0.60, 1.00, 0.15, 0.35],
            [0.10, 0.15, 1.00, 0.10],
            [0.25, 0.35, 0.10, 1.00],
        ])
        weights = [0.55, 0.25, 0.10, 0.10]  # AM role
        draws = rng.multivariate_normal(np.zeros(4), cov, size=4000)
        blended = [ue.covariance_normalized_blend(row, weights, cov) for row in draws]
        # Normalized blend MUST have unit variance (~1.0), whereas naive linear sum is ~0.71
        self.assertAlmostEqual(float(np.std(blended)), 1.0, delta=0.05)
        # Fallback when cov is None uses Euclidean norm sqrt(sum w_i^2)
        val_none = ue.covariance_normalized_blend([1.0, 1.0, 1.0, 1.0], weights, None)
        expected = sum(weights) / math.sqrt(sum(w * w for w in weights))
        self.assertAlmostEqual(val_none, expected, places=9)

    def test_l5_3_empirical_bayes_gk_v0_recovers_true_prior_variance(self):
        # True GK talent theta ~ N(0, tau^2) with tau = 0.16 -> true v0 = 1 / tau^2 = 39.06
        rng = np.random.default_rng(7)
        true_tau = 0.16
        true_v0 = 1.0 / (true_tau ** 2)
        obs = []
        for _ in range(400):
            v_gk = float(rng.uniform(12.0, 45.0))
            theta_true = float(rng.normal(0.0, true_tau))
            # Observed sum of goals prevented ~ N(v_gk * theta_true, v_gk)
            gp_sum = float(rng.normal(v_gk * theta_true, math.sqrt(v_gk)))
            obs.append((gp_sum, v_gk))
        res = ue.estimate_gk_eb_v0(obs)
        self.assertTrue(20.0 <= res["v0"] <= 120.0)
        self.assertAlmostEqual(res["v0"], true_v0, delta=12.0)
        self.assertGreater(res["tau_sq"], 0.0)

    def test_l5_4_transfer_fixed_effects_recovers_league_and_club_slopes(self):
        rng = np.random.default_rng(99)
        movers = []
        # True model: delta_y = -0.35 * delta_league_c + 0.18 * delta_dom_c + noise
        for _ in range(500):
            d_lg = float(rng.normal(0.0, 0.5))
            d_dom = float(rng.normal(0.0, 0.4))
            dy = -0.35 * d_lg + 0.18 * d_dom + float(rng.normal(0.0, 0.08))
            movers.append({"delta_y": dy, "delta_league_c": d_lg, "delta_dom_c": d_dom})
        fit = ue.estimate_transfer_psi_tau(movers)
        self.assertAlmostEqual(fit["beta_league"], -0.35, delta=0.04)
        self.assertAlmostEqual(fit["beta_dom"], 0.18, delta=0.04)
        self.assertEqual(fit["n"], 500)

    def test_l5_5_davidson_ternary_probs_rps_and_glicko_uncertainty(self):
        # Symmetric at equal Elo with zero home advantage
        p_h, p_d, p_a = elo_v2.davidson_outcome_probs(1700.0, 1700.0, home_adv=0.0, nu=0.80)
        self.assertAlmostEqual(p_h + p_d + p_a, 1.0, places=9)
        self.assertAlmostEqual(p_h, p_a, places=9)
        self.assertGreater(p_d, 0.25)

        # Draw prob strictly decreases for mismatches
        _, p_d_mis, _ = elo_v2.davidson_outcome_probs(2000.0, 1500.0, home_adv=0.0, nu=0.80)
        self.assertLess(p_d_mis, p_d)

        # Exact ternary RPS: perfect forecast = 0.0, uniform (1/3,1/3,1/3) on home win = 0.5*((2/3)^2+(1/3)^2) = 5/18
        m_perf = elo_v2.evaluate_elo_predictions_ternary([((1.0, 0.0, 0.0), 2)])
        self.assertAlmostEqual(m_perf["rps"], 0.0, places=9)
        m_unif = elo_v2.evaluate_elo_predictions_ternary([((1 / 3, 1 / 3, 1 / 3), 2)])
        self.assertAlmostEqual(m_unif["rps"], 5.0 / 18.0, places=6)

        # Glicko-style RD update: promoted club (high RD=150) moves strictly more than veteran club (RD=45)
        r_prom, rd_prom = elo_v2.elo_glicko_update(1500.0, 150.0, 1700.0, 50.0, 1.0)
        r_vet, rd_vet = elo_v2.elo_glicko_update(1500.0, 45.0, 1700.0, 50.0, 1.0)
        self.assertGreater(r_prom - 1500.0, r_vet - 1500.0)
        self.assertLess(rd_prom, 150.0)
        self.assertGreaterEqual(rd_vet, 30.0)

    def test_l5_6_probabilistic_title_difficulty_no_top3_cutoff(self):
        l1_elos = {"PSG": 1950.0, "OM": 1760.0, "MON": 1740.0, "LIL": 1730.0, "LYO": 1710.0, "NIC": 1690.0}
        probs = award.preseason_title_probabilities(l1_elos, n_sims=2000, seed=42)
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=6)
        self.assertGreater(probs["PSG"], 0.65)
        self.assertLess(probs["MON"], 0.15)

        f_psg = award.probabilistic_title_factor("PSG", l1_elos, max_league_elo=1826.0, n_sims=2000, seed=42)
        f_mon = award.probabilistic_title_factor("MON", l1_elos, max_league_elo=1826.0, n_sims=2000, seed=42)
        self.assertGreater(f_mon, f_psg)
        self.assertLessEqual(f_mon, 1.0)
        self.assertGreater(f_psg, 0.30)


class Lot5CompleteLiveWiringTest(unittest.TestCase):
    """L5-7 live wiring of award J_p, level continuous 24m + GK 4-block, and rounds v11."""

    def test_l5_7a_award_individual_stationary_v3_mode_and_asymmetric_fair_play(self):
        # Two players at same position with V_pr == 0 (one played 900 min, one 3000 min) -> BOTH get exact J_p == 0!
        people = {
            1: {"position": level.WINGER, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True, "measured": True},
            2: {"position": level.WINGER, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True, "measured": True},
            3: {"position": level.WINGER, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True, "measured": True},
        }
        award_matches = [
            {"player_id": 1, "team_id": 10, "position": level.WINGER, "minutes": 900.0, "scores": [0.0, 0.0, 0.0, 0.0], "stakes": 1.0, "env_elo": 1780.0},
            {"player_id": 2, "team_id": 10, "position": level.WINGER, "minutes": 3000.0, "scores": [0.0, 0.0, 0.0, 0.0], "stakes": 1.0, "env_elo": 1780.0},
            {"player_id": 3, "team_id": 10, "position": level.WINGER, "minutes": 2400.0, "scores": [12.0, 6.0, 2.0, 2.0], "stakes": 1.5, "env_elo": 1780.0},
        ]
        refs = {
            "prices": {level.WINGER: [10.0, 4.0, 2.0, 2.0]},
            "sd": {(level.WINGER, b): 1.0 for b in range(4)},
        }
        res = award.individual({}, refs, people, award_matches=award_matches, mode="stationary_v3")
        self.assertAlmostEqual(res[1]["individual"], 0.0, places=9)
        self.assertAlmostEqual(res[2]["individual"], 0.0, places=9)
        self.assertGreater(res[3]["individual"], 0.0)

        # Asymmetric Fair-Play curve compresses zero-card upside into [0.50, 0.58] while preserving full red-card penalty
        fp_clean = award.asymmetric_fair_play_score(2.0, covered=True)
        fp_neut = award.asymmetric_fair_play_score(0.0, covered=True)
        fp_red = award.asymmetric_fair_play_score(-2.5, covered=True)
        self.assertAlmostEqual(fp_neut, 0.50, places=6)
        self.assertTrue(0.50 < fp_clean <= 0.58)
        self.assertLess(fp_red, 0.25)

    def test_l5_7b_level_gk_4block_and_continuous_24m_mix(self):
        # 1. GK 4-block in level._value(): 60% Fisher ledger + 20% distribution + 10% aerial + 10% depth
        mine = {level.GOALKEEPER: [1800.0, 1800.0, level.empty_cell()]}
        comp_only_ledger = {
            level.GOALKEEPER: {"keeper_exposure": [6.0, 0.0, 0.0, 1800.0, 20.0]}
        }
        comp_with_sec = {
            level.GOALKEEPER: {
                "keeper_exposure": [6.0, 0.0, 0.0, 1800.0, 20.0],
                "gk_secondary": {"distribution": 2.0, "aerial": 1.0, "depth": 1.5},
            }
        }
        _, pos_base, _ = level._value(mine, {}, comp_mine=comp_only_ledger)
        _, pos_full, _ = level._value(mine, {}, comp_mine=comp_with_sec)
        self.assertGreater(pos_full[level.GOALKEEPER][0], pos_base[level.GOALKEEPER][0])

        # 2. Continuous 24-month match mixing with zero Aug-1st cliff + national-cup guard
        as_of = date(2026, 8, 1)
        m_july31 = {"player_id": 1, "position": level.CENTRE_FORWARD, "team_id": 10, "match_date": date(2025, 7, 31),
                    "minutes": 90.0, "raw_value": 1.0, "league_elo": 1682.0, "opp_elo": 1682.0, "is_national_cup": False}
        m_aug01 = {**m_july31, "player_id": 2, "match_date": date(2025, 8, 1)}
        m_amateur = {**m_aug01, "player_id": 3, "opp_elo": 1200.0, "is_national_cup": True}
        agg = level.mix_continuous_matches([m_july31, m_aug01, m_amateur], as_of_date=as_of)
        # No 50% Aug-1st cliff between 2025-07-31 and 2025-08-01!
        self.assertAlmostEqual(agg[1]["weight"], agg[2]["weight"], delta=0.005)
        # Amateur cup match strictly discounted to tau(1350) = 0.35 vs L1 tau(1682) = 0.920!
        self.assertLess(agg[3]["translated_value"], 0.45 * agg[2]["translated_value"])

    def test_l5_7c_rounds_season_race_enriched_wires_v11_edition_engine(self):
        # UCL edition (planned_matches=15, c_E=15/34) with KO round padding
        rows = [
            (1, 10, 90, 1.5, "centre_forward"),
            (1, 10, 90, 1.5, "centre_forward"),
            (1, 10, 90, 1.5, "centre_forward"),
            (2, 11, 90, 1.5, "centre_forward"),
            (2, 11, 90, 1.5, "centre_forward"),
            (2, 11, 90, 1.5, "centre_forward"),
        ]
        edition_meta = {
            "planned_matches": 15,
            "closed_ko_rounds": [{"round": "quarter_final", "legs": 2, "stake": 1.25}],
            "eliminated_before": {11: "quarter_final"},  # team 11 eliminated before QF -> gets KO padding!
        }
        enriched = rounds.season_race_enriched(rows, {10: 3, 11: 3}, edition_meta=edition_meta)
        by_p = {r["player_id"]: r for r in enriched}
        # Player 1 (still alive) strictly beats identical-stats player 2 (eliminated before QF -> padded prior)
        self.assertGreater(by_p[1]["level"], by_p[2]["level"])
        # Exact API scale parity grade(z) == score(level)
        for p in (1, 2):
            self.assertAlmostEqual(100.0 / (1.0 + 10.0 ** (-by_p[p]["z"] / 4.0)), by_p[p]["score"], places=6)


if __name__ == "__main__":
    unittest.main()
