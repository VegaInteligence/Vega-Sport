"""Strict TDD tests for Power Ranking Next:
- Club Power Ranking v9 (`power-ranking-v9` in backend/vega/power.py)
- Player Score Vega v12 (`score-vega-v12` in backend/vega/level.py)
- Ballon d'Or v4 (`vega-award-v4` in backend/vega/award.py)

Written BEFORE implementation against docs/FAILURE_MODES_POWER_RANKING_V9_V12_V4.md.
"""

from datetime import date, datetime, timedelta, timezone
from math import exp, isfinite, sqrt
from pathlib import Path
import random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vega import award, level, power  # noqa: E402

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


def _match_tuple(mid, season, day, home, away, hs, as_, *, neutral=False, comp=1, comp_source=False, intl=False, cup_key=None, non_league=False, comp_name="Premier League"):
    dt = datetime(day.year, day.month, day.day, 15, 0, tzinfo=timezone.utc)
    return (mid, season, dt, home, away, hs, as_, neutral, day, comp, comp_source, intl, cup_key, non_league, comp_name)


class ClubPowerV9Tests(unittest.TestCase):
    def test_pr9_1_hybrid_result_margin_xg_is_symmetric_zero_sum_and_discriminates_luck(self):
        self.assertEqual(power.METHOD_VERSION, "power-ranking-v9")
        self.assertTrue(hasattr(power, "club_xg_score"))
        self.assertTrue(hasattr(power, "club_performance"))
        self.assertTrue(hasattr(power, "club_margin_factor"))

        # xG score symmetry and 0-0 safety (no ZeroDivisionError / NaN).
        self.assertAlmostEqual(power.club_xg_score(0.0, 0.0), 0.5, places=9)
        self.assertAlmostEqual(power.club_xg_score(2.4, 0.6) + power.club_xg_score(0.6, 2.4), 1.0, places=9)
        self.assertGreater(power.club_xg_score(2.4, 0.6), 0.75)

        # Performance symmetry & missing-xG fallback.
        p_lucky_h, p_lucky_a = power.club_performance(1, 0, 0.3, 2.4)
        p_dom_h, p_dom_a = power.club_performance(1, 0, 2.4, 0.3)
        self.assertAlmostEqual(p_lucky_h + p_lucky_a, 1.0, places=9)
        self.assertAlmostEqual(p_dom_h + p_dom_a, 1.0, places=9)
        self.assertGreater(p_dom_h, p_lucky_h + 0.15)
        self.assertEqual(power.club_performance(2, 0, None, None), (1.0, 0.0))
        self.assertEqual(power.club_performance(1, 1, None, 1.5), (0.5, 0.5))

        # Dampened margin factor + autocorrelation guard against heavy favorites farming minnows.
        self.assertAlmostEqual(power.club_margin_factor(0), 1.0, places=9)
        self.assertAlmostEqual(power.club_margin_factor(1), 1.0, places=9)
        self.assertGreater(power.club_margin_factor(3), power.club_margin_factor(2))
        self.assertGreater(power.club_margin_factor(2), 1.0)
        self.assertLessEqual(power.club_margin_factor(12), 1.75)
        # Heavy favorite (+400 Elo) winning 4-0 gets dampened margin credit vs level matchup winning 4-0.
        self.assertLess(power.club_margin_factor(4, winner_elo_gap=400.0), power.club_margin_factor(4, winner_elo_gap=0.0))

        # Hybrid elo_updates: strictly zero-sum, keeps discrete result column, rewards dominant xG & margin.
        d0 = date(2026, 9, 1)
        m_dom = _match_tuple(1, 2026, d0, "Dom", "Opp1", 3, 0, neutral=True)
        m_lucky = _match_tuple(2, 2026, d0, "Lucky", "Opp2", 1, 0, neutral=True)
        rows = list(power.elo_updates(
            [m_dom, m_lucky],
            hybrid=True,
            xg={1: (2.9, 0.3), 2: (0.25, 2.3)},
        ))
        dom_h, dom_a, luck_h, luck_a = rows
        # Zero-sum preserved on both matches.
        self.assertAlmostEqual(dom_h[5] + dom_a[5], 3000.0, places=9)
        self.assertAlmostEqual(luck_h[5] + luck_a[5], 3000.0, places=9)
        # Discrete result column preserved for agg.team_power wins/draws/losses SQL!
        self.assertEqual((dom_h[7], dom_a[7], luck_h[7], luck_a[7]), (1.0, 0.0, 1.0, 0.0))
        # Dominant 3-0 (2.9 vs 0.3 xG) gains far more Elo than lucky 1-0 (0.25 vs 2.3 xG)!
        self.assertGreater(dom_h[5] - dom_h[4], (luck_h[5] - luck_h[4]) + 8.0)

    def test_pr9_2_inter_season_regression_prevents_stale_multi_year_inflation(self):
        self.assertGreater(power.SEASON_REGRESSION, 0.15)
        self.assertLess(power.SEASON_REGRESSION, 0.40)

        # Club A runs hot in 2024 against B (finishes well above its league anchor 1600),
        # then opens 2025: its opening Elo in 2025 MUST regress toward its league anchor 1600!
        matches = []
        d = date(2024, 8, 15)
        for i in range(1, 15):
            matches.append(_match_tuple(i, 2024, d + timedelta(days=7 * i), "A", "B", 3, 0, neutral=True))
        matches.append(_match_tuple(100, 2025, date(2025, 8, 15), "A", "B", 1, 1, neutral=True))

        seeds = {1: 1600.0}
        leagues = {"A": 1, "B": 1}
        rows_no_reg = list(power.elo_updates(matches, seeds=seeds, leagues=leagues, hybrid=True, season_regression=0.0))
        rows_reg = list(power.elo_updates(matches, seeds=seeds, leagues=leagues, hybrid=True, season_regression=power.SEASON_REGRESSION))

        # End of 2024 is identical (no mid-season regression!).
        end_2024_no = [r for r in rows_no_reg if r[0] == 14 and r[1] == "A"][0][5]
        end_2024_reg = [r for r in rows_reg if r[0] == 14 and r[1] == "A"][0][5]
        self.assertAlmostEqual(end_2024_no, end_2024_reg, places=9)

        # Opening of 2025 regresses exactly by SEASON_REGRESSION toward league anchor 1600.
        open_2025_a = [r for r in rows_reg if r[0] == 100 and r[1] == "A"][0][4]
        expected_open_a = (1.0 - power.SEASON_REGRESSION) * end_2024_reg + power.SEASON_REGRESSION * 1600.0
        self.assertAlmostEqual(open_2025_a, expected_open_a, places=6)
        self.assertLess(open_2025_a, end_2024_reg - 15.0)
        # League mean stays anchored at 1600 across seasons!
        open_2025_b = [r for r in rows_reg if r[0] == 100 and r[1] == "B"][0][4]
        self.assertAlmostEqual(0.5 * (open_2025_a + open_2025_b), 1600.0, places=6)

    def test_pr9_3_club_attack_defence_form_and_30d_trend(self):
        self.assertTrue(hasattr(power, "club_attack_defence_form"))
        matches = []
        xg = {}
        d0 = date(2026, 8, 15)
        # 4 clubs: Attacker scores tons & concedes tons; Fortress wins 1-0 with tiny xGA;
        # Balanced is average; Weak loses most.
        specs = [
            ("Attacker", "Balanced", 4, 3, 3.2, 2.4),
            ("Fortress", "Balanced", 1, 0, 1.3, 0.3),
            ("Attacker", "Weak", 5, 2, 3.8, 1.8),
            ("Fortress", "Weak", 2, 0, 1.8, 0.2),
            ("Balanced", "Weak", 2, 1, 1.6, 0.8),
            ("Fortress", "Attacker", 1, 1, 1.0, 1.2),
        ]
        mid = 1
        for rep in range(4):
            for h, a, hs, as_, hxg, axg in specs:
                day = d0 + timedelta(days=mid * 4)
                matches.append(_match_tuple(mid, 2026, day, h, a, hs, as_, neutral=True))
                xg[mid] = (hxg, axg)
                mid += 1
        elo_rows = list(power.elo_updates(matches, hybrid=True, xg=xg))
        adf = power.club_attack_defence_form(matches, xg=xg, elo_rows=elo_rows)
        for team in ("Attacker", "Fortress", "Balanced", "Weak"):
            self.assertIn(team, adf)
            for k in ("attack", "defence", "attack_elo", "defence_elo", "form_xg_diff", "form_points", "form_wdl", "elo_delta_30d"):
                self.assertIn(k, adf[team])
            self.assertTrue(isfinite(adf[team]["attack"]) and isfinite(adf[team]["defence"]))
        # Attacker has the best attack; Fortress has the best defence (higher defence = stronger!).
        self.assertGreater(adf["Attacker"]["attack"], adf["Fortress"]["attack"])
        self.assertGreater(adf["Attacker"]["attack"], adf["Weak"]["attack"])
        self.assertGreater(adf["Fortress"]["defence"], adf["Attacker"]["defence"])
        self.assertGreater(adf["Fortress"]["defence"], adf["Weak"]["defence"])
        self.assertEqual(len(adf["Fortress"]["form_wdl"]), 5)
        self.assertGreater(adf["Fortress"]["form_xg_diff"], adf["Weak"]["form_xg_diff"])
        # Works seamlessly even when xG is completely absent (goals fallback).
        adf_no_xg = power.club_attack_defence_form(matches, xg=None, elo_rows=elo_rows)
        self.assertGreater(adf_no_xg["Attacker"]["attack"], adf_no_xg["Weak"]["attack"])
        self.assertGreater(adf_no_xg["Fortress"]["defence"], adf_no_xg["Attacker"]["defence"])

    def test_pr9_4_domestic_cups_never_leak_into_league_rankings(self):
        self.assertTrue(hasattr(power, "is_non_league_competition"))
        # Misclassified PitchAPI cups (kind='league' or None, country_code=None) MUST be excluded!
        for kind, name, country in (
            ("cup", "FA Cup", "ENG"),
            ("international", "UEFA Champions League", "INT"),
            ("league", "Taca da Liga", None),
            (None, "Taça da Liga", "POR"),
            ("league", "Coppa Italia", None),
            ("league", "Coupe de France", "FRA"),
            ("league", "DFB-Pokal", "GER"),
            ("league", "Copa del Rey", "ESP"),
            ("league", "KNVB Beker", "NED"),
            ("league", "EFL Cup", "ENG"),
            ("league", "Supercoppa Italiana", "ITA"),
        ):
            self.assertTrue(power.is_non_league_competition(kind, name, country), (kind, name, country))

        # Genuine domestic leagues MUST NEVER be excluded!
        for kind, name, country in (
            ("league", "Premier League", "ENG"),
            ("league", "LaLiga", "ESP"),
            ("league", "Serie A", "ITA"),
            ("league", "Bundesliga", "GER"),
            ("league", "Ligue 1", "FRA"),
            ("league", "Super League", "SUI"),
            ("league", "Süper Lig", "TUR"),
            ("league", "Liga Portugal", "POR"),
            ("league", "Eredivisie", "NED"),
            ("league", "Championship", "ENG"),
            ("league", "Jupiler Pro League", "BEL"),
        ):
            self.assertFalse(power.is_non_league_competition(kind, name, country), (kind, name, country))

        # End-to-end check on home_leagues & league_seasons: Taca da Liga / Coppa Italia rows NEVER create a league!
        d0 = date(2026, 9, 1)
        rows = [
            _match_tuple(1, 2026, d0, "Benfica", "Porto", 2, 1, comp=10, comp_name="Liga Portugal"),
            _match_tuple(2, 2026, d0 + timedelta(days=7), "Benfica", "Porto", 1, 0, comp=99, comp_name="Taca da Liga"),
            _match_tuple(3, 2026, d0 + timedelta(days=14), "Benfica", "Porto", 2, 0, comp=99, comp_name="Taca da Liga"),
            _match_tuple(4, 2026, d0 + timedelta(days=21), "Inter", "Milan", 2, 1, comp=98, comp_name="Coppa Italia"),
        ]
        hl = power.home_leagues(rows)
        self.assertEqual(hl["Benfica"], 10)
        self.assertNotIn(99, hl.values())
        self.assertNotIn(98, hl.values())
        elo_rows = list(power.elo_updates(rows))
        ls = power.league_seasons(elo_rows, rows)
        self.assertIn((10, 2026), ls)
        self.assertNotIn((99, 2026), ls)
        self.assertNotIn((98, 2026), ls)


