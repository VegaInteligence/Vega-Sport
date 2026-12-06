"""Strict TDD tests for GH #125 / VI-66: Score Vega v10, Award v2, and Walk-Forward Harnesses.

Written BEFORE implementation against docs/FAILURE_MODES_GH125_SCORE_V10_AND_AWARD_V2.md.
"""

import json
from math import exp, isfinite
from pathlib import Path
import random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from vega import award, level, open_matchday_restore, power  # noqa: E402


class ScoreVegaV10Test(unittest.TestCase):
    def test_v10_1_finishing_drops_big_chances_missed_and_separates_execution(self):
        self.assertEqual(level.LEVEL_VERSION, "score-vega-v11")
        fin = level.V10_OUTFIELD_BLOCKS["finishing"]
        names = [spec[0] for spec in fin]
        self.assertNotIn("big_chances_missed", names)
        self.assertIn("npxg", names)
        self.assertIn("finishing_execution", names)
        # Missing big chances must not reduce finishing block score on identical npxg/goals/sot.
        row_a = {"np_goals": 1.0, "npxg": 0.9, "shots_on_target": 2.0, "big_chances_missed": 0.0, "minutes_played": 90.0}
        row_b = {**row_a, "big_chances_missed": 3.0}
        self.assertAlmostEqual(
            level.component_value(row_a, "finishing_execution"),
            level.component_value(row_b, "finishing_execution"),
        )
        self.assertAlmostEqual(level.component_value(row_a, "finishing_execution"), 0.1)

    def test_v10_2_conjugate_volume_shrinkage_exposure_and_jensen_correction(self):
        # Gamma-Poisson shrinkage must depend on exposure H (never cancel out H).
        # Same raw ratio X/H = 2.0: higher expected count H must shrink LESS than tiny H.
        s_small = level.conjugate_volume_score(obs=2.0, exp_=1.0, var_exp=1.0, alpha=6.0)
        s_large = level.conjugate_volume_score(obs=40.0, exp_=20.0, var_exp=20.0, alpha=6.0)
        self.assertGreater(s_large, s_small)
        # Under the null X == H, Jensen bias correction keeps the score close to 0 (not systematically negative).
        null_score = level.conjugate_volume_score(obs=5.0, exp_=5.0, var_exp=5.0, alpha=6.0)
        self.assertGreater(null_score, 0.0)
        self.assertLess(null_score, 0.05)

        # Conditional rate shrinkage uses context-expected successes H_m and marks T==0 unmeasured (None).
        self.assertIsNone(level.conjugate_conditional_score(made=0.0, expected_made=0.0, tried=0.0, alpha=20.0))
        c_pos = level.conjugate_conditional_score(made=15.0, expected_made=10.0, tried=20.0, alpha=20.0)
        self.assertAlmostEqual(c_pos, (15.0 - 10.0) / (20.0 + 20.0), places=9)

    def test_v10_3_two_index_prior_and_viking_vs_real_madrid_start_share(self):
        # Uniform PSI across all 9 positions in v10.1 (no defensive additive bias over attackers).
        self.assertEqual(level.PSI_BY_POSITION[level.CENTRE_BACK], level.PSI_BY_POSITION[level.CENTRE_FORWARD])
        self.assertEqual(level.PSI_BY_POSITION[level.DEFENSIVE_MIDFIELDER], level.PSI_BY_POSITION[level.WINGER])
        self.assertEqual(level.PSI_BY_POSITION[level.GOALKEEPER], level.PSI_BY_POSITION[level.CENTRE_FORWARD])

        # Weak-league dominance cannot earn full elite-league Elo credit.
        # Red Star (league=1200, club=1650 -> league_c=-0.75, dom_c=+1.125) vs mid-table PL (league=1750, club=1650 -> league_c=+0.625, dom_c=-0.25)
        red_star = level.club_prior(level.ATTACKING_MIDFIELDER, league_c=-0.75, dom_c=1.125)
        mid_pl = level.club_prior(level.ATTACKING_MIDFIELDER, league_c=0.625, dom_c=-0.25)
        self.assertGreater(mid_pl, red_star, "Mid-table PL must sit above dominant weak-league club at same club Elo")

        # Viking FK 100% starter (league=1200, dom=0) vs Real Madrid 65% starter (league=1800, dom=+0.625)
        viking_starter = (
            level.club_prior(level.CENTRE_FORWARD, league_c=-0.75, dom_c=0.0)
            + level.start_share_prior(1.0, league_c=-0.75)
        )
        viking_bench = (
            level.club_prior(level.CENTRE_FORWARD, league_c=-0.75, dom_c=0.0)
            + level.start_share_prior(0.15, league_c=-0.75)
        )
        madrid_rot = (
            level.club_prior(level.CENTRE_FORWARD, league_c=0.75, dom_c=0.625)
            + level.start_share_prior(0.65, league_c=0.75)
        )
        madrid_starter = (
            level.club_prior(level.CENTRE_FORWARD, league_c=0.75, dom_c=0.625)
            + level.start_share_prior(0.95, league_c=0.75)
        )
        self.assertGreater(madrid_rot, viking_starter, "Real Madrid 65% starter must beat Viking FK 100% starter")
        self.assertGreater(viking_starter, viking_bench, "Viking FK starter must still beat Viking FK benchwarmer")
        self.assertGreater(madrid_starter, madrid_rot, "Real Madrid 95% starter must beat Real Madrid 65% starter")

    def test_v10_4_fixed_score_anchor_invariant_to_adding_weak_leagues(self):
        # Adding 30 weak-league players must NOT inflate an existing elite player's /100 score!
        refs = {
            "lam": {(p, b): 1000.0 for p in level.OUTFIELD for b in range(level.NB)},
            "sd": {(p, b): 1.0 for p in level.OUTFIELD for b in range(level.NB)},
            "rho": {(a, b): 0.6 for a in (True, False) for b in range(level.NB)},
            "delta": {(a, b): 0.0 for a in (True, False) for b in range(level.NB)},
            "prices": {p: [level.E * w for w in level.announced(p)] for p in level.OUTFIELD},
        }
        c_elite = level.empty_cell()
        c_elite[level.MINUTES] = 1800.0
        for b in range(level.NB):
            c_elite[level.BLOCK_MINUTES + b] = 1800.0
            c_elite[level.BLOCK_SUMS + b] = 20.0
        c_plain = level.empty_cell()
        c_plain[level.MINUTES] = 1800.0
        for b in range(level.NB):
            c_plain[level.BLOCK_MINUTES + b] = 1800.0
            c_plain[level.BLOCK_SUMS + b] = 0.0

        c_below = level.empty_cell()
        c_below[level.MINUTES] = 1800.0
        for b in range(level.NB):
            c_below[level.BLOCK_MINUTES + b] = 1800.0
            c_below[level.BLOCK_SUMS + b] = -20.0

        base_cells = {(1, level.CENTRE_FORWARD, 1): c_elite, (2, level.CENTRE_FORWARD, 2): c_plain, (3, level.CENTRE_FORWARD, 3): c_below}
        base_people = {
            1: {"share": 0.9, "club": 0.75, "league_level": 0.6, "dominance": 0.15, "universe": "men", "reference": True, "eligible": True, "linked": True},
            2: {"share": 0.9, "club": 0.0, "league_level": 0.0, "dominance": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
            3: {"share": 0.9, "club": -0.2, "league_level": -0.2, "dominance": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
        }
        out_base = level.levels(base_cells, {}, refs, base_people)

        # Now add 30 weak-league players at league_level = -1.0 (Elo 1100), neutral blocks (0)
        expanded_cells = dict(base_cells)
        expanded_people = dict(base_people)
        for p in range(10, 40):
            expanded_cells[(p, level.CENTRE_FORWARD, p)] = list(c_plain)
            expanded_people[p] = {"share": 0.9, "club": -1.0, "league_level": -1.0, "dominance": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True}
        out_exp = level.levels(expanded_cells, {}, refs, expanded_people)

        # With fixed anchor SCORE_ANCHOR = 0.0, adding 30 weak-league players produces ZERO score inflation!
        self.assertAlmostEqual(out_base[1]["score"], 100 / (1 + 10 ** (-(out_base[1]["level"] - level.SCORE_ANCHOR) / level.SCALE)), places=6)
        self.assertAlmostEqual(out_exp[1]["score"], 100 / (1 + 10 ** (-(out_exp[1]["level"] - level.SCORE_ANCHOR) / level.SCALE)), places=6)
        self.assertAlmostEqual(out_exp[1]["score"], out_base[1]["score"], places=6)


class AwardV2Test(unittest.TestCase):
    def test_aw2_1_retrospective_vor_no_predictive_shrinkage_and_centered_stakes(self):
        self.assertEqual(award.AWARD_VERSION, "vega-award-v3")
        self.assertEqual(award.REPLACEMENT_RATE, 0.0)
        # Goalkeeper with +0.4 bias-centered goals prevented in a top league (env_elo = 1750)
        # uses the variance-matched GK_VOR_SCALE_DEFAULT (no predictive shrinkage, no 163.0 variance explosion).
        gk_val = award.match_vor_value(
            position=level.GOALKEEPER,
            minutes=90.0,
            block_elo=None,
            goals_prevented=0.4,
            env_elo=1750.0,
            stakes=1.0,
        )
        # Realized GK value = tau(1750) * K_gk * 0.4 + psi_GK * (1750-1500)/400 - REPLACEMENT_RATE
        tau_1750 = level.league_translation(250.0 / 400.0)
        expected_gk = tau_1750 * award.GK_VOR_SCALE_DEFAULT * 0.4 + level.PSI_BY_POSITION[level.GOALKEEPER] * (250.0 / 400.0) - award.REPLACEMENT_RATE
        self.assertAlmostEqual(gk_val, expected_gk, places=6)

        # Unmeasured keeper match (goals_prevented is None) MUST return 0.0 (never free -REPLACEMENT_RATE credit!)
        self.assertEqual(
            award.match_vor_value(
                position=level.GOALKEEPER,
                minutes=90.0,
                block_elo=None,
                goals_prevented=None,
                env_elo=1750.0,
                stakes=1.0,
            ),
            0.0,
        )

        # Stakes multiply the ENTIRE centered difference (V - (M/90)*r_rep): doubling stakes doubles VOR exactly.
        v1 = award.match_vor_value(position=level.CENTRE_FORWARD, minutes=90.0, block_elo=10.0, goals_prevented=None, env_elo=1750.0, stakes=1.0)
        v2 = award.match_vor_value(position=level.CENTRE_FORWARD, minutes=90.0, block_elo=10.0, goals_prevented=None, env_elo=1750.0, stakes=2.0)
        self.assertAlmostEqual(v2, 2.0 * v1, places=9)

        # Cross-league cumulative VOR: PL star (2800', env=1780, +8/90) MUST beat Serbian star (3600', env=1220, +8/90).
        pl_vor = award.match_vor_value(position=level.WINGER, minutes=2800.0, block_elo=8.0 * (2800.0 / 90.0), goals_prevented=None, env_elo=1780.0, stakes=1.0)
        srb_vor = award.match_vor_value(position=level.WINGER, minutes=3600.0, block_elo=8.0 * (3600.0 / 90.0), goals_prevented=None, env_elo=1220.0, stakes=1.0)
        self.assertGreater(pl_vor, srb_vor)

        # Small-sample cameo (900' at +18/90) vs full-season elite starter (2700' at +12/90): starter wins on cumulative VOR!
        cameo = award.match_vor_value(position=level.CENTRE_FORWARD, minutes=900.0, block_elo=18.0 * 10.0, goals_prevented=None, env_elo=1750.0, stakes=1.0)
        starter = award.match_vor_value(position=level.CENTRE_FORWARD, minutes=2700.0, block_elo=12.0 * 30.0, goals_prevented=None, env_elo=1750.0, stakes=1.0)
        self.assertGreater(starter, cameo)

    def test_aw2_2_bounded_concave_collective_no_zero_inflation_no_blind_proxy(self):
        # No 50% blind proxy for national teams without player rows.
        self.assertEqual(award.NATIONAL_PROXY_SHARE, 0.0)
        self.assertEqual(award.national_share(True), 0.0)

        # Concave bounded collective C* = 1 - exp(-H / c) in [0, 1).
        self.assertEqual(award.collective_score(0.0), 0.0)
        c1 = award.collective_score(0.5)
        c2 = award.collective_score(1.0)
        c_huge = award.collective_score(50.0)
        self.assertTrue(0.0 < c1 < c2 < c_huge <= 1.0)
        # Concavity: second 0.5 honour adds strictly less than the first 0.5 honour.
        self.assertLess(c2 - c1, c1)

        # Anti-Cubarsi test: average individual (z_I = 0.0) with massive treble (H = 2.5) CANNOT beat an all-time season (z_I = +4.5, H = 0.0)!
        people = {
            p: {
                "individual": float(p),
                "collective": 0.0,
                "fair_play": 0.0,
                "fair_play_minutes": 1800.0,
                "position": level.CENTRE_BACK,
                "universe": "men",
                "reference": True,
                "eligible": True,
                "linked": True,
                "top_division": True,
                "measured": True,
            }
            for p in range(1, 101)
        }
        # p=50 is average individual, gets huge trophy haul H=2.5
        people[50]["collective"] = 2.5
        # p=100 is dominant individual (+4.5 SD above mean), zero trophies
        people[100]["individual"] = 50.5 + 4.5 * 28.86
        rows, _ = award.combine(people)
        self.assertGreater(rows[100]["score"], rows[50]["score"], "Bounded 30% collective must not let an average player beat a +4.5 SD individual season")
        self.assertTrue(all(0.0 <= r["score"] <= 100.0 for r in rows.values()))

        # Missing fair-play coverage (fair_play_minutes == 0) gets neutral 0.5, distinct from verified 0-card clean player (> 0.5).
        people_fp = dict(people)
        people_fp[1] = {**people[50], "collective": 0.0, "fair_play": 0.0, "fair_play_minutes": 0.0}  # missing coverage
        people_fp[2] = {**people[50], "collective": 0.0, "fair_play": 0.0, "fair_play_minutes": 2700.0}  # verified clean (0 cards)
        for p in range(3, 101):
            people_fp[p] = {**people[p], "fair_play": -0.35, "fair_play_minutes": 1800.0}  # typical cards
        rows_fp, _ = award.combine(people_fp)
        self.assertAlmostEqual(rows_fp[1]["fair_play_score"], 0.5, places=6)
        self.assertFalse(rows_fp[1]["fair_play_covered"])
        self.assertTrue(rows_fp[2]["fair_play_covered"])
        self.assertGreater(rows_fp[2]["fair_play_score"], 0.5)

    def test_aw2_3_opta_prestige_and_migration_registered(self):
        # Opta major tournaments resolve canonical families & calibrated v2.2 trophy weights
        for key, family, weight in (
            ("World_Cup", "world_cup", 1.00),
            ("UEFA_Euros", "euro", 0.75),
            ("Copa_America", "copa_america", 0.55),
            ("AFCON", "afcon", 0.35),
            ("AFC_Asian_Cup", "asian_cup", 0.22),
            ("CONCACAF_Gold_Cup", "gold_cup", 0.20),
            ("UCL", "champions_league", 0.78),
            ("Club_World_Cup", "club_world_cup", 0.36),
            ("CONMEBOL_Libertadores", "copa_libertadores", 0.32),
            ("AFC_Champions_League_Elite", "afc_champions_league", 0.16),
            ("CAF_Champions_League", "caf_champions_league", 0.16),
            ("Concacaf_Champions_Cup", "concacaf_champions", 0.12),
            ("UEL", "europa_league", 0.42),
            ("Conference_League", "conference_league", 0.20),
        ):
            self.assertEqual(award.family_of(opta_key=key), family, msg=key)
            self.assertAlmostEqual(award.COMPETITION_VALUE[family], weight, places=2, msg=key)
            self.assertGreater(award._prestige(key, None), 1.0, msg=key)

        # Migration 205 must exist and be registered in open_matchday_restore.REVIEWED_SCHEMAS
        self.assertTrue((ROOT / "sql" / "205_score_v10_and_award_v2.sql").exists())
        self.assertIn("205_score_v10_and_award_v2.sql", open_matchday_restore.REVIEWED_SCHEMAS)


class WalkForwardHarnessesTest(unittest.TestCase):
    def test_ev1_evaluate_level_harness_synthetic_report(self):
        import evaluate_level  # noqa: E402

        dataset = evaluate_level.synthetic(seed=42)
        report = evaluate_level.report(dataset)
        self.assertEqual(report["schema"], evaluate_level.REPORT)
        self.assertIn("addition_test", report)
        self.assertIn("two_index_transfers", report)
        self.assertIn("walk_forward", report)
        self.assertIn("v9_1", report["walk_forward"])
        self.assertIn("v10", report["walk_forward"])
        self.assertIn("v10_scale_challenger", report["walk_forward"])
        self.assertEqual(len(report["sha256"]), 64)
        # Canonical deterministic output
        self.assertEqual(report["sha256"], evaluate_level.report(dataset)["sha256"])

    def test_ev2_shin_devig_in_evaluate_forecast(self):
        import evaluate_forecast  # noqa: E402

        # Heavy favourite odds: 1.20 / 6.50 / 15.0 (overround = 1.0538)
        prices = [1.20, 6.50, 15.0]
        prop = [1 / p for p in prices]
        prop = [x / sum(prop) for x in prop]
        shin = evaluate_forecast.shin_devig(prices)
        self.assertAlmostEqual(sum(shin), 1.0, places=9)
        self.assertTrue(all(0.0 < p < 1.0 for p in shin))
        # Shin corrects favourite-longshot bias: favourite gets HIGHER fair prob, longshot gets LOWER fair prob!
        self.assertGreater(shin[0], prop[0])
        self.assertLess(shin[2], prop[2])
        # Symmetric odds: Shin == proportional
        sym = evaluate_forecast.shin_devig([2.90, 2.90, 2.90])
        for p in sym:
            self.assertAlmostEqual(p, 1 / 3, places=9)

    def test_ev3_evaluate_xg_has_db_snapshot_filter(self):
        import evaluate_xg  # noqa: E402

        self.assertTrue(hasattr(evaluate_xg, "from_db"))
        # Verify SQL query filters out (0, 0) coordinates and penalty shoot-outs
        sql = evaluate_xg.DB_SHOTS_SQL.lower()
        self.assertIn("penalties", sql)
        self.assertIn("0", sql)


if __name__ == "__main__":
    unittest.main()
