"""Red-first tests for Lot 6: Live Production Wiring of Immediate Proven Model Gains.

1. Calibrated global Davidson nu (0.68, verified on 86,616 OOS RDS matches) + fit_davidson_nu MLE helper.
2. Live inter-block covariance normalization sqrt(w^T R_r w) in level.py using unified_engine.covariance_normalized_blend.
3. Default live activation of Award v3 bricks: stationary_v3 individual index (with men-only reference isolation & level key),
   asymmetric_fair_play_score in combine(), and probabilistic_title_factor in honours_of().
"""
from __future__ import annotations

import inspect
import json
import math
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from vega import award, elo_v2, level, power  # noqa: E402


class Lot6ImmediateModelGainsTest(unittest.TestCase):
    def test_L6_1_calibrated_davidson_nu_and_mle_fitter(self):
        # Default Davidson nu must be calibrated to 0.68 (verified OOS on 86,616 global RDS matches)
        self.assertAlmostEqual(elo_v2.DAVIDSON_DEFAULT_NU, 0.68, places=4)
        sig = inspect.signature(elo_v2.davidson_outcome_probs)
        self.assertAlmostEqual(sig.parameters["nu"].default, elo_v2.DAVIDSON_DEFAULT_NU, places=4)

        # Equal teams with zero home advantage -> draw rate = 0.68 / (2 + 0.68) ~= 25.37%
        ph, pd, pa = elo_v2.davidson_outcome_probs(1600.0, 1600.0, home_adv=0.0)
        self.assertAlmostEqual(pd, 0.68 / 2.68, places=6)
        self.assertAlmostEqual(ph + pd + pa, 1.0, places=9)

        # Fallback to DAVIDSON_DEFAULT_NU on sparse data (< 20 matches)
        self.assertAlmostEqual(elo_v2.fit_davidson_nu([(1500.0, 1500.0, 1)] * 5), elo_v2.DAVIDSON_DEFAULT_NU, places=6)

        # MLE fitter accurately recovers true nu = 0.66 on synthetic Davidson draws
        rng = np.random.default_rng(2026)
        true_nu = 0.66
        pairs = []
        for _ in range(4000):
            rh = float(rng.normal(1600.0, 140.0))
            ra = float(rng.normal(1600.0, 140.0))
            p_h, p_d, _ = elo_v2.davidson_outcome_probs(rh, ra, home_adv=65.0, nu=true_nu)
            u = float(rng.random())
            out = 2 if u < p_h else (1 if u < p_h + p_d else 0)
            pairs.append((rh, ra, out))
        fitted_nu = elo_v2.fit_davidson_nu(pairs, home_adv=65.0)
        self.assertAlmostEqual(fitted_nu, true_nu, delta=0.04)

    def test_L6_2_level_live_covariance_normalization_equalizes_correlated_hybrid_roles(self):
        self.assertTrue(level.SETTINGS.get("covariance_normalization"))

        # Build two roles with identical unit marginal block variance:
        # - wide_midfielder: blocks 0,1,2 strongly positively correlated (r=0.75) -> naive blend inflates SD!
        # - central_midfielder: orthogonal blocks (r=0.0)
        rng = np.random.default_rng(42)
        n_per_role = 120
        cov_corr = np.array([
            [1.00, 0.75, 0.75, 0.00, 0.20],
            [0.75, 1.00, 0.75, 0.00, 0.20],
            [0.75, 0.75, 1.00, 0.00, 0.20],
            [0.00, 0.00, 0.00, 1.00, 0.00],
            [0.20, 0.20, 0.20, 0.00, 1.00],
        ])
        cov_orth = np.eye(5)
        wm_draws = rng.multivariate_normal(np.zeros(5), cov_corr, size=n_per_role)
        cm_draws = rng.multivariate_normal(np.zeros(5), cov_orth, size=n_per_role)

        # Build cells + refs so talents ~= draws (small lambda -> minimal shrinkage)
        now = {}
        people = {}
        prices = {r: [level.E * w for w in level.announced(r)] for r in level.OUTFIELD}
        refs = {
            "lam": {(r, b): 90.0 for r in level.OUTFIELD for b in range(level.NB)},
            "sd": {(r, b): 1.0 for r in level.OUTFIELD for b in range(level.NB)},
            "prices": prices,
            "rho": {(near, b): 0.0 for near in (True, False) for b in range(level.NB)},
            "delta": {(near, b): 0.0 for near in (True, False) for b in range(level.NB)},
        }
        mins = 2700.0
        for idx, (pos, draws) in enumerate([(level.WIDE_MIDFIELDER, wm_draws), (level.CENTRAL_MIDFIELDER, cm_draws)]):
            for i in range(n_per_role):
                pid = idx * 1000 + i + 1
                c = level.empty_cell()
                c[level.MINUTES] = mins
                for b in range(level.NB):
                    c[level.BLOCK_MINUTES + b] = mins
                    # per-90 rate = draws[i, b] -> sum = draws[i, b] * (mins / 90)
                    c[level.BLOCK_SUMS + b] = float(draws[i, b]) * (mins / 90.0)
                now[(pid, pos, 10 + idx)] = c
                people[pid] = {
                    "share": 0.8, "share_known": True, "club": 0.0, "league_level": 0.0,
                    "dominance": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True,
                }

        refs["block_corr"] = level.measure_block_correlations(now, {}, refs, people)
        out = level.levels(now, {}, refs, people)
        # refs must record block_corr for "men" and round-trip cleanly through pack/unpack
        self.assertIn("block_corr", refs)
        self.assertIn("men", refs["block_corr"])
        self.assertIn(level.WIDE_MIDFIELDER, refs["block_corr"]["men"])
        packed = level.pack(refs)
        self.assertEqual(json.loads(json.dumps(packed)), packed)
        unpacked = level.unpack(packed)
        self.assertIn("block_corr", unpacked)

        # Compute actual SD of normalized WM blocks vs naive un-normalized WM blocks
        wm_blocks = [out[i + 1]["blocks"] for i in range(n_per_role)]
        wm_naive = [
            sum(prices[level.WIDE_MIDFIELDER][b] * out[i + 1]["positions"][level.WIDE_MIDFIELDER]["talents"][b] for b in range(level.NB))
            for i in range(n_per_role)
        ]
        sd_norm = float(np.std(wm_blocks, ddof=1))
        sd_naive = float(np.std(wm_naive, ddof=1))
        # Covariance normalization must strictly deflate the correlated WM inflation (> 15% reduction here)
        self.assertLess(sd_norm, 0.86 * sd_naive)
        # And match expected Euclidean target SD (~ ||p_wm||_2)
        p_norm = math.sqrt(sum(w * w for w in prices[level.WIDE_MIDFIELDER]))
        self.assertAlmostEqual(sd_norm, p_norm, delta=1.5)

    def test_L6_3_award_v3_defaults_stationary_asymmetric_fp_and_probabilistic_title(self):
        cur_settings = award.settings()
        self.assertEqual(cur_settings["individual_mode"], "stationary_v3")
        self.assertEqual(cur_settings["fair_play_mode"], "symmetric_v3")
        self.assertEqual(cur_settings["league_factor_mode"], "top3_rivals_gaussian")

        # 1) award.individual defaults to stationary_v3 when award_matches is provided,
        # returns BOTH "level" and "individual", enforces 0-minutes-subsidy, and isolates men from women!
        refs = {
            "prices": {level.WINGER: [10.0, 4.0, 2.0, 1.0, 1.0]},
            "sd": {(level.WINGER, b): 1.0 for b in range(5)},
        }
        people_men = {
            1: {"position": level.WINGER, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True, "measured": True},
            2: {"position": level.WINGER, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True, "measured": True},
            3: {"position": level.WINGER, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True, "measured": True},
        }
        matches_men = [
            {"player_id": 1, "team_id": 10, "position": level.WINGER, "minutes": 900.0, "scores": [0.0] * 5, "stakes": 1.0, "env_elo": 1780.0},
            {"player_id": 2, "team_id": 10, "position": level.WINGER, "minutes": 3000.0, "scores": [0.0] * 5, "stakes": 1.0, "env_elo": 1780.0},
            {"player_id": 3, "team_id": 10, "position": level.WINGER, "minutes": 2400.0, "scores": [12.0, 6.0, 2.0, 1.0, 1.0], "stakes": 1.5, "env_elo": 1780.0},
        ]
        res_men = award.individual({}, refs, people_men, award_matches=matches_men)
        self.assertIn("level", res_men[3])
        self.assertIn("individual", res_men[3])
        self.assertAlmostEqual(res_men[3]["level"], res_men[3]["individual"], places=9)
        self.assertAlmostEqual(res_men[1]["level"], 0.0, places=9)
        self.assertAlmostEqual(res_men[2]["level"], 0.0, places=9)
        self.assertGreater(res_men[3]["level"], 0.0)

        # Adding women's matches must NOT shift men's stationary_v3 individual index
        people_both = {
            **people_men,
            99: {"position": level.WINGER, "universe": "women", "reference": True, "eligible": True, "linked": True, "top_division": True, "measured": True},
        }
        matches_both = matches_men + [
            {"player_id": 99, "team_id": 90, "position": level.WINGER, "minutes": 2700.0, "scores": [40.0, 20.0, 10.0, 5.0, 5.0], "stakes": 1.0, "env_elo": 1500.0},
        ]
        res_both = award.individual({}, refs, people_both, award_matches=matches_both)
        self.assertAlmostEqual(res_men[3]["level"], res_both[3]["level"], places=9)

        # 2) award.combine() defaults to symmetric fair_play_score (aligned with 02-ballon-dor.md & rankings.mjs)
        # while supporting opt-in fair_play_mode="asymmetric_v3" (clean upside capped <= 0.58, red cards < 0.25)
        fp_people = {
            p: {
                "individual": 10.0, "collective": 0.0,
                "fair_play": 0.0 if p == 1 else (-1.5 if p == 2 else -0.3),
                "fair_play_minutes": 2700.0 if p != 3 else 0.0,
                "position": level.CENTRE_FORWARD, "universe": "men",
                "reference": True, "eligible": True, "linked": True, "top_division": True, "measured": True,
            }
            for p in range(1, 25)
        }
        fp_spreads = {"individual": [10.0, 2.0], "collective": [0.0, 1.0], "fair_play": {level.CENTRE_FORWARD: [-0.3, 0.12]}}
        fp_sym, _ = award.combine(fp_people, spreads=fp_spreads)
        self.assertGreater(fp_sym[1]["fair_play_score"], 0.58)
        self.assertLess(fp_sym[2]["fair_play_score"], 0.25)
        self.assertAlmostEqual(fp_sym[3]["fair_play_score"], 0.50, places=6)
        fp_asym, _ = award.combine(fp_people, spreads=fp_spreads, fair_play_mode="asymmetric_v3")
        self.assertTrue(0.50 < fp_asym[1]["fair_play_score"] <= 0.58, f"opt-in asymmetric clean upside must be <= 0.58, got {fp_asym[1]['fair_play_score']}")
        self.assertLess(fp_asym[2]["fair_play_score"], 0.25)
        self.assertAlmostEqual(fp_asym[3]["fair_play_score"], 0.50, places=6)

        # 3) award.honours_of() wires deterministic zero-look-ahead facteur_rivaux (02 §3.A)
        l1_elos = {1: 1950.0, 2: 1760.0, 3: 1740.0, 4: 1730.0, 5: 1700.0, 6: 1680.0}
        inputs = {
            "editions": {200: (award.LEAGUE, 1682.0, None, None, None, "FRA")},
            "teams": {
                (200, 1): {"played": 34, "matches": 34, "national": False},
                (200, 3): {"played": 34, "matches": 34, "national": False},
            },
            "progress": {200: (340, 340)},
            "ranks": {(200, 1): 1, (200, 3): 1},
            "strongest": 1826.0,
            "country_leagues": {"FRA": 1682.0},
            "club_leagues": {},
            "league_club_elos": {200: l1_elos},
            "max_rivals_elo": 1920.0,
            "minutes": {(200, 1): {101: 3060.0}, (200, 3): {301: 3060.0}},
            "honoured": {},
            "windows": {},
            "seen": set(),
        }
        hs = {h["player"]: h for h in award.honours_of(inputs, {101, 301})}
        expected_psg = award.facteur_rivaux(1, l1_elos, max_rivals_elo=1920.0)
        expected_mon = award.facteur_rivaux(3, l1_elos, max_rivals_elo=1920.0)
        self.assertAlmostEqual(hs[101]["factor"], expected_psg, places=6)
        self.assertAlmostEqual(hs[301]["factor"], expected_mon, places=6)
        self.assertGreater(hs[301]["factor"], hs[101]["factor"])

        # 4) power.py passes mode="stationary_v3" to award.individual
        power_src = (ROOT / "backend/vega/power.py").read_text()
        self.assertIn('mode="stationary_v3"', power_src)


if __name__ == "__main__":
    unittest.main()