class ScoreVegaV12Tests(unittest.TestCase):
    def test_v12_1_regularized_team_xg_impact_lifts_elite_positional_defenders(self):
        self.assertEqual(level.LEVEL_VERSION, "score-vega-v12")
        self.assertIn("team_xg_impact", level.COMPONENT_PRIOR_MINUTES)
        self.assertIn(CB, level.TEAM_IMPACT_DEFENCE_WEIGHT)
        self.assertGreater(level.TEAM_IMPACT_DEFENCE_WEIGHT[CB], 0.30)
        self.assertEqual(level.TEAM_IMPACT_DEFENCE_WEIGHT.get(CF, 0.0), 0.0)

        # Build 20 centre-backs across 10 clubs over 20 matches:
        # - CB 1 (Saliba/Van Dijk archetype): average raw tackle/clearance volume, but his team dominates
        #   xG diff (+1.4 xG diff above Elo expectation every match!).
        # - CB 2 (Average CB): identical raw defensive event volume, neutral 0.0 team xG diff.
        # - CB 3 (Leaky CB): identical raw defensive event volume, -1.2 team xG diff vs expectation.
        # - CB 4 (180-min cameo on dominant team): only 2 matches -> strong Bayesian shrinkage keeps him well below CB 1!
        rows = []
        team_xg = {}
        mid = 1
        for m_idx in range(20):
            for idx in range(20):
                pid = 100 + idx
                if idx == 3 and m_idx >= 2:
                    continue  # 180-minute cameo
                team_id = 10 + idx
                opp_id = 500 + idx
                match_id = mid
                mid += 1
                # Identical raw event counts for CB 1 (idx=0), CB 2 (idx=1), CB 3 (idx=2), CB 4 (idx=3)
                tackles = 2.0
                interceptions = 1.5
                clearances = 3.0
                if idx in (0, 3):
                    own_xg, opp_xg = 2.2, 0.5  # +1.7 xGDiff on level Elo -> elite defensive/control impact
                elif idx == 2:
                    own_xg, opp_xg = 0.6, 2.1  # -1.5 xGDiff -> leaky team defence
                else:
                    own_xg, opp_xg = 1.2 + 0.05 * ((idx % 5) - 2), 1.2
                team_xg[(match_id, team_id)] = own_xg
                team_xg[(match_id, opp_id)] = opp_xg
                rows.append({
                    "match_id": match_id, "player_id": pid, "team_id": team_id, "opponent_team_id": opp_id,
                    "role": "centre_back", "position_id": 34, "is_starter": True, "formation": "4-3-3",
                    "minutes_played": 90.0, "national": False, "competition_id": 1, "competition_season_id": 1,
                    "own_elo": 1750.0, "opponent_elo": 1750.0, "delta": 0.0,
                    "npxg": 0.05, "np_goals": 0.0, "shots_on_target": 0.1, "big_chances_missed": 0.0,
                    "assists": 0.0, "xa": 0.05, "chances_created": 0.3, "big_chances_created": 0.0,
                    "passes_into_final_third": 4.0, "progressive_passes": 4.0, "progressive_carries": 2.0,
                    "dribbles_succeeded": 0.5, "dribbles_total": 1.0,
                    "tackles": tackles, "interceptions": interceptions, "recoveries": 5.0,
                    "clearances": clearances, "shot_blocks": 0.5,
                    "duels_won": 4.0, "duels_lost": 2.0, "duels_attempted": 6.0,
                    "aerials_won": 3.0, "aerials_total": 4.0, "dribbled_past": 0.5, "errors_led_to_goal": 0.0,
                    "accurate_passes": 55.0, "accurate_passes_total": 62.0, "dispossessed": 0.5, "touches": 75.0,
                })

        reading = level.read(rows, league_elos={1: 1750.0}, team_xg=team_xg)
        self.assertIn("team_xg_impact", reading["components"][(100, CB, 10)])
        scored = {r["player_id"]: {"universe": "men", "eligible": r["player_id"] != 103, "linked": True} for r in rows}
        out, refs = level.season(reading, {}, None, scored)

        # Elite positional CB (100) decisively beats neutral CB (101), who beats leaky CB (102)!
        self.assertGreater(out[100]["positions"][CB]["talents"][level.DEFENCE], out[101]["positions"][CB]["talents"][level.DEFENCE] + 0.35)
        self.assertGreater(out[101]["positions"][CB]["talents"][level.DEFENCE], out[102]["positions"][CB]["talents"][level.DEFENCE] + 0.30)
        # 180-min cameo (103) shrinks heavily and stays strictly below 1800-min CB (100).
        self.assertGreater(out[100]["blocks"], out[103]["blocks"] + 1.0)
        # Mathematical invariants preserved strictly!
        for p, r in out.items():
            pos_info = r["positions"][CB]
            expected_val = sum(refs["prices"][CB][b] * pos_info["talents"][b] for b in range(NB))
            self.assertAlmostEqual(pos_info["value"], expected_val, places=6)
            self.assertAlmostEqual(r["own"], r["blocks"] + r["starts"], places=9)
            self.assertAlmostEqual(r["level"], r["own"] + r["club"], places=9)

    def test_v12_2_match_quality_weighting_and_current_season_availability_confidence(self):
        self.assertTrue(hasattr(level, "match_quality_weight"))
        self.assertTrue(hasattr(level, "availability_prev_weight"))

        # High-stakes vs elite opponent > normal league > 5-0 blowout vs weak opponent.
        w_ucl_elite = level.match_quality_weight(stakes=1.25, opponent_elo=2000.0, goal_margin=1)
        w_league_avg = level.match_quality_weight(stakes=1.0, opponent_elo=1650.0, goal_margin=1)
        w_blowout_weak = level.match_quality_weight(stakes=1.0, opponent_elo=1300.0, goal_margin=5)
        self.assertAlmostEqual(w_league_avg, 1.0, places=6)
        self.assertGreater(w_ucl_elite, w_league_avg + 0.12)
        self.assertLess(w_blowout_weak, w_league_avg - 0.15)
        self.assertTrue(0.75 <= w_blowout_weak < w_ucl_elite <= 1.25)

        # Availability-gated previous-season weight:
        # 667 min (Dembélé archetype) carries significantly less prior weight than 1800 min (durable star).
        self.assertLess(level.availability_prev_weight(667.0), 0.32)
        self.assertAlmostEqual(level.availability_prev_weight(1800.0), level.PREVIOUS_WEIGHT, places=6)
        self.assertEqual(level.availability_prev_weight(0.0), 0.0)

        # End-to-end 2-season test: equal elite rate in both seasons; durable 1800-min player MUST outrank 667-min player!
        now_comp = {}
        before_comp = {}
        now_cells = {}
        before_cells = {}
        people = {}
        for i in range(25):
            pid = 10 + i
            mins = 1800.0
            rate = 0.25 + 0.03 * (i - 12)  # spread of peers
            exp_x = 0.25 * (mins / 90.0)
            obs_x = max(0.05, rate * (mins / 90.0))
            now_comp[(pid, WG, 1)] = {"xa": [obs_x, exp_x, exp_x, mins]}
            before_comp[(pid, WG, 1)] = {"xa": [obs_x, exp_x, exp_x, mins]}
            c = level.empty_cell()
            c[level.MINUTES] = mins
            c[level.BLOCK_MINUTES + 1] = mins
            now_cells[(pid, WG, 1)] = c
            before_cells[(pid, WG, 1)] = list(c)
            people[pid] = {"share": 0.85, "share_known": True, "club": 0.7, "league_level": 0.5, "dominance": 0.2,
                           "universe": "men", "reference": True, "eligible": True, "linked": True}

        # Player 1 (durable 1800 min) vs Player 2 (injured 667 min), IDENTICAL elite per-90 rate in both seasons!
        for pid, cur_mins in ((1, 1800.0), (2, 667.0)):
            now_comp[(pid, WG, 1)] = {"xa": [0.75 * (cur_mins / 90.0), 0.25 * (cur_mins / 90.0), 0.25 * (cur_mins / 90.0), cur_mins]}
            before_comp[(pid, WG, 1)] = {"xa": [0.75 * (2400.0 / 90.0), 0.25 * (2400.0 / 90.0), 0.25 * (2400.0 / 90.0), 2400.0]}
            c_now = level.empty_cell()
            c_now[level.MINUTES] = cur_mins
            c_now[level.BLOCK_MINUTES + 1] = cur_mins
            c_prev = level.empty_cell()
            c_prev[level.MINUTES] = 2400.0
            c_prev[level.BLOCK_MINUTES + 1] = 2400.0
            now_cells[(pid, WG, 1)] = c_now
            before_cells[(pid, WG, 1)] = c_prev
            people[pid] = {"share": 0.85 if pid == 1 else 0.40, "share_known": True, "club": 0.7, "league_level": 0.5, "dominance": 0.2,
                           "universe": "men", "reference": True, "eligible": True, "linked": True}

        out = level.levels(now_cells, before_cells, _refs(), people, now_components=now_comp, before_components=before_comp)
        # Durable player (1) beats injured 667-min player (2) strictly on BOTH blocks AND overall level!
        self.assertGreater(out[1]["blocks"], out[2]["blocks"])
        self.assertGreater(out[1]["level"], out[2]["level"])

    def test_v12_3_creation_block_decorrelates_assists_via_assist_execution(self):
        creation = level.V10_OUTFIELD_BLOCKS["creation"]
        names = [spec[0] for spec in creation]
        self.assertNotIn("assists", names)
        self.assertIn("xa", names)
        self.assertIn("assist_execution", names)
        self.assertAlmostEqual(sum(spec[4] for spec in creation), 1.0, places=9)
        self.assertAlmostEqual(level.component_value({"assists": 2.0, "xa": 0.7}, "assist_execution"), 1.3, places=9)
        self.assertIsNone(level.component_value({"assists": 1.0, "xa": None}, "assist_execution"))
        # Shrinkage uses EXECUTION_ALPHA_XA on xa volume.
        spec_ae = next(s for s in creation if s[0] == "assist_execution")
        raw_ae, k_ae = level._conjugate_component_raw(spec_ae, [2.0, 4.0, 3.4, 1800.0])
        self.assertAlmostEqual(k_ae, 4.0 / (4.0 + level.EXECUTION_ALPHA_XA), places=9)
        self.assertAlmostEqual(raw_ae, 2.0 / (4.0 + level.EXECUTION_ALPHA_XA), places=9)


