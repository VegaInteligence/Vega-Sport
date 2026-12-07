"""Strict TDD tests for Score Vega v11 & Award v3 (delta on v10.1 / v2.1).

Written BEFORE implementation against docs/FAILURE_MODES_SCORE_V11_AND_AWARD_V3.md.
"""

from math import exp, isfinite
from pathlib import Path
import random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vega import award, level  # noqa: E402

CF, AM, WG, WM = level.CENTRE_FORWARD, level.ATTACKING_MIDFIELDER, level.WINGER, level.WIDE_MIDFIELDER
CM, DM, FB, CB, GK = level.CENTRAL_MIDFIELDER, level.DEFENSIVE_MIDFIELDER, level.FULL_BACK, level.CENTRE_BACK, level.GOALKEEPER
NB = level.NB


def _refs(lam=1000.0, sd=1.0, rho=0.75):
    return {
        "lam": {(p, b): lam for p in level.OUTFIELD for b in range(NB)},
        "sd": {(p, b): sd for p in level.OUTFIELD for b in range(NB)},
        "rho": {(a, b): rho for a in (True, False) for b in range(NB)},
        "delta": {(a, b): 0.0 for a in (True, False) for b in range(NB)},
        "prices": {p: [level.E * w for w in level.announced(p)] for p in level.OUTFIELD},
    }


def _outfield_cell(minutes, sums=None):
    c = level.empty_cell()
    c[level.MINUTES] = float(minutes)
    for b in range(NB):
        c[level.BLOCK_MINUTES + b] = float(minutes)
        c[level.BLOCK_SUMS + b] = float((sums or [0.0] * NB)[b])
    return c


def _gk_cell(minutes, covered, prevented=0.0):
    c = level.empty_cell()
    c[level.MINUTES] = float(minutes)
    c[level.KEEPER_MINUTES] = float(covered)
    c[level.KEEPER_GOALS] = float(prevented)
    return c


def _person(share=0.8, *, league_elo=1700.0, club_elo=1700.0, team=1, universe="men", reference=True):
    lg_c = (league_elo - level.R_REF) / 400.0
    club_c = (club_elo - level.R_REF) / 400.0
    dom_c = (club_elo - league_elo) / 400.0
    return {
        "share": share,
        "share_known": True,
        "club": club_c,
        "league_level": lg_c,
        "dominance": dom_c,
        "team": team,
        "universe": universe,
        "reference": reference,
        "eligible": True,
        "linked": True,
    }


