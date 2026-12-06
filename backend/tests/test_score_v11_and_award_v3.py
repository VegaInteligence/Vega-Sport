"""GH #464 / Linear VI-236 — Strict TDD tests for Score Vega v11 & Ballon d'Or v3.

Documented failure modes & edge cases tested (RED before implementation):
  - V11-1 (Flat DOM_CLUB_WEIGHT = 0.85 inflates weak-league giants):
      Domestic dominance (club_elo - league_elo > 0) weighted at 0.85 equally in Qatar/Slovakia/Serbia
      as in Top-5 leagues. v11 gates positive dom_c weight linearly via dom_club_weight(league_c) from
      0.25 (Elo <= 1400) to 0.85 (Elo >= 1700), keeping negative dom_c always at 0.85 and uniform PSI=10.
  - V11-2 (Zero league translation on positive blocks — Messi MLS +19.0 & 2026/27 minor leagues in Top 10):
      Outperforming league average in MLS, Slovakia, Poland, Qatar, Belgium, or Eredivisie earned 100%
      of Premier League block Elo. v11 applies asymmetric Elo-anchored Gaussian league_translation(league_c)
      = max(0.35, exp(-((max(0, 1780 - league_elo) / 340)^2))) strictly to positive blocks > 0
      (never forgiving negative blocks <= 0).
  - V11-3 (Empirical Bayes SD attenuation, finishing_execution k_c, and outlier bounds):
      _conjugate_component_raw() returns exact shrinkage weight k_c (npxg / (npxg + 12) for execution);
      _component_scales() de-attenuates tau = sqrt(var / max(mean_k, 0.05)) while preserving zero-SD fallback;
      _conjugate_block_obs() clips component z_c at ±4.0 and uses exact weighted w_r; BLOCK_BOUND = 3.0.
  - V11-4 (Single-stat goalkeeper model pushes pure shot-stoppers into World Top 6):
      v11 combines xGOT shot-stopping (60%) with distribution (20%), aerial (10%), and depth/sweeping (10%)
      inside existing components JSONB, falling back cleanly to 100% shot-stopping when secondary GK stats
      are absent.
  - AW3-1 (Tottenham 17th > PSG European Champion context inversion & minutes-farming subsidy):
      level.read() passed raw comp_elo as award_matches.env_elo (giving Tottenham 17th +8.1 vs PSG +4.6),
      and REPLACEMENT_RATE = -6.0 granted +6 Elo/90 just for being on the pitch.
      v3 passes league-gated real team/opponent env_elo + league_c, sets REPLACEMENT_RATE = 0.0, applies
      league_translation on positive ind_elo, and clamps single-match GK/outfield outliers.
  - AW3-2 (Weak decisive-match stakes & PitchAPI-only MATCH_STAKES):
      power.MATCH_STAKES gave UCL Final only 1.32x and ignored Opta-only competitions (1.00x).
      v3 adds dedicated decoupled award_match_stakes() across PitchAPI + Opta + open-cups (UCL QF 2.0,
      SF 2.5, Final 3.2; World Cup QF 2.2, SF 2.8, Final 3.5) without touching power.PRESTIGE/STAGE/match_stakes().
  - AW3-3 (Back-to-back international/continental title defense bonus & v2.2 preservation):
      Defending an international/continental title (e.g., consecutive UCL wins) grants +15% on that
      trophy's value ONLY when the same player won that canonical family in season - 1 (share > 0);
      never applies to domestic leagues, domestic cups, non-winners, or newly signed players.
      All locked v2.2 trophy weights (COMPETITION_VALUE, COLLECTIVE_SCALE_C=1.00, CUP_VALUE=0.10,
      LEAGUE_SCALE=240.0) remain 100% intact.
  - AW3-4 (Strict v3 upgrade safety & Article 4 hover label):
      COMPATIBLE_INDIVIDUAL_VERSIONS = {"vega-award-v3"} (never fast-upgrades v2.1/v2.2 runs with stale VOR),
      all new individual keys sit in _INDIVIDUAL_SETTINGS_KEYS, and fr.js uses "Collectif & palmarès".
"""