class AwardV4Tests(unittest.TestCase):
    def test_aw4_1_in_progress_league_honours_use_monte_carlo_projections(self):
        self.assertEqual(award.AWARD_VERSION, "vega-award-v4")
        self.assertTrue(hasattr(award, "projected_league_rank_value"))

        # Mid-season (December, progress = 0.40):
        # True title favorite (Arsenal: 65% 1st, 22% 2nd, 8% 3rd, 3% 4th) currently 1st
        # vs temporary early overachiever (Surprise FC: 2% 1st, 5% 2nd, 8% 3rd, 10% 4th) currently 2nd!
        arsenal_proj = {1: 0.65, 2: 0.22, 3: 0.08, 4: 0.03}
        surprise_proj = {1: 0.02, 2: 0.05, 3: 0.08, 4: 0.10}
        v_arsenal = award.honour_value(award.LEAGUE, league_rank=1, progress=0.40, factor=1.0, projected_places=arsenal_proj)
        v_surprise = award.honour_value(award.LEAGUE, league_rank=2, progress=0.40, factor=1.0, projected_places=surprise_proj)
        v_surprise_legacy = award.honour_value(award.LEAGUE, league_rank=2, progress=0.40, factor=1.0)

        expected_arsenal = award.LEAGUE_VALUE * 1.0 * (0.65 * 1.0 + 0.22 * 0.4 + 0.08 * 0.2 + 0.03 * 0.1) * sqrt(0.40)
        self.assertAlmostEqual(v_arsenal, expected_arsenal, places=6)
        # Surprise FC's mid-season collective credit is slashed compared to naive raw-standings credit!
        self.assertLess(v_surprise, 0.5 * v_surprise_legacy)
        self.assertGreater(v_arsenal, 5.0 * v_surprise)

        # At progress >= 1.0 (finished season), realized final rank ALWAYS overrides projections!
        v_final = award.honour_value(award.LEAGUE, league_rank=2, progress=1.0, factor=1.0, projected_places={1: 0.99})
        self.assertAlmostEqual(v_final, award.LEAGUE_VALUE * award.LEAGUE_RANKS[2], places=9)
        # At progress == 0.0 (unstarted season), collective credit is strictly 0.0!
        self.assertEqual(award.honour_value(award.LEAGUE, league_rank=1, progress=0.0, factor=1.0, projected_places=arsenal_proj), 0.0)
        # Without projections (legacy / historical), fallback is exact LEAGUE_VALUE * factor * rank * progress.
        self.assertAlmostEqual(award.honour_value(award.LEAGUE, league_rank=1, progress=0.50, factor=1.0), 0.25, places=9)

    def test_aw4_2_asymmetric_bounded_fair_play_prevents_clean_card_leapfrogging(self):
        # Continuous at 0.0 -> 0.50, strictly monotonic, neutral when uncovered.
        self.assertAlmostEqual(award.fair_play_score(0.0, covered=True), 0.50, places=9)
        self.assertAlmostEqual(award.fair_play_score(3.0, covered=False), 0.50, places=9)
        self.assertAlmostEqual(award.fair_play_score(-3.0, covered=False), 0.50, places=9)

        # Positive fair play (0 cards) is tightly bounded in [0.50, 0.58] (cannot create huge swing!).
        f_clean = award.fair_play_score(+1.5, covered=True)
        f_ultra_clean = award.fair_play_score(+4.0, covered=True)
        self.assertGreater(f_clean, 0.50)
        self.assertLess(f_clean, 0.56)
        self.assertLessEqual(f_ultra_clean, 0.581)
        self.assertGreater(f_ultra_clean, f_clean)

        # Negative fair play (red cards / indiscipline) retains meaningful downward accountability!
        f_dirty = award.fair_play_score(-3.0, covered=True)
        self.assertLess(f_dirty, 0.28)
        self.assertGreater(f_dirty, 0.14)
        # Asymmetry: losing -3 SD hurts far more than gaining +3 SD helps!
        self.assertGreater(0.50 - f_dirty, 3.0 * (award.fair_play_score(+3.0, covered=True) - 0.50))


if __name__ == "__main__":
    unittest.main()
