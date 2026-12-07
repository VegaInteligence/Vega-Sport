"""TDD tests for GH #431 / VI-222: Score Vega v10.1, Award v2.1 & Opta position repair."""

import os
import unittest

import psycopg

from vega import award, level, power
from vega.panna.catalog import opta_position_id

DSN = os.environ.get("VEGA_V2_MODELS_TEST_DSN") or os.environ.get("VEGA_V2_TEST_DSN")


class RankingCalibrationUnitTest(unittest.TestCase):
    """Pure mathematical tests for RC-1a, RC-2, RC-3, RC-4, RC-5, RC-6."""

    def test_rc1a_dashless_formation_parsing_in_catalog_and_role_of(self):
        # Compact formations ('4231', '343', '41212') MUST decode identically to dashed ones.
        self.assertEqual(opta_position_id("Defender", "Left", None, "343"), 34)
        self.assertEqual(opta_position_id("Defender", "Right", None, "343"), 36)
        self.assertEqual(opta_position_id("Defender", "Centre/Left", None, "4231"), 34)
        self.assertEqual(opta_position_id("Defender", "Right/Centre", None, "4231"), 36)
        self.assertEqual(opta_position_id("Midfielder", "Left", None, "442"), 72)
        self.assertEqual(opta_position_id("Striker", "Left", None, "442"), 105)
        self.assertEqual(power.role_of("343", 72, 105), "full_back")
        self.assertEqual(power.role_of("4231", 72, 105), "winger")
        self.assertEqual(power.role_of("41212", 85, 105), "central_midfielder")
        # Back-3 compound defender sides must NOT collapse into three axial 35s (Astra P2 #1).
        self.assertEqual(opta_position_id("Defender", "Centre/Left", None, "343"), 34)
        self.assertEqual(opta_position_id("Defender", "Centre", None, "343"), 35)
        self.assertEqual(opta_position_id("Defender", "Right/Centre", None, "343"), 36)
        # Invalid digit sums (e.g. '344' sums to 11) must not trigger back-three/two-front falsely.
        self.assertEqual(opta_position_id("Defender", "Left", None, "344"), 32)

    def test_rc2a_goalkeeper_exposure_shrinkage_and_league_bias_centering(self):
        # Two keepers with IDENTICAL per-shot skill (+0.05 GP/shot above unbiased 0)
        # behind a strong defense (3 shots/90) vs leaky defense (6 shots/90).
        # Under exposure-based shrinkage priced at q0, the leaky-defense keeper MUST NOT get 2x rating.
        # And in a biased league (+0.15 GP/shot for everyone), bias centering removes the league inflation.
        rows = []
        # League A (unbiased): 20 keepers, average gp=0
        for i in range(20):
            for m_idx in range(15):
                q = 4.0
                gp = (0.20 if i == 0 else (-0.20 if i == 1 else 0.0))
                rows.append({
                    "match_id": 1000 + i * 20 + m_idx, "player_id": 100 + i, "team_id": 100 + i,
                    "edition": 2025, "competition_id": 1, "competition_season_id": 10,
                    "minutes_played": 90.0, "position_id": 11, "is_starter": True, "formation": "4-3-3",
                    "measured": True, "national": False, "in_match": True,
                    "own_elo": 1650.0, "opponent_elo": 1650.0, "delta": 0.0, "role": "goalkeeper",
                    "saves": max(0.0, q - 1.0), "goals_conceded": 1.0, "goals_prevented": gp,
                })
        # Keeper 200 (strong defense, 3 shots/90, +0.05/shot = +0.15/90)
        # Keeper 201 (leaky defense, 6 shots/90, +0.05/shot = +0.30/90)
        # Plus symmetric -0.05/shot keepers (202, 203) so League A remains truly mean-zero.
        # Over 60 matches (2-season exposure), the old minute-based formula gave ratio = 2.00 forever;
        # exposure shrinkage priced at q0 strictly compresses this below 1.65 (and -> 1.0 asymptotically).
        for pid, q, skill in ((200, 3.0, 0.05), (201, 6.0, 0.05), (202, 3.0, -0.05), (203, 6.0, -0.05)):
            for m_idx in range(60):
                rows.append({
                    "match_id": 5000 + pid * 70 + m_idx, "player_id": pid, "team_id": pid,
                    "edition": 2025, "competition_id": 1, "competition_season_id": 10,
                    "minutes_played": 90.0, "position_id": 11, "is_starter": True, "formation": "4-3-3",
                    "measured": True, "national": False, "in_match": True,
                    "own_elo": 1650.0, "opponent_elo": 1650.0, "delta": 0.0, "role": "goalkeeper",
                    "saves": q - 1.0, "goals_conceded": 1.0, "goals_prevented": skill * q,
                })
        # League B (systematically biased +0.15 GP/shot for EVERY keeper!)
        for i in range(15):
            for m_idx in range(25):
                q = 4.0
                rows.append({
                    "match_id": 9000 + i * 30 + m_idx, "player_id": 300 + i, "team_id": 300 + i,
                    "edition": 2025, "competition_id": 2, "competition_season_id": 20,
                    "minutes_played": 90.0, "position_id": 11, "is_starter": True, "formation": "4-3-3",
                    "measured": True, "national": False, "in_match": True,
                    "own_elo": 1500.0, "opponent_elo": 1500.0, "delta": 0.0, "role": "goalkeeper",
                    "saves": 3.0, "goals_conceded": 1.0, "goals_prevented": 0.15 * q,
                })
        reading = level.read(rows, league_elos={1: 1650.0, 2: 1500.0})
        scored = {r["player_id"]: {"universe": "men", "eligible": True, "linked": True} for r in rows}
        out, _ = level.season(reading, {}, None, scored)
        # Biased-league average keeper (300) must NOT inflate wildly above unbiased average keeper (105)
        self.assertLess(abs(out[300]["blocks"] - out[105]["blocks"]), 2.5)
        # Leaky-defense keeper (201, 2x shots) must NOT get 2x the blocks gain of strong-defense keeper (200)
        base_blk = out[105]["blocks"]
        ratio = (out[201]["blocks"] - base_blk) / max(out[200]["blocks"] - base_blk, 1e-6)
        self.assertLess(ratio, 1.65, f"Leaky-defense GK inflated too much: {out[201]['blocks']} vs {out[200]['blocks']} (base {base_blk})")

    def test_rc2b_award_goalkeeper_variance_and_reread_guards(self):
        # Award GK single-match value for +0.5 GP must NOT be 81.5 Elo (163 * 0.5)!
        # With matched GK scale K_gk (<= 60, default ~35), +0.5 GP is ~17.5 Elo before env/rep.
        gk_val = award.match_vor_value(
            position=level.GOALKEEPER, minutes=90.0, block_elo=None,
            goals_prevented=0.5, env_elo=1500.0, stakes=1.0,
        )
        # With replacement_rate = -6.0 and K_gk ~ 35, 35*0.5 + 6 = 23.5 (nowhere near 93.5!)
        self.assertLess(gk_val, 35.0)
        self.assertEqual(award.REPLACEMENT_RATE, -6.0)
        # Shot-volume dampening: facing 8 shots/90 (2x q0=4) with same residual dampens by sqrt(q0/q)
        v_norm = award.match_vor_value(
            position=level.GOALKEEPER, minutes=90.0, block_elo=None,
            goals_prevented=0.8, shots_faced=4.0, env_elo=1500.0, stakes=1.0,
        )
        v_leaky = award.match_vor_value(
            position=level.GOALKEEPER, minutes=90.0, block_elo=None,
            goals_prevented=0.8, shots_faced=8.0, env_elo=1500.0, stakes=1.0,
        )
        self.assertLess(v_leaky, v_norm)
        # Award people_of must preserve Award's own measured flag (not blindly overwrite with Level's!)
        ind = {1: {"level": 100.0, "measured": False}}
        lvl = {1: {"position": level.GOALKEEPER, "team": 10, "universe": "men", "measured": True}}
        sc = {1: {"eligible": True, "linked": True, "top_division": True}}
        ppl = award.people_of(ind, lvl, sc)
        self.assertFalse(ppl[1]["measured"])

    def test_rc3_uniform_psi_and_elite_club_prior(self):
        # Uniform PSI across all 9 positions: CB/GK/DM must NOT get additive bonus over CF/W/AM.
        self.assertEqual(len(set(level.PSI_BY_POSITION.values())), 1)
        self.assertAlmostEqual(level.PSI_BY_POSITION[level.CENTRE_FORWARD], 10.0)
        self.assertAlmostEqual(level.PSI_BY_POSITION[level.GOALKEEPER], 10.0)
        self.assertAlmostEqual(level.PSI_BY_POSITION[level.CENTRE_BACK], 10.0)
        self.assertAlmostEqual(level.DOM_CLUB_WEIGHT, 0.85)
        # Real Madrid CF (own=1950, LaLiga=1740) MUST substantially beat Bournemouth GK (own=1710, PL=1820)
        real_cf = level.club_prior(level.CENTRE_FORWARD, (1740 - 1500) / 400.0, (1950 - 1740) / 400.0)
        bmth_gk = level.club_prior(level.GOALKEEPER, (1820 - 1500) / 400.0, (1710 - 1820) / 400.0)
        self.assertGreater(real_cf, bmth_gk + 3.5)
        # Equal club Elo in stronger league still gently beats weaker league (15% league weight)
        pl_eq = level.club_prior(level.CENTRAL_MIDFIELDER, (1820 - 1500) / 400.0, (1780 - 1820) / 400.0)
        fr_eq = level.club_prior(level.CENTRAL_MIDFIELDER, (1680 - 1500) / 400.0, (1780 - 1680) / 400.0)
        self.assertGreater(pl_eq, fr_eq)

    def test_rc4_position_centered_minute_weighted_start_share(self):
        # A 95%-starting CB in a CB cohort averaging 0.90 starts must NOT get +5 Elo over a 74%-starting CF
        # in a CF cohort averaging 0.74 starts!
        cb_starts = level.start_share_prior(0.95, pos_mean_z=level._start_z(0.90))
        cf_starts = level.start_share_prior(0.74, pos_mean_z=level._start_z(0.74))
        self.assertAlmostEqual(cf_starts, 0.0, places=5)
        self.assertLess(cb_starts - cf_starts, 1.5)
        # Capped at ±3.0
        self.assertLessEqual(abs(level.start_share_prior(0.99, pos_mean_z=level._start_z(0.50))), 3.0)
        self.assertLessEqual(abs(level.start_share_prior(0.01, pos_mean_z=level._start_z(0.95))), 3.0)
        # start_shares must require 11 DISTINCT starters (duplicate starter row must not count as 11)
        dup_rows = [{"match_id": 1, "team_id": 10, "player_id": 1, "is_starter": True, "minutes_played": 90.0}] * 11
        self.assertEqual(level.start_shares(dup_rows), {})

    def test_rc5_no_dom_c_in_non_defence_context_and_per_position_component_centering(self):
        # Non-defence prematch_ctx must have 2 features (delta, league_c) — never dom_c!
        # And centre_forward defence must be centered against centre_forwards, NOT wide_midfielders!
        rows = []
        # 20 centre_forwards (low defence: 1 tackle/90) and 20 wide_midfielders (high defence: 6 tackles/90)
        for idx in range(20):
            for m_idx in range(10):
                rows.append({
                    "match_id": 100 + idx * 15 + m_idx, "player_id": 10 + idx, "team_id": 1 + (idx % 4),
                    "edition": 2025, "competition_id": 1, "competition_season_id": 1,
                    "minutes_played": 90.0, "position_id": 105, "is_starter": True, "formation": "4-3-3",
                    "measured": True, "national": False, "in_match": True,
                    "own_elo": 1900.0 if idx == 0 else 1600.0, "opponent_elo": 1600.0, "delta": -0.75 if idx == 0 else 0.0,
                    "role": "centre_forward", "npxg": 0.8 if idx == 0 else 0.35, "np_goals": 1.0 if idx == 0 else 0.3,
                    "shots_on_target": 2.0 if idx == 0 else 1.0, "big_chances_missed": 0.0,
                    "assists": 0.0, "xa": 0.1, "chances_created": 1.0, "big_chances_created": 0.0,
                    "passes_into_final_third": 2.0, "progressive_passes": 2.0, "progressive_carries": 2.0,
                    "dribbles_succeeded": 1.0, "dribbles_total": 2.0,
                    "tackles": 1.0, "interceptions": 0.0,
                    "recoveries": 2.0, "clearances": 0.0, "shot_blocks": 0.0, "duels_won": 2.0, "duels_lost": 3.0,
                    "duels_attempted": 5.0, "aerials_won": 1.0, "aerials_total": 2.0, "dribbled_past": 1.0,
                    "errors_led_to_goal": 0.0, "accurate_passes": 20.0, "accurate_passes_total": 25.0,
                    "touches": 40.0, "dispossessed": 1.0,
                })
                rows.append({
                    "match_id": 2000 + idx * 15 + m_idx, "player_id": 50 + idx, "team_id": 5 + (idx % 4),
                    "edition": 2025, "competition_id": 1, "competition_season_id": 1,
                    "minutes_played": 90.0, "position_id": 72, "is_starter": True, "formation": "4-4-2",
                    "measured": True, "national": False, "in_match": True,
                    "own_elo": 1600.0, "opponent_elo": 1600.0, "delta": 0.0,
                    "role": "winger", "npxg": 0.15, "np_goals": 0.1,
                    "shots_on_target": 0.5, "big_chances_missed": 0.0,
                    "assists": 0.1, "xa": 0.2, "chances_created": 2.0, "big_chances_created": 0.0,
                    "passes_into_final_third": 5.0, "progressive_passes": 5.0, "progressive_carries": 4.0,
                    "dribbles_succeeded": 2.0, "dribbles_total": 4.0,
                    "tackles": 6.0, "interceptions": 4.0,
                    "recoveries": 8.0, "clearances": 3.0, "shot_blocks": 1.0, "duels_won": 7.0, "duels_lost": 3.0,
                    "duels_attempted": 10.0, "aerials_won": 2.0, "aerials_total": 3.0, "dribbled_past": 0.5,
                    "errors_led_to_goal": 0.0, "accurate_passes": 35.0, "accurate_passes_total": 42.0,
                    "touches": 65.0, "dispossessed": 1.0,
                })
        reading = level.read(rows, league_elos={1: 1650.0})
        scored = {r["player_id"]: {"universe": "men", "eligible": True, "linked": True} for r in rows}
        out, _ = level.season(reading, {}, None, scored)
        # Average centre_forward (player 11) MUST have defence talent near 0.0 (NEVER pinned near -2.0 against wide_midfielders!)
        cf_def = out[11]["positions"][level.CENTRE_FORWARD]["talents"][level.DEFENCE]
        self.assertGreater(cf_def, -0.5, f"Average CF defence dragged down by ATTACK_GROUP: {cf_def}")
        self.assertLess(cf_def, 0.5, f"Average CF defence skewed positive: {cf_def}")
        # Check version bumps (RC-6 -> v11 / Award v3)
        self.assertEqual(level.LEVEL_VERSION, "score-vega-v11")
        self.assertEqual(award.AWARD_VERSION, "vega-award-v3")

    def test_review_edge_cases_universe_isolation_unmeasured_gk_and_zero_sd_role(self):
        # 1. Unmeasured keeper receives strictly neutral blocks = 0.0 even when measured keeper has negative value.
        c_meas = level.empty_cell()
        c_meas[level.MINUTES] = 1800.0
        c_meas[level.KEEPER_MINUTES] = 1800.0
        c_meas[level.KEEPER_GOALS] = -4.0
        c_unmeas = level.empty_cell()
        c_unmeas[level.MINUTES] = 1800.0
        refs = {
            "lam": {(p, b): 1000.0 for p in level.OUTFIELD for b in range(level.NB)},
            "sd": {(p, b): 1.0 for p in level.OUTFIELD for b in range(level.NB)},
            "rho": {(a, b): 0.5 for a in (True, False) for b in range(level.NB)},
            "delta": {(a, b): 0.0 for a in (True, False) for b in range(level.NB)},
            "prices": {p: [level.E * w for w in level.announced(p)] for p in level.OUTFIELD},
        }
        people = {
            1: {"share": 0.9, "club": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
            2: {"share": 0.9, "club": 0.0, "universe": "men", "reference": True, "eligible": True, "linked": True},
        }
        out = level.levels({(1, level.GOALKEEPER, 1): c_meas, (2, level.GOALKEEPER, 2): c_unmeas}, {}, refs, people)
        self.assertTrue(out[1]["measured"])
        self.assertFalse(out[2]["measured"])
        self.assertEqual(out[2]["blocks"], 0.0)
        self.assertAlmostEqual(out[2]["positions"][level.GOALKEEPER]["level"], out[2]["starts"] + out[2]["club"])

        # 2. Per-universe keeper_scale round-trips via pack/unpack and isolates men vs women.
        packed = level.pack({**refs, "keeper_scale": {"men": 0.62, "women": 0.91}})
        unpacked = level.unpack(packed)
        self.assertEqual(unpacked["keeper_scale"], {"men": 0.62, "women": 0.91})

        # 3. Prior season without keeper_exposure must NOT pop current season keeper_exposure.
        c_now = level.empty_cell()
        c_now[level.MINUTES] = 1800.0
        c_now[level.KEEPER_MINUTES] = 1800.0
        c_now[level.KEEPER_GOALS] = 5.0
        c_prev = level.empty_cell()
        c_prev[level.MINUTES] = 1800.0  # unmeasured prior year (no keeper_exposure in before_components)
        now_comp = {(1, level.GOALKEEPER, 1): {"keeper_exposure": [5.0, 140.0, 70.0, 1800.0]}}
        out_k = level.levels({(1, level.GOALKEEPER, 1): c_now}, {(1, level.GOALKEEPER, 1): c_prev}, refs, {1: people[1]}, now_components=now_comp)
        q0 = 70.0 / (1800.0 / 90.0)
        expected_val = level.GOAL * q0 * 5.0 / (140.0 + q0 * (level.KEEPER_LAMBDA / 90.0))
        self.assertAlmostEqual(out_k[1]["positions"][level.GOALKEEPER]["value"], expected_val, places=6)

        # 4. Zero-SD exact role (15 identical CFs alongside higher-tackle wingers) keeps exact role mean (0.0, never -2.0).
        mixed_comp = {}
        for i in range(15):
            mixed_comp[i] = {level.CENTRE_FORWARD: {"tackles": [10.0, 30.0, 30.0, 900.0]}}
        for i in range(15, 45):
            mixed_comp[i] = {level.WINGER: {"tackles": [50.0 + (i % 5), 30.0, 30.0, 900.0]}}
        scales = level._component_scales(mixed_comp)
        mean_cf, sd_cf = scales[(level.CENTRE_FORWARD, level.DEFENCE, "tackles")]
        raw_cf, _ = level._conjugate_component_raw(level.V10_OUTFIELD_BLOCKS["defence"][0], [10.0, 30.0, 30.0, 900.0])
        self.assertAlmostEqual((raw_cf - mean_cf) / sd_cf, 0.0, places=6)

        # 5. Adding women's matches must NOT change men's Award individual VOR (men-only k_gk calibration).
        men_matches = []
        aw_people = {}
        for i in range(25):
            aw_people[i] = {"universe": "men", "reference": True}
            men_matches.append({"player_id": i, "position": level.CENTRE_FORWARD, "team_id": 1, "minutes": 90.0,
                                "scores": [0.5 * ((i % 5) - 2), 0.1, 0.1, 0.0, 0.1], "goals_prevented": None, "env_elo": 1600.0, "stakes": 1.0})
            aw_people[100 + i] = {"universe": "men", "reference": True}
            men_matches.append({"player_id": 100 + i, "position": level.GOALKEEPER, "team_id": 2, "minutes": 90.0,
                                "scores": None, "goals_prevented": 0.2 * ((i % 5) - 2), "shots_faced": 4.0, "q0": 3.5, "env_elo": 1600.0, "stakes": 1.0})
        ind_men = award.individual({}, refs, aw_people, award_matches=men_matches)
        women_extra = list(men_matches)
        aw_people_both = dict(aw_people)
        for i in range(25):
            aw_people_both[200 + i] = {"universe": "women", "reference": True}
            women_extra.append({"player_id": 200 + i, "position": level.GOALKEEPER, "team_id": 9, "minutes": 90.0,
                                "scores": None, "goals_prevented": 3.0 * ((i % 3) - 1), "shots_faced": 4.0, "q0": 3.5, "env_elo": 1500.0, "stakes": 1.0})
        ind_both = award.individual({}, refs, aw_people_both, award_matches=women_extra)
        self.assertAlmostEqual(ind_men[104]["level"], ind_both[104]["level"], places=9)


@unittest.skipUnless(DSN, "VEGA_V2_MODELS_TEST_DSN not set")
class RankingCalibrationDbTest(unittest.TestCase):
    """PostgreSQL 18 tests for Migration 211 Opta position repair & award.reread version guard."""

    @classmethod
    def setUpClass(cls):
        from template_base import fresh
        cls.db = fresh(DSN)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_rc1b_migration_211_normalizes_formations_and_repairs_opta_cb_rows(self):
        x = self.db.execute
        # 1. core.normalize_formation parses dashless formations summing to 10
        self.assertEqual(x("SELECT core.normalize_formation('4231')").fetchone()[0], "4-2-3-1")
        self.assertEqual(x("SELECT core.normalize_formation('41212')").fetchone()[0], "4-1-2-1-2")
        self.assertEqual(x("SELECT core.normalize_formation('343')").fetchone()[0], "3-4-3")
        self.assertEqual(x("SELECT core.normalize_formation('4-3-3')").fetchone()[0], "4-3-3")
        self.assertIsNone(x("SELECT core.normalize_formation('4232')").fetchone()[0])

        # 2. core.opta_position_id handles dashless formations & compound defender sides (including in 343)
        self.assertEqual(x("SELECT core.opta_position_id('Defender', 'Left', NULL, '343')").fetchone()[0], 34)
        self.assertEqual(x("SELECT core.opta_position_id('Defender', 'Centre/Left', NULL, '343')").fetchone()[0], 34)
        self.assertEqual(x("SELECT core.opta_position_id('Defender', 'Centre', NULL, '343')").fetchone()[0], 35)
        self.assertEqual(x("SELECT core.opta_position_id('Defender', 'Right/Centre', NULL, '343')").fetchone()[0], 36)
        self.assertEqual(x("SELECT core.opta_position_id('Defender', 'Centre/Left', NULL, '4231')").fetchone()[0], 34)
        self.assertEqual(x("SELECT core.opta_position_id('Defender', 'Right/Centre', NULL, '4231')").fetchone()[0], 36)

        # 3. Repair function fixes Bournemouth (4x32), Burnley (3x32 + 1x38), and (0,0) Opta rows,
        # while leaving clean PitchAPI back-4 untouched, and is idempotent!
        x("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026') ON CONFLICT DO NOTHING")
        x("SELECT core.ensure_season_partitions(2025)")
        x("INSERT INTO core.countries(code, name_fr) VALUES ('ENG', 'Angleterre') ON CONFLICT DO NOTHING")
        comp = x("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Test PL', 'ENG', 'league') RETURNING id").fetchone()[0]
        cs = x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id", (comp,)).fetchone()[0]
        t_bmth = x("INSERT INTO core.teams(name, country_code) VALUES ('Bournemouth T', 'ENG') RETURNING id").fetchone()[0]
        t_burn = x("INSERT INTO core.teams(name, country_code) VALUES ('Burnley T', 'ENG') RETURNING id").fetchone()[0]
        t_clean = x("INSERT INTO core.teams(name, country_code) VALUES ('Clean FC', 'ENG') RETURNING id").fetchone()[0]
        m_id = x("""INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
                    VALUES (%s, 2025, '2026-03-14', 'finished', %s, %s, 1, 1, 'opta') RETURNING id""", (cs, t_burn, t_bmth)).fetchone()[0]
        m_clean = x("""INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
                       VALUES (%s, 2025, '2026-03-15', 'finished', %s, %s, 2, 0, 'pitchapi') RETURNING id""", (cs, t_clean, t_burn)).fetchone()[0]
        x("INSERT INTO core.lineups(season_id, match_id, team_id, side, formation, confirmed) VALUES (2025,%s,%s,'away','4231',true),(2025,%s,%s,'home','4231',true),(2025,%s,%s,'home','4-2-3-1',true)",
          (m_id, t_bmth, m_id, t_burn, m_clean, t_clean))

        pids = [x("INSERT INTO core.players(name) VALUES (%s) RETURNING id", (f"P{i}",)).fetchone()[0] for i in range(13)]
        # Bournemouth: 4 defenders ALL at position_id=32 with pitch_x=0.29, pitch_y=[0.13, 0.38, 0.63, 0.88]
        for idx, py in enumerate((0.13, 0.38, 0.63, 0.88)):
            x("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,position_id,pitch_x,pitch_y) VALUES (2025,%s,%s,%s,true,32,0.29,%s)",
              (m_id, t_bmth, pids[idx], py))
            x("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,position_id) VALUES (2025,%s,%s,%s,90,32)",
              (m_id, t_bmth, pids[idx]))
        # Burnley: 3x32 + 1x38 (pitch_y=[0.13, 0.38, 0.63, 0.88])
        for idx, (pos, py) in enumerate(((32, 0.13), (32, 0.38), (32, 0.63), (38, 0.88))):
            x("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,position_id,pitch_x,pitch_y) VALUES (2025,%s,%s,%s,true,%s,0.29,%s)",
              (m_id, t_burn, pids[4 + idx], pos, py))
            x("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,position_id) VALUES (2025,%s,%s,%s,90,%s)",
              (m_id, t_burn, pids[4 + idx], pos))
        # Clean PitchAPI back-4 (32, 34, 36, 38) — must stay untouched!
        for idx, (pos, py) in enumerate(((32, 0.13), (34, 0.38), (36, 0.63), (38, 0.88))):
            x("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,position_id,pitch_x,pitch_y) VALUES (2025,%s,%s,%s,true,%s,0.29,%s)",
              (m_clean, t_clean, pids[8 + idx], pos, py))
        # (0,0) Opta FA Cup CB row + stats row, AND a midfielder row that Pass B must NOT rewrite
        x("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,position_id,pitch_x,pitch_y) VALUES (2025,%s,%s,%s,true,32,0,0)",
          (m_clean, t_burn, pids[12]))
        x("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,position_id) VALUES (2025,%s,%s,%s,90,32)",
          (m_clean, t_burn, pids[12]))
        x("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,position_side) VALUES (2025,%s,%s,%s,'Defender','Centre')",
          (m_clean, t_burn, pids[12]))
        pid_mid = x("INSERT INTO core.players(name) VALUES ('MidUnchanged') RETURNING id").fetchone()[0]
        x("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,position_id,pitch_x,pitch_y) VALUES (2025,%s,%s,%s,true,74,NULL,NULL)",
          (m_clean, t_burn, pid_mid))
        x("INSERT INTO core.opta_lineup_details(season_id,match_id,team_id,player_id,position,position_side) VALUES (2025,%s,%s,%s,'Midfielder','Centre')",
          (m_clean, t_burn, pid_mid))
        # Astra P0 + Fable P1 #4 guards:
        # (a) PitchAPI line [32, 32, 34, 38] with valid CB and NO Opta provenance must NOT be overwritten
        # (b) Incomplete back-4 (3 real coords + 1 (0,0) sentinel) must NOT be misclassified as 3-back (34,35,36)
        m_guard = x("""INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source)
                       VALUES (%s, 2025, '2026-03-16', 'finished', %s, %s, 0, 0, 'pitchapi') RETURNING id""", (cs, t_clean, t_bmth)).fetchone()[0]
        x("INSERT INTO core.lineups(season_id, match_id, team_id, side, formation, confirmed) VALUES (2025,%s,%s,'home','4-3-3',true),(2025,%s,%s,'away','4-2-3-1',true)",
          (m_guard, t_clean, m_guard, t_bmth))
        g_pids = [x("INSERT INTO core.players(name) VALUES (%s) RETURNING id", (f"G{i}",)).fetchone()[0] for i in range(8)]
        for idx, (pos, py) in enumerate(((32, 0.13), (32, 0.38), (34, 0.63), (38, 0.88))):
            x("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,position_id,pitch_x,pitch_y) VALUES (2025,%s,%s,%s,true,%s,0.29,%s)",
              (m_guard, t_clean, g_pids[idx], pos, py))
        for idx, (px, py) in enumerate(((0.29, 0.13), (0.29, 0.38), (0.29, 0.63), (0.0, 0.0))):
            x("INSERT INTO core.lineup_players(season_id,match_id,team_id,player_id,is_starter,position_id,pitch_x,pitch_y) VALUES (2025,%s,%s,%s,true,32,%s,%s)",
              (m_guard, t_bmth, g_pids[4 + idx], px, py))

        repaired_1 = x("SELECT ops.repair_opta_defender_positions(2025::smallint)").fetchone()[0]
        self.assertGreater(repaired_1, 0)
        # Bournemouth: [32, 34, 36, 38]
        bmth_pos = [x("SELECT position_id FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_id, pids[i])).fetchone()[0] for i in range(4)]
        self.assertEqual(bmth_pos, [32, 34, 36, 38])
        bmth_pms = [x("SELECT position_id FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_id, pids[i])).fetchone()[0] for i in range(4)]
        self.assertEqual(bmth_pms, [32, 34, 36, 38])
        # Burnley: [32, 34, 36, 38]
        burn_pos = [x("SELECT position_id FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_id, pids[4 + i])).fetchone()[0] for i in range(4)]
        self.assertEqual(burn_pos, [32, 34, 36, 38])
        # (0,0) Opta CB repaired to 35 in BOTH lineup_players AND player_match_stats
        self.assertEqual(x("SELECT position_id FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_clean, pids[12])).fetchone()[0], 35)
        self.assertEqual(x("SELECT position_id FROM core.player_match_stats WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_clean, pids[12])).fetchone()[0], 35)
        # Midfielder row untouched by Pass B (scoped to defenders only)
        self.assertEqual(x("SELECT position_id FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s", (m_clean, pid_mid)).fetchone()[0], 74)
        # Guard lines untouched (PitchAPI with valid 34 AND incomplete 3+sentinel back-4)
        self.assertEqual(x("SELECT count(*) FROM ops.position_repair_212 WHERE match_id=%s", (m_guard,)).fetchone()[0], 0)
        # Clean PitchAPI untouched (0 audit rows for m_clean/t_clean)
        self.assertEqual(x("SELECT count(*) FROM ops.position_repair_212 WHERE match_id=%s AND team_id=%s", (m_clean, t_clean)).fetchone()[0], 0)
        # Collector has NO write privileges on ops.position_repair_212 (Astra P2 #5)
        self.assertFalse(x("SELECT has_table_privilege('vega_collect', 'ops.position_repair_212', 'INSERT')").fetchone()[0])
        # Idempotent second run changes 0 rows
        self.assertEqual(x("SELECT ops.repair_opta_defender_positions(2025::smallint)").fetchone()[0], 0)

    def test_rc2b_award_reread_refuses_stale_version(self):
        x = self.db.execute
        x("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025') ON CONFLICT DO NOTHING")
        x("SELECT core.ensure_season_partitions(2024)")
        lr = x("INSERT INTO agg.level_runs(season_id, version, status, players, settings) VALUES (2024, 'score-vega-v10', 'published', 1, '{}'::jsonb) RETURNING id").fetchone()[0]
        x("INSERT INTO agg.award_runs(season_id, version, status, level_run_id, players, settings) VALUES (2024, 'vega-award-v2', 'published', %s, 1, '{}'::jsonb)", (lr,))
        self.assertEqual(award.reread(self.db, 2024), 0)
        self.assertEqual(x("SELECT version FROM agg.award_runs WHERE season_id=2024 AND status='published'").fetchone()[0], "vega-award-v2")


if __name__ == "__main__":
    unittest.main()