class ScoreVegaV11DeltaTests(unittest.TestCase):
    def test_v11_1_league_gated_domestic_dominance_preserving_uniform_psi(self):
        self.assertEqual(level.LEVEL_VERSION, "score-vega-v11")
        # Preserve PR #434 uniform PSI = 10.0 across all 9 positions and Top-5 ceiling 0.85.
        self.assertEqual(len(set(level.PSI_BY_POSITION.values())), 1)
        self.assertAlmostEqual(level.PSI, 10.0)
        self.assertAlmostEqual(level.DOM_CLUB_WEIGHT, 0.85)
        self.assertTrue(hasattr(level, "dom_club_weight"))
        self.assertAlmostEqual(level.dom_club_weight(-0.75), 0.25, places=6)
        self.assertAlmostEqual(level.dom_club_weight(0.50), 0.85, places=6)

        def cp(pos, league_elo, club_elo):
            return level.club_prior(pos, (league_elo - level.R_REF) / 400.0, (club_elo - league_elo) / 400.0)

        # Weak-league giants (Red Star Serbia, Al Sadd Qatar) MUST lose flat-0.85 inflation!
        red_star = cp(AM, 1200.0, 1650.0)
        al_sadd = cp(WG, 1320.0, 1620.0)
        mid_pl = cp(AM, 1750.0, 1650.0)
        self.assertLess(red_star, -3.5, f"Red Star club prior still inflated: {red_star:.2f}")
        self.assertLess(al_sadd, -1.5, f"Al Sadd Qatar club prior still inflated: {al_sadd:.2f}")
        self.assertGreater(mid_pl - red_star, 7.5, "Mid-table PL must sit far above Red Star at equal club Elo")

        # Top-5 elite clubs keep full 0.85 dominance credit (preserving PR #434 RC-3 exactly).
        real_cf = cp(CF, 1740.0, 1950.0)
        bmth_gk = cp(GK, 1820.0, 1710.0)
        barca_am = cp(AM, 1705.0, 2014.0)
        self.assertGreater(real_cf, bmth_gk + 3.5)
        self.assertGreater(barca_am, 11.0)

        # Continuity at dom_c == 0 and monotonicity in own_elo.
        self.assertAlmostEqual(level.club_prior(CM, 0.5, -1e-9), level.club_prior(CM, 0.5, 1e-9), places=5)
        self.assertGreater(cp(CF, 1700.0, 1800.0), cp(CF, 1700.0, 1700.0))
        self.assertGreater(cp(CF, 1700.0, 1700.0), cp(CF, 1700.0, 1600.0))

    def test_v11_2_asymmetric_league_translation_on_positive_blocks(self):
        self.assertTrue(hasattr(level, "league_translation"))
        self.assertAlmostEqual(level.league_translation((1300.0 - level.R_REF) / 400.0), 0.55, places=6)
        self.assertAlmostEqual(level.league_translation((1824.0 - level.R_REF) / 400.0), 1.00, places=6)

        sums_pos = [2.0 * 1800.0 / 90.0] * NB
        sums_neg = [-2.0 * 1800.0 / 90.0] * NB
        now = {
            (1, CF, 1): _outfield_cell(1800, sums_pos),
            (2, CF, 2): _outfield_cell(1800, sums_neg),
            (3, CF, 3): _outfield_cell(1800, sums_pos),
            (4, CF, 4): _outfield_cell(1800, sums_neg),
            (5, CF, 5): _outfield_cell(1800, sums_pos),
            (6, CF, 6): _outfield_cell(1800, sums_neg),
        }
        people = {
            1: _person(share=0.8, league_elo=1824.0, club_elo=1824.0, team=1),  # PL +
            2: _person(share=0.8, league_elo=1824.0, club_elo=1824.0, team=2),  # PL -
            3: _person(share=0.8, league_elo=1531.0, club_elo=1531.0, team=3),  # Serie B +
            4: _person(share=0.8, league_elo=1531.0, club_elo=1531.0, team=4),  # Serie B -
            5: _person(share=0.8, league_elo=1300.0, club_elo=1300.0, team=5),  # Weak +
            6: _person(share=0.8, league_elo=1300.0, club_elo=1300.0, team=6),  # Weak -
        }
        out = level.levels(now, {}, _refs(lam=0.0), people)
        self.assertGreater(out[1]["blocks"], out[3]["blocks"])
        self.assertGreater(out[3]["blocks"], out[5]["blocks"])
        self.assertAlmostEqual(out[5]["blocks"] / out[1]["blocks"], 0.55, places=4)
        # Negative blocks are NEVER forgiven in weaker leagues.
        self.assertAlmostEqual(out[2]["blocks"], out[4]["blocks"], places=6)
        self.assertAlmostEqual(out[2]["blocks"], out[6]["blocks"], places=6)
        for r in out.values():
            self.assertAlmostEqual(r["own"], r["blocks"] + r["starts"], places=9)
            self.assertAlmostEqual(r["level"], r["blocks"] + r["starts"] + r["club"], places=9)

    def test_v11_3_deattenuated_component_scales_exact_k_and_multi_position_stability(self):
        self.assertEqual(level.BLOCK_BOUND, 3.0)
        self.assertEqual(level.DEFENCE_BOUND, 2.0)

        # Exact k_c for finishing_execution must be npxg / (npxg + EXECUTION_ALPHA_XG), NOT mins/(mins+3500).
        spec_exec = next(s for s in level.V10_OUTFIELD_BLOCKS["finishing"] if s[0] == "finishing_execution")
        raw_exec, k_exec = level._conjugate_component_raw(spec_exec, [1.5, 3.0, 2.55, 2700.0])
        self.assertAlmostEqual(k_exec, 3.0 / (3.0 + level.EXECUTION_ALPHA_XG), places=9)
        self.assertAlmostEqual(raw_exec, 1.5 / (3.0 + level.EXECUTION_ALPHA_XG), places=9)

        # Cohort with 70% low-minute subs (180 min) + 30% regular starters (2250 min).
        rng = random.Random(101)
        mixed_comp = {}
        pid = 1
        for pos, offset in ((CM, 0.0), (DM, -0.25), (CF, -0.35), (AM, +0.35)):
            for i in range(100):
                mins = 2250.0 if i < 30 else 180.0
                true_theta = offset + rng.gauss(0.0, 0.35)
                exp_xa = 0.25 * (mins / 90.0)
                obs_xa = max(0.0, exp_xa * exp(true_theta))
                mixed_comp[pid] = {
                    pos: {
                        "xa": [obs_xa, exp_xa, exp_xa, mins],
                        "assists": [obs_xa * 0.8, exp_xa * 0.8, exp_xa * 0.8, mins],
                        "chances_created": [obs_xa * 4.0, exp_xa * 4.0, exp_xa * 4.0, mins],
                        "big_chances_created": [obs_xa * 1.2, exp_xa * 1.2, exp_xa * 1.2, mins],
                    }
                }
                pid += 1

        # Multi-position CM+DM player (Cásseres archetype) at +1.5 SD true rate in both roles.
        casseres_id = 9999
        mixed_comp[casseres_id] = {}
        for pos, offset, mins in ((CM, 0.0, 1000.0), (DM, -0.25, 600.0)):
            true_theta = offset + 1.5 * 0.35
            exp_xa = 0.25 * (mins / 90.0)
            obs_xa = exp_xa * exp(true_theta)
            mixed_comp[casseres_id][pos] = {
                "xa": [obs_xa, exp_xa, exp_xa, mins],
                "assists": [obs_xa * 0.8, exp_xa * 0.8, exp_xa * 0.8, mins],
                "chances_created": [obs_xa * 4.0, exp_xa * 4.0, exp_xa * 4.0, mins],
                "big_chances_created": [obs_xa * 1.2, exp_xa * 1.2, exp_xa * 1.2, mins],
            }

        scales = level._component_scales(mixed_comp)
        starters_only = {
            p: {pos: cmap for pos, cmap in by_pos.items() if cmap["xa"][3] >= level.ACQUIRED_MINUTES}
            for p, by_pos in mixed_comp.items()
            if p != casseres_id
        }
        starters_only = {p: bp for p, bp in starters_only.items() if bp}
        scales_starters = level._component_scales(starters_only)

        # Exact sub-invariance & de-attenuation (SD must NOT be compressed by k_c < 1).
        self.assertAlmostEqual(scales[(CF, 1, "xa")][1], scales_starters[(CF, 1, "xa")][1], places=9)
        self.assertGreater(scales[(CM, 1, "xa")][1], 0.28)
        self.assertGreater(scales[(AM, 1, "xa")][1], 0.28)

        # Multi-position CM+DM shrinkage stays strictly bounded below +1.85 SD (no un-shrinkage explosion).
        refs = _refs(rho=0.85)
        mine = {CM: [1000.0, 1000.0, _outfield_cell(1000.0)], DM: [600.0, 600.0, _outfield_cell(600.0)]}
        talents = level._talents(mine, CM, [CM, DM], refs, comp_mine=mixed_comp[casseres_id], comp_scales=scales)
        self.assertGreater(talents[1][CM], 0.5)
        self.assertLess(talents[1][CM], 1.85)
        self.assertLess(talents[1][DM], 1.85)

    def test_v11_4_multidimensional_goalkeeper_with_xgot_bias_and_secondary_blocks(self):
        # level.read() must accumulate GK secondary blocks (distribution, aerial, depth) alongside PR #434 keeper_exposure.
        rows = []
        for mid in range(1, 35):
            for gk_id, team_id, gp, saves, gc, acc_p, tot_p, lb_a, lb_t, hc, pu, sw in (
                (101, 1, 0.25, 3, 1, 30, 32, 10, 12, 3, 1, 2),  # complete elite GK (shot-stopping + distribution + aerial + sweeping)
                (102, 2, 0.25, 3, 1, 16, 32, 3, 12, 0, 0, 0),   # 1D shot-stopper with poor distribution/aerial/sweeping
                (103, 3, -0.10, 3, 2, 22, 32, 6, 12, 1, 1, 1),  # average GK
            ):
                rows.append({
                    "match_id": mid * 10 + team_id,
                    "player_id": gk_id,
                    "team_id": team_id,
                    "role": GK,
                    "position_id": 11,
                    "is_starter": True,
                    "minutes_played": 90.0,
                    "national": False,
                    "competition_id": 1,
                    "competition_season_id": 10,
                    "own_elo": 1800.0,
                    "opponent_elo": 1800.0,
                    "delta": 0.0,
                    "goals_prevented": gp,
                    "saves": saves,
                    "goals_conceded": gc,
                    "accurate_passes": acc_p,
                    "accurate_passes_total": tot_p,
                    "long_balls_accurate": lb_a,
                    "long_balls_total": lb_t,
                    "high_claims": hc,
                    "punches": pu,
                    "sweeper_actions": sw,
                })
        reading = level.read(rows, league_elos={1: 1800.0})
        self.assertIn((101, GK, 1), reading["components"])
        gk1_comp = reading["components"][(101, GK, 1)]
        self.assertIn("keeper_exposure", gk1_comp)
        self.assertIn("accurate_passes", gk1_comp)
        self.assertIn("long_balls_accurate", gk1_comp)
        self.assertIn("high_claims", gk1_comp)
        self.assertIn("sweeper_actions", gk1_comp)

        scored = {pid: {"universe": "men", "eligible": True, "linked": True} for pid in (101, 102, 103)}
        out, _ = level.season(reading, {}, None, scored)
        # Complete GK (101) with identical shot-stopping MUST decisively outrank 1D shot-stopper (102)!
        self.assertGreater(out[101]["blocks"], out[102]["blocks"] + 3.0)
        self.assertEqual(out[101]["positions"][GK]["talents"], [None] * NB)