import math
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from vega import award, level, power  # noqa: E402

DSN = os.environ.get("VEGA_V2_MODELS_TEST_DSN")


class ScoreV11AndAwardV3UnitTest(unittest.TestCase):
    def test_v11_1_league_gated_dom_club_weight(self):
        self.assertEqual(level.LEVEL_VERSION, "score-vega-v11")
        self.assertAlmostEqual(level.dom_club_weight(-0.50), 0.25, places=6)  # Elo 1300
        self.assertAlmostEqual(level.dom_club_weight(-0.25), 0.25, places=6)  # Elo 1400
        self.assertAlmostEqual(level.dom_club_weight(0.50), 0.85, places=6)   # Elo 1700
        self.assertAlmostEqual(level.dom_club_weight(0.81), 0.85, places=6)   # PL 1825

        # Midpoint Elo 1550 (league_c = 0.125): exactly halfway between 0.25 and 0.85 -> 0.55
        self.assertAlmostEqual(level.dom_club_weight(0.125), 0.55, places=6)

        # Continuity at dom_c = 0 and negative dominance always penalized at 0.85
        self.assertAlmostEqual(
            level.club_prior(level.CENTRAL_MIDFIELDER, -0.25, 1e-9),
            level.club_prior(level.CENTRAL_MIDFIELDER, -0.25, -1e-9),
            places=5,
        )
        # Weak-league giant (Qatar 1320, Al Sadd 1620 -> league_c=-0.45, dom_c=+0.75) vs mid-table PL (1750, 1650 -> +0.625, -0.25)
        qatar_giant = level.club_prior(level.CENTRE_FORWARD, (1320 - 1500) / 400.0, (1620 - 1320) / 400.0)
        mid_pl = level.club_prior(level.CENTRE_FORWARD, (1750 - 1500) / 400.0, (1650 - 1750) / 400.0)
        self.assertGreater(mid_pl, qatar_giant)

        # Negative dom_c in weak league still penalized at 0.85 (not forgiven)
        weak_neg = level.club_prior(level.CENTRE_FORWARD, -0.45, -0.20)
        self.assertAlmostEqual(weak_neg, 10.0 * (-0.45 + 0.85 * (-0.20)), places=6)

    def test_v11_2_asymmetric_elo_anchored_league_translation(self):
        # Monotonic smooth curve anchored at 1780 Elo, scale 340, floor 0.35
        tau = lambda elo: level.league_translation((elo - level.R_REF) / 400.0)
        self.assertAlmostEqual(tau(1825.8), 1.000, places=3)  # PL
        self.assertGreater(tau(1713.0), 0.94)                 # Bundesliga
        self.assertGreater(tau(1704.2), 0.94)                 # LaLiga
        self.assertGreater(tau(1682.3), 0.90)                 # Ligue 1
        self.assertLess(tau(1570.0), 0.72)                    # Belgium (Union SG)
        self.assertLess(tau(1554.4), 0.68)                    # Eredivisie (FC Twente)
        self.assertLess(tau(1520.0), 0.60)                    # MLS (Inter Miami)
        self.assertAlmostEqual(tau(1380.0), 0.35, places=3)   # Slovakia floor
        self.assertAlmostEqual(tau(1320.0), 0.35, places=3)   # Qatar floor

        # Messi MLS +19.0 raw blocks translated below Dembele PSG +14.2 * 0.92
        self.assertLess(19.0 * tau(1520.0), 14.2 * tau(1682.3))

        # Asymmetric application in levels(): positive blocks discounted, negative blocks NEVER forgiven
        refs = {
            "lam": {(p, b): 1000.0 for p in level.OUTFIELD for b in range(level.NB)},
            "sd": {(p, b): 1.0 for p in level.OUTFIELD for b in range(level.NB)},
            "prices": {p: [level.E * w for w in level.announced(p)] for p in level.OUTFIELD},
            "rho": {(near, b): 0.5 for near in (True, False) for b in range(level.NB)},
            "delta": {(near, b): 0.0 for near in (True, False) for b in range(level.NB)},
        }

        def cell(rate_val):
            c = level.empty_cell()
            c[level.MINUTES] = 1800.0
            for b in range(level.NB):
                c[level.BLOCK_MINUTES + b] = 1800.0
                c[level.BLOCK_SUMS + b] = rate_val * (1800.0 / 90.0)
            return c

        now = {
            (1, level.WINGER, 1): cell(2.0),   # PL positive
            (2, level.WINGER, 2): cell(2.0),   # Slovakia positive
            (3, level.WINGER, 1): cell(-2.0),  # PL negative
            (4, level.WINGER, 2): cell(-2.0),  # Slovakia negative
            (5, level.WINGER, 1): cell(0.0),   # anchor mean
        }
        people = {
            1: {"share": 0.8, "club": 0.8, "league_level": (1825 - 1500) / 400.0, "dominance": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
            2: {"share": 0.8, "club": -0.3, "league_level": (1380 - 1500) / 400.0, "dominance": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
            3: {"share": 0.8, "club": 0.8, "league_level": (1825 - 1500) / 400.0, "dominance": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
            4: {"share": 0.8, "club": -0.3, "league_level": (1380 - 1500) / 400.0, "dominance": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
            5: {"share": 0.8, "club": 0.5, "league_level": (1700 - 1500) / 400.0, "dominance": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
        }
        out = level.levels(now, {}, refs, people)
        self.assertGreater(out[1]["blocks"], 0.0)
        self.assertAlmostEqual(out[2]["blocks"], out[1]["blocks"] * tau(1380.0), places=5)
        self.assertLess(out[3]["blocks"], 0.0)
        self.assertAlmostEqual(out[4]["blocks"], out[3]["blocks"], places=5, msg="Negative blocks must never be forgiven in weak leagues")
        # Single-position position-level must equal overall level
        self.assertAlmostEqual(out[2]["positions"][level.WINGER]["level"], out[2]["level"], places=5)

    def test_v11_3_eb_deattenuated_scales_exact_kc_and_block_bound(self):
        self.assertEqual(level.BLOCK_BOUND, 3.0)
        self.assertEqual(level.COMPONENT_Z_BOUND, 4.0)

        # finishing_execution uses exact npxg / (npxg + EXECUTION_ALPHA_XG) as k_c
        exec_spec = ("finishing_execution", "execution", 1, "npxg", 0.25)
        raw, k_c = level._conjugate_component_raw(exec_spec, [6.0, 12.0, 10.2, 1800.0])
        self.assertAlmostEqual(raw, 6.0 / 24.0, places=6)
        self.assertAlmostEqual(k_c, 12.0 / (12.0 + level.EXECUTION_ALPHA_XG), places=6)

        # De-attenuated SD is larger than raw shrunk SD when mean(k_c) < 1
        mixed_comp = {}
        for i in range(20):
            obs = 5.0 + (i - 10) * 0.4
            mixed_comp[i] = {level.CENTRE_FORWARD: {"npxg": [obs, 5.0, 5.0, 600.0]}}  # k_c = 0.5
        scales = level._component_scales(mixed_comp)
        mean_c, sd_c = scales[(level.CENTRE_FORWARD, 0, "npxg")]
        raws = [level._conjugate_component_raw(level.V10_OUTFIELD_BLOCKS["finishing"][0], mixed_comp[i][level.CENTRE_FORWARD]["npxg"])[0] for i in range(20)]
        raw_sd = math.sqrt(sum((v - sum(raws) / len(raws)) ** 2 for v in raws) / (len(raws) - 1))
        self.assertGreater(sd_c, raw_sd * 1.25, "De-attenuated EB SD must correct sqrt(mean_k) shrinkage compression")

    def test_v11_4_multiblock_goalkeeper_and_graceful_fallback(self):
        self.assertEqual(level.KEEPER_BLOCKS, ("shot_stopping", "distribution", "aerial", "depth"))
        self.assertAlmostEqual(sum(level.KEEPER_WEIGHTS.values()), 1.0, places=6)
        self.assertEqual(level.KEEPER_WEIGHTS["shot_stopping"], 0.60)

        refs = {
            "lam": {(p, b): 1000.0 for p in level.OUTFIELD for b in range(level.NB)},
            "sd": {(p, b): 1.0 for p in level.OUTFIELD for b in range(level.NB)},
            "prices": {p: [level.E * w for w in level.announced(p)] for p in level.OUTFIELD},
            "rho": {(near, b): 0.5 for near in (True, False) for b in range(level.NB)},
            "delta": {(near, b): 0.0 for near in (True, False) for b in range(level.NB)},
        }

        def gk_cell():
            c = level.empty_cell()
            c[level.MINUTES] = 1800.0
            c[level.KEEPER_MINUTES] = 1800.0
            c[level.KEEPER_GOALS] = 2.0
            return c

        # Two GKs with identical shot-stopping: GK 1 excels at distribution/aerial/sweeping, GK 2 is below average
        now = {(i, level.GOALKEEPER, 1): gk_cell() for i in range(1, 7)}
        now_comp = {}
        for i in range(1, 7):
            pass_made = 520.0 if i == 1 else (360.0 if i == 2 else 440.0 + (i - 4) * 15.0)
            claims = 30.0 if i == 1 else (6.0 if i == 2 else 15.0 + (i - 4) * 2.0)
            sweeps = 24.0 if i == 1 else (4.0 if i == 2 else 12.0 + (i - 4) * 2.0)
            now_comp[(i, level.GOALKEEPER, 1)] = {
                "keeper_exposure": [2.0, 70.0, 70.0, 1800.0],
                "accurate_passes": [pass_made, 440.0, 560.0, 1800.0],
                "long_balls_accurate": [110.0 if i == 1 else 70.0, 85.0, 180.0, 1800.0],
                "high_claims": [claims, 15.0, 15.0, 1800.0],
                "punches": [10.0 if i == 1 else 4.0, 7.0, 7.0, 1800.0],
                "sweeper_actions": [sweeps, 12.0, 12.0, 1800.0],
            }
        people = {
            i: {"share": 0.9, "club": 0.6, "league_level": 0.6, "dominance": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True}
            for i in range(1, 7)
        }
        out = level.levels(now, {}, refs, people, now_components=now_comp)
        self.assertGreater(out[1]["blocks"], out[2]["blocks"] + 3.0, "Multi-block GK model must separate complete modern keeper from pure shot-stopper")

        # Graceful fallback when NO secondary GK components exist: identical shot-stopping -> identical blocks
        only_shot = {(i, level.GOALKEEPER, 1): {"keeper_exposure": [2.0, 70.0, 70.0, 1800.0]} for i in range(1, 7)}
        out_fb = level.levels(now, {}, refs, people, now_components=only_shot)
        self.assertAlmostEqual(out_fb[1]["blocks"], out_fb[2]["blocks"], places=6)

    def test_aw3_1_zero_minutes_subsidy_league_translation_and_real_match_context(self):
        self.assertEqual(award.AWARD_VERSION, "vega-award-v3")
        self.assertEqual(award.REPLACEMENT_RATE, 0.0)
        self.assertEqual(award.KEEPER_MATCH_GP_CAP, 3.0)
        self.assertEqual(award.AWARD_MATCH_BLOCK_Z_CAP, 10.0)
        self.assertEqual(award.AWARD_MATCH_DEFENCE_Z_CAP, 8.0)

        # Average match (block_elo=0) at neutral env (1500) yields 0.0 VOR (zero free minutes subsidy!)
        self.assertAlmostEqual(
            award.match_vor_value(position=level.FULL_BACK, minutes=90, block_elo=0.0, goals_prevented=None, env_elo=1500.0, stakes=1.0),
            0.0,
            places=6,
        )

        # Positive block_elo in MLS (1520) is translated down vs Premier League (1825); negative block_elo is NOT forgiven
        vor_pl = award.match_vor_value(position=level.WINGER, minutes=90, block_elo=12.0, goals_prevented=None, env_elo=1825.0, stakes=1.0, league_c=(1825 - 1500) / 400.0)
        vor_mls = award.match_vor_value(position=level.WINGER, minutes=90, block_elo=12.0, goals_prevented=None, env_elo=1520.0, stakes=1.0, league_c=(1520 - 1500) / 400.0)
        self.assertGreater(vor_pl, vor_mls * 1.5)

        neg_pl = award.match_vor_value(position=level.WINGER, minutes=90, block_elo=-10.0, goals_prevented=None, env_elo=1500.0, stakes=1.0, league_c=(1825 - 1500) / 400.0)
        neg_svk = award.match_vor_value(position=level.WINGER, minutes=90, block_elo=-10.0, goals_prevented=None, env_elo=1500.0, stakes=1.0, league_c=(1380 - 1500) / 400.0)
        self.assertAlmostEqual(neg_pl, neg_svk, places=6, msg="Negative match block_elo must never be forgiven by weak-league translation")

        # GK single-match glitch cap: +12.0 GP in 90m is clamped to +3.0 GP
        vor_glitch = award.match_vor_value(position=level.GOALKEEPER, minutes=90, block_elo=None, goals_prevented=12.0, env_elo=1700.0, stakes=1.0)
        vor_capped = award.match_vor_value(position=level.GOALKEEPER, minutes=90, block_elo=None, goals_prevented=3.0, env_elo=1700.0, stakes=1.0)
        self.assertAlmostEqual(vor_glitch, vor_capped, places=6)

        # Real match context helper: PSG (2020) in L1 (1682) > Tottenham 17th (1700) in PL (1825) >> Al Sadd (1620) in Qatar (1320)
        psg_l1_env, psg_l1_tc = level._award_match_context(own_elo=2020.0, opponent_elo=1682.0, league_elo=1682.0, is_domestic_league=True, national=False, stakes=1.0)
        psg_ucl_env, psg_ucl_tc = level._award_match_context(own_elo=2020.0, opponent_elo=1980.0, league_elo=1682.0, is_domestic_league=False, national=False, stakes=2.5)
        spurs_pl_env, spurs_pl_tc = level._award_match_context(own_elo=1700.0, opponent_elo=1825.0, league_elo=1825.0, is_domestic_league=True, national=False, stakes=1.0)
        qatar_env, qatar_tc = level._award_match_context(own_elo=1620.0, opponent_elo=1320.0, league_elo=1320.0, is_domestic_league=True, national=False, stakes=1.0)
        self.assertGreater(psg_ucl_env, psg_l1_env)
        self.assertGreater(psg_l1_env, spurs_pl_env, "PSG European champion in Ligue 1 must not receive lower match context than 17th-place Tottenham")
        self.assertGreater(spurs_pl_env, qatar_env)
        self.assertAlmostEqual(level.league_translation(psg_ucl_tc), 1.0, places=3)
        self.assertAlmostEqual(level.league_translation(qatar_tc), 0.35, places=3)

    def test_aw3_2_decisive_knockout_stakes_across_pitchapi_and_opta_decoupled_from_power(self):
        # PitchAPI and Opta UCL finals resolve identically to 3.20x; QF=2.0, SF=2.5, group=1.2
        self.assertAlmostEqual(award.match_stake_for(provider_key="l_0bfbkO", stage="knockout", name="Final"), 3.20, places=4)
        self.assertAlmostEqual(award.match_stake_for(opta_key="UCL", stage="knockout", name="Final"), 3.20, places=4)
        self.assertAlmostEqual(award.match_stake_for(opta_key="UCL", stage="knockout", name="Semi-finals"), 2.50, places=4)
        self.assertAlmostEqual(award.match_stake_for(opta_key="UCL", stage="knockout", name="Quarter-finals"), 2.00, places=4)
        self.assertAlmostEqual(award.match_stake_for(opta_key="UCL", stage="regular", name="League Stage"), 1.20, places=4)

        # World Cup: Final 3.50, SF 2.80, QF 2.20, R16 1.70, group 1.35
        self.assertAlmostEqual(award.match_stake_for(opta_key="World_Cup", stage="knockout", name="Final"), 3.50, places=4)
        self.assertAlmostEqual(award.match_stake_for(cup_key="open-cups:world-cup-history:2026", stage=None, name="Semi-finals"), 2.80, places=4)
        self.assertAlmostEqual(award.match_stake_for(provider_key="l_1XLtP0", stage="knockout", name="Quarter-finals"), 2.20, places=4)

        # Euro / Copa Final 2.70; Europa League Final 1.85; Supercup / friendly / qualifying stay 1.00; Domestic cup Final 1.25
        self.assertAlmostEqual(award.match_stake_for(opta_key="UEFA_Euros", stage="knockout", name="Final"), 2.70, places=4)
        self.assertAlmostEqual(award.match_stake_for(opta_key="UEL", stage="knockout", name="Final"), 1.85, places=4)
        self.assertAlmostEqual(award.match_stake_for(opta_key="UEFA_Super_Cup", stage="knockout", name="Final"), 1.00, places=4)
        self.assertAlmostEqual(award.match_stake_for(opta_key="Intl_Friendlies", stage="regular", name="Friendly"), 1.00, places=4)
        self.assertAlmostEqual(award.match_stake_for(opta_key="UCL", stage="knockout", name="1st Qualifying Round"), 1.00, places=4)
        self.assertAlmostEqual(award.match_stake_for(comp_name="FIFA World Cup Qualification UEFA", db_family="world_cup", stage="regular", name="Group A"), 1.00, places=4)
        self.assertAlmostEqual(award.match_stake_for(kind="cup", stage="knockout", name="Final"), 1.25, places=4)
        self.assertAlmostEqual(award.match_stake_for(kind="cup", stage="knockout", name="Semi-finals"), 1.10, places=4)

        # power.PRESTIGE and power.STAGE remain 100% untouched (Elo decoupled)
        self.assertEqual(power.PRESTIGE["l_0bfbkO"], 1.15)
        self.assertEqual(power.STAGE["final"], 1.15)

    def test_aw3_3_back_to_back_international_bonus_and_v22_preservation(self):
        self.assertAlmostEqual(award.BACK_TO_BACK_BONUS, 0.15, places=6)
        # All locked v2.2 collective constants remain untouched
        self.assertEqual(award.COLLECTIVE_SCALE_C, 1.00)
        self.assertEqual(award.CUP_VALUE, 0.10)
        self.assertEqual(award.LEAGUE_VALUE, 0.50)
        self.assertEqual(award.LEAGUE_SCALE, 240.0)
        self.assertEqual(award.COMPETITION_VALUE["champions_league"], 0.78)
        self.assertEqual(award.COMPETITION_VALUE["world_cup"], 1.00)
        self.assertEqual(award.COMPETITION_VALUE["europa_league"], 0.42)

        # Direct honour_value check: +15% on defended international winner, NEVER on league/cup/finalist
        self.assertAlmostEqual(
            award.honour_value(award.INTERNATIONAL, reached="winner", family="champions_league", back_to_back=True),
            0.78 * 1.15,
            places=6,
        )
        self.assertAlmostEqual(
            award.honour_value(award.INTERNATIONAL, reached="final", family="champions_league", back_to_back=True),
            0.78 * 0.6,
            places=6,
        )
        self.assertAlmostEqual(
            award.honour_value(award.LEAGUE, league_rank=1, factor=1.0, back_to_back=True),
            0.50,
            places=6,
        )
        self.assertAlmostEqual(
            award.honour_value(award.NATIONAL_CUP, reached="winner", factor=1.0, back_to_back=True),
            0.10,
            places=6,
        )

        # evaluate() applies bonus ONLY to the player who won the same family in season N-1 (NOT to a new signing)
        people = {
            1: {"individual": 100.0, "position": level.WINGER, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True},
            2: {"individual": 100.0, "position": level.WINGER, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True},
        }
        honours = [
            {"player": 1, "team": 10, "edition": 100, "kind": award.INTERNATIONAL, "reached": "winner", "league_rank": None, "progress": None, "factor": 1.0, "prestige": 1.234, "family": "champions_league", "share": 1.0, "value": None, "reason": None},
            {"player": 2, "team": 10, "edition": 100, "kind": award.INTERNATIONAL, "reached": "winner", "league_rank": None, "progress": None, "factor": 1.0, "prestige": 1.234, "family": "champions_league", "share": 1.0, "value": None, "reason": None},
        ]
        cards = {1: (0, 900.0), 2: (0, 900.0)}
        rows, _, _ = award.evaluate(people, honours, cards, prev_won={1: frozenset({"champions_league"})})
        self.assertAlmostEqual(rows[1]["collective"], 0.78 * 1.15, places=6)
        self.assertAlmostEqual(rows[2]["collective"], 0.78, places=6)
        self.assertGreater(rows[1]["score"], rows[2]["score"])

    def test_aw3_4_upgrade_safety_and_article4_hover_labels(self):
        # v3 MUST NOT fast-upgrade v2.1 or v2.2 (individual VOR formula changed!)
        self.assertEqual(award.COMPATIBLE_INDIVIDUAL_VERSIONS, frozenset({"vega-award-v3"}))
        for k in ("keeper_match_gp_cap", "match_block_z_cap", "match_defence_z_cap", "league_translation", "award_match_stakes"):
            self.assertIn(k, award._INDIVIDUAL_SETTINGS_KEYS)
            self.assertIn(k, award.settings())
        self.assertEqual(award.settings()["back_to_back_bonus"], 0.15)
        self.assertEqual(award.settings()["level_version"], "score-vega-v11")

        # Article 4 official hover label in fr.js and all 8 locales
        fr_src = (REPO_ROOT / "dashboard" / "frontend" / "src" / "i18n" / "messages" / "fr.js").read_text(encoding="utf-8")
        self.assertIn('"ballonDor.criterionCollective": "Collectif & palmarès"', fr_src)


@unittest.skipUnless(DSN, "VEGA_V2_MODELS_TEST_DSN not set")
class ScoreV11AwardV3PostgresTest(unittest.TestCase):
    """Real PostgreSQL 18 tests for award_match_stakes (PitchAPI + Opta), back-to-back read_prev_won,
    and upgradeable() rejecting v2.2 -> v3 fast reread."""

    @classmethod
    def setUpClass(cls):
        from template_base import fresh

        cls.db = fresh(DSN)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_v11_v3_db_stakes_back_to_back_and_upgrade_guard(self):
        from psycopg.types.json import Jsonb

        x = self.db.execute
        x("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025'), (2025, '2025/2026') ON CONFLICT DO NOTHING")
        x("SELECT core.ensure_season_partitions(2024)")
        x("SELECT core.ensure_season_partitions(2025)")
        x("INSERT INTO core.countries(code, name_fr) VALUES ('FRA', 'France'), ('ENG', 'Angleterre') ON CONFLICT DO NOTHING")

        c_ucl = x("INSERT INTO core.competitions(name, kind) VALUES ('UEFA Champions League Opta', 'international') RETURNING id").fetchone()[0]
        x("INSERT INTO core.provider_ids(entity_type, entity_id, provider, provider_key, is_current) VALUES ('competition', %s, 'opta', 'UCL', true)", (c_ucl,))
        cs_24 = x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2024) RETURNING id", (c_ucl,)).fetchone()[0]
        cs_25 = x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id", (c_ucl,)).fetchone()[0]
        r_24_f = x("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Final', 'knockout') RETURNING id", (cs_24,)).fetchone()[0]
        r_25_sf = x("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Semi-finals', 'knockout') RETURNING id", (cs_25,)).fetchone()[0]
        r_25_f = x("INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'Final', 'knockout') RETURNING id", (cs_25,)).fetchone()[0]

        t_psg = x("INSERT INTO core.teams(name, country_code) VALUES ('PSG Test', 'FRA') RETURNING id").fetchone()[0]
        t_ars = x("INSERT INTO core.teams(name, country_code) VALUES ('Arsenal Test', 'ENG') RETURNING id").fetchone()[0]
        p_vet = x("INSERT INTO core.players(name) VALUES ('Vitinha Test') RETURNING id").fetchone()[0]
        p_new = x("INSERT INTO core.players(name) VALUES ('New Signing Test') RETURNING id").fetchone()[0]

        m_sf = x("INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, '2026-05-05', 'finished', %s, %s, 2, 1, 'opta') RETURNING id", (cs_25, r_25_sf, t_psg, t_ars)).fetchone()[0]
        m_f = x("INSERT INTO core.matches(competition_season_id, season_id, round_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES (%s, 2025, %s, '2026-05-30', 'finished', %s, %s, 3, 1, 'opta') RETURNING id", (cs_25, r_25_f, t_psg, t_ars)).fetchone()[0]
        x("INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 90), (2025, %s, %s, %s, 90), (2025, %s, %s, %s, 90), (2025, %s, %s, %s, 90)", (m_sf, t_psg, p_vet, m_sf, t_psg, p_new, m_f, t_psg, p_vet, m_f, t_psg, p_new))

        # 1. award_match_stakes resolves Opta-only UCL SF (2.50) and Final (3.20) even when PitchAPI key absent
        aw_stakes = award.award_match_stakes(self.db, [2025, 2026])
        self.assertAlmostEqual(aw_stakes[m_sf], 2.50, places=4)
        self.assertAlmostEqual(aw_stakes[m_f], 3.20, places=4)
        # power.match_stakes remains untouched (does not return 3.20)
        self.assertNotAlmostEqual(power.match_stakes(self.db, [2025, 2026]).get(m_f, 1.0), 3.20, places=2)

        # 2. Seed 2024 published award honour where p_vet won UCL (p_new did not) -> 2025 read_inputs detects prev_won
        lr24 = x("INSERT INTO agg.level_runs(season_id, version, status, players, settings) VALUES (2024, 'score-vega-v10.1', 'published', 1, '{}'::jsonb) RETURNING id").fetchone()[0]
        x("INSERT INTO agg.power_runs(season_id, kind, status, method_version, players) VALUES (2024, 'players', 'published', %s, 1)", (power.METHOD_VERSION,))
        ar24 = x("INSERT INTO agg.award_runs(season_id, version, status, level_run_id, reference_season, players, settings) VALUES (2024, 'vega-award-v2.2', 'published', %s, 2024, 1, %s) RETURNING id", (lr24, Jsonb(award.settings()))).fetchone()[0]
        x("INSERT INTO agg.player_award_honours(season_id, player_id, team_id, competition_season_id, kind, reached, factor, prestige, share, value, family, run_id) VALUES (2024, %s, %s, %s, 'international', 'winner', 1.0, 1.234, 0.9, 0.702, 'champions_league', %s)", (p_vet, t_psg, cs_24, ar24))

        inputs25 = award.read_inputs(self.db, 2025)
        self.assertIn("champions_league", inputs25["prev_won"].get(p_vet, set()))
        self.assertNotIn("champions_league", inputs25["prev_won"].get(p_new, set()))

        people25 = {
            p_vet: {"individual": 100.0, "position": level.CENTRAL_MIDFIELDER, "team": t_psg, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True},
            p_new: {"individual": 100.0, "position": level.CENTRAL_MIDFIELDER, "team": t_psg, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True},
        }
        rows25, _, _ = award.compute(people25, inputs25, None)
        self.assertAlmostEqual(rows25[p_vet]["collective"], 0.78 * 1.15, places=4)
        self.assertAlmostEqual(rows25[p_new]["collective"], 0.78, places=4)

        # 3. upgradeable() and reread() MUST reject v2.2 -> v3 fast upgrade (forces full v11/v3 recompute)
        self.assertEqual(award.upgradeable(self.db), [])
        self.assertEqual(award.reread(self.db, 2024), 0)


if __name__ == "__main__":
    unittest.main()