class AwardV3DeltaTests(unittest.TestCase):
    def test_aw3_1_award_v3_league_translation_club_env_and_live_pathology_fix(self):
        self.assertEqual(award.AWARD_VERSION, "vega-award-v3")
        self.assertTrue(hasattr(award, "KEEPER_MATCH_GP_CAP"))

        # Single-match GK glitch (+6.0 GP in 90 min) must be capped at KEEPER_MATCH_GP_CAP.
        capped = award.match_vor_value(
            position=GK, minutes=90.0, block_elo=None, goals_prevented=award.KEEPER_MATCH_GP_CAP,
            env_elo=1800.0, stakes=1.0,
        )
        glitched = award.match_vor_value(
            position=GK, minutes=90.0, block_elo=None, goals_prevented=6.0,
            env_elo=1800.0, stakes=1.0,
        )
        self.assertAlmostEqual(glitched, capped, places=6)

        # Positive match value translates strictly by league_c: PL > Austria > Slovakia > Qatar.
        v_pl = award.match_vor_value(position=WG, minutes=90.0, block_elo=20.0, goals_prevented=None, env_elo=1824.0, stakes=1.0, league_c=(1824.0 - 1500.0) / 400.0)
        v_sk = award.match_vor_value(position=WG, minutes=90.0, block_elo=20.0, goals_prevented=None, env_elo=1400.0, stakes=1.0, league_c=(1380.0 - 1500.0) / 400.0)
        v_qa = award.match_vor_value(position=WG, minutes=90.0, block_elo=20.0, goals_prevented=None, env_elo=1395.0, stakes=1.0, league_c=(1320.0 - 1500.0) / 400.0)
        self.assertGreater(v_pl, v_sk + 12.0)
        self.assertGreater(v_sk, v_qa)

        # level.read() must populate league-gated club env_elo AND league_c on award_matches!
        rows = [
            {
                "match_id": mid, "player_id": 1 if mid == 1 else (10 + mid), "team_id": 1 if mid == 1 else 2,
                "role": "goalkeeper", "position_id": 11,
                "is_starter": True, "minutes_played": 90.0, "national": False, "competition_id": 1,
                "competition_season_id": 1, "own_elo": 2014.0 if mid == 1 else 1705.0,
                "opponent_elo": 1705.0, "delta": -0.77 if mid == 1 else 0.0,
                "goals_prevented": 0.2, "saves": 3, "goals_conceded": 1,
            }
            for mid in range(1, 5)
        ]
        reading = level.read(rows, league_elos={1: 1705.0}, stakes={})
        am_rows = [m for m in reading["award_matches"] if m["player_id"] == 1]
        self.assertEqual(len(am_rows), 1)
        # Barça (own=2014, LaLiga=1705) must get env_elo > 1940 (NOT raw league 1705!)
        self.assertGreater(am_rows[0]["env_elo"], 1940.0)
        self.assertAlmostEqual(am_rows[0]["league_c"], (1705.0 - 1500.0) / 400.0, places=6)

        # E2E reproduction of the LIVE 2026/2027 Award v2.1 Top 10 pathology:
        # Elite Top-5/UCL stars (16-20 matches) vs hot lower-league leaders (18-22 matches in Slovakia/Qatar/Poland/Austria/Netherlands/Belgium).
        def season_vor(pos, n_matches, block_per_match, lg_elo, cl_elo, ucl_matches=0):
            lg_c = (lg_elo - level.R_REF) / 400.0
            dom_c = (cl_elo - lg_elo) / 400.0
            w_dom = level.dom_club_weight(lg_c) if dom_c >= 0.0 else level.DOM_WEIGHT_MAX
            env_elo = level.R_REF + 400.0 * (lg_c + w_dom * dom_c)
            total = 0.0
            for m in range(n_matches):
                st = 1.15 if m < ucl_matches else 1.0
                total += award.match_vor_value(
                    position=pos, minutes=90.0, block_elo=block_per_match, goals_prevented=None,
                    env_elo=env_elo, stakes=st, league_c=lg_c,
                )
            return total

        candidates = [
            # Top-5 elite stars
            (1, "Yamal (Barça)", AM, season_vor(AM, 18, 22.0, 1705.0, 2014.0, 5), 0.12),
            (2, "Mbappé (Real)", CF, season_vor(CF, 19, 17.5, 1705.0, 1962.0, 5), 0.06),
            (3, "Kane (Bayern)", CF, season_vor(CF, 18, 18.0, 1711.0, 1999.0, 5), 0.08),
            (4, "Raphinha (Barça)", CF, season_vor(CF, 17, 18.5, 1705.0, 2014.0, 5), 0.12),
            (5, "Rice (Arsenal)", DM, season_vor(DM, 19, 15.5, 1824.0, 2030.0, 5), 0.08),
            (6, "Olise (Bayern)", AM, season_vor(AM, 18, 17.0, 1711.0, 1999.0, 5), 0.08),
            (7, "Dembélé (PSG)", CF, season_vor(CF, 17, 17.5, 1683.0, 1981.0, 5), 0.10),
            # Live Award v2.1 weak-league false positives (higher raw match count & high raw within-league block_elo!)
            (21, "Ammar Ramadan (Slovakia)", WG, season_vor(WG, 17, 23.0, 1380.0, 1440.0, 0), 0.07),
            (22, "Akram Afif (Qatar)", WG, season_vor(WG, 17, 22.5, 1320.0, 1580.0, 0), 0.01),
            (23, "Alemão (LASK Austria)", CB, season_vor(CB, 20, 17.0, 1490.0, 1540.0, 0), 0.02),
            (24, "Joel Pereira (Lech Poland)", FB, season_vor(FB, 21, 16.0, 1480.0, 1570.0, 0), 0.09),
            (25, "B. van Rooij (Twente NL)", FB, season_vor(FB, 20, 17.5, 1560.0, 1620.0, 0), 0.03),
            (26, "M. Sylla (Union SG BEL)", CB, season_vor(CB, 18, 19.5, 1575.0, 1710.0, 4), 0.07),
        ]
        # Background reference pool
        people = {}
        for i in range(100, 140):
            people[i] = {
                "individual": season_vor(CM, 16, 2.0 + 0.1 * (i - 120), 1650.0, 1650.0),
                "collective": 0.0,
                "fair_play": -0.20,
                "fair_play_minutes": 1440.0,
                "position": CM,
                "universe": "men",
                "reference": True,
                "eligible": True,
                "linked": True,
                "top_division": True,
                "measured": True,
            }
        for pid, _, pos, ind, col in candidates:
            people[pid] = {
                "individual": ind,
                "collective": col,
                "fair_play": -0.18,
                "fair_play_minutes": 1500.0,
                "position": pos,
                "universe": "men",
                "reference": True,
                "eligible": True,
                "linked": True,
                "top_division": True,
                "measured": True,
            }
        rows_aw, _ = award.combine(people)
        self.assertTrue(all(isfinite(r["score"]) and 0.0 <= r["score"] <= 100.0 for r in rows_aw.values()))
        # EVERY Top-5 superstar (1..7) must rank strictly ahead of Slovakia (21), Qatar (22), Austria (23), Poland (24), and Twente (25)!
        for elite_id in range(1, 8):
            for weak_id in (21, 22, 23, 24, 25):
                self.assertGreater(
                    rows_aw[elite_id]["score"],
                    rows_aw[weak_id]["score"],
                    f"Elite {elite_id} ({rows_aw[elite_id]['score']:.1f}) must beat weak-league {weak_id} ({rows_aw[weak_id]['score']:.1f})",
                )
        # And Yamal, Mbappé, Kane, Raphinha must also beat Union SG (26)!
        for top_id in (1, 2, 3, 4):
            self.assertGreater(rows_aw[top_id]["score"], rows_aw[26]["score"])


if __name__ == "__main__":
    unittest.main()
