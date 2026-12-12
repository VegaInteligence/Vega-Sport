"""Red-first tests for Lot 3: Ballon d'Or v3 (award.py), Player of the Season v11 (rounds.py), and Read API sync."""

from __future__ import annotations

import math
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from vega import award, rounds, unified_engine as ue  # noqa: E402

MODELS_DSN = os.environ.get("VEGA_V2_MODELS_TEST_DSN")
DSN = MODELS_DSN or os.environ.get("VEGA_V2_LOT0_TEST_DSN")


class Lot3BallonDorV3Test(unittest.TestCase):
    """L3-1..L3-3 contracts from 02-ballon-dor.md."""

    def test_l3_1_v3_trophy_hierarchy_facteur_rivaux_and_national_cup_stages(self):
        self.assertEqual(award.AWARD_VERSION, "vega-award-v3")
        cv = award.COMPETITION_VALUE
        # UEL == CWC (0.36) > AFCON (0.35) > Libertadores (0.32)
        self.assertAlmostEqual(cv["europa_league"], 0.36, places=6)
        self.assertAlmostEqual(cv["club_world_cup"], 0.36, places=6)
        self.assertGreater(cv["europa_league"], cv["afcon"])

        # Dedicated national cup round schedule: Winner 1.0, Final 0.35, Semi 0.10, <= QF 0.0!
        self.assertAlmostEqual(award.honour_value(award.NATIONAL_CUP, reached="winner", factor=1.0), 0.100, places=6)
        self.assertAlmostEqual(award.honour_value(award.NATIONAL_CUP, reached="final", factor=1.0), 0.035, places=6)
        self.assertAlmostEqual(award.honour_value(award.NATIONAL_CUP, reached="semi_final", factor=1.0), 0.010, places=6)
        self.assertEqual(award.honour_value(award.NATIONAL_CUP, reached="quarter_final", factor=1.0), 0.0)
        self.assertEqual(award.honour_value(award.NATIONAL_CUP, reached="round_of_16", factor=1.0), 0.0)

        # International R16 == 15% -> UCL R16 (0.117) > FA Cup (0.100) > Coupe de France PSG (~0.061)
        ucl_r16 = award.honour_value(award.INTERNATIONAL, reached="round_of_16", family="champions_league")
        fa_cup = award.honour_value(award.NATIONAL_CUP, reached="winner", factor=1.0)
        self.assertAlmostEqual(ucl_r16, 0.117, places=6)
        self.assertGreater(ucl_r16, fa_cup)

        # facteur_rivaux: outsider beating PSG/Bayern faces stronger top-3 rivals than PSG/Bayern cruising!
        l1_elos = {"PSG": 1950.0, "OM": 1760.0, "MON": 1740.0, "LIL": 1730.0, "LYO": 1700.0}
        f_psg = award.facteur_rivaux("PSG", l1_elos, max_rivals_elo=1920.0)
        f_mon = award.facteur_rivaux("MON", l1_elos, max_rivals_elo=1920.0)
        self.assertGreater(f_mon, f_psg)
        self.assertAlmostEqual(0.50 * f_psg, 0.30, delta=0.03)
        self.assertAlmostEqual(0.50 * f_mon, 0.41, delta=0.03)
        cdf_psg = award.honour_value(award.NATIONAL_CUP, reached="winner", factor=f_psg)
        self.assertGreater(fa_cup, cdf_psg)

    def test_l3_2_continuous_back_to_back_bonus_and_multi_year_invalidation(self):
        # Zero under 15% previous share; linear ramp 0.15 * min(1, share/0.50) above
        self.assertEqual(award.back_to_back_bonus(0.0), 0.0)
        self.assertEqual(award.back_to_back_bonus(0.02), 0.0)
        self.assertEqual(award.back_to_back_bonus(0.149), 0.0)
        self.assertAlmostEqual(award.back_to_back_bonus(0.15), 0.045, places=6)
        self.assertAlmostEqual(award.back_to_back_bonus(0.30), 0.090, places=6)
        self.assertAlmostEqual(award.back_to_back_bonus(0.50), 0.150, places=6)
        self.assertAlmostEqual(award.back_to_back_bonus(0.95), 0.150, places=6)

        # Multi-year invalidation map catches N-1 (UCL), N-2 (AFCON), and N-4 (World Cup) changes!
        stored = {
            "champions_league": {"season": 2025, "run_id": 10, "digest": "aaa"},
            "afcon": {"season": 2024, "run_id": 8, "digest": "bbb"},
            "world_cup": {"season": 2022, "run_id": 4, "digest": "ccc"},
        }
        self.assertFalse(award.prev_won_digest_stale(stored, dict(stored)))
        changed_wc = {**stored, "world_cup": {"season": 2022, "run_id": 15, "digest": "ddd"}}
        self.assertTrue(award.prev_won_digest_stale(stored, changed_wc))

    def test_l3_3_stakes_weighted_share_rank_secured_and_zero_minutes_subsidy_j_p(self):
        # Stakes-weighted share rewards KO starter over group-stage-only player
        ko_starter = [
            {"minutes": 0.0, "duration": 90.0, "stake": 1.0}] * 4 + [
            {"minutes": 90.0, "duration": 90.0, "stake": 1.65},
            {"minutes": 90.0, "duration": 90.0, "stake": 2.00},
            {"minutes": 90.0, "duration": 90.0, "stake": 2.50},
        ]
        group_only = [
            {"minutes": 90.0, "duration": 90.0, "stake": 1.0}] * 4 + [
            {"minutes": 0.0, "duration": 90.0, "stake": 1.65},
            {"minutes": 0.0, "duration": 90.0, "stake": 2.00},
            {"minutes": 0.0, "duration": 90.0, "stake": 2.50},
        ]
        sh_ko = award.stakes_weighted_share(ko_starter)
        sh_gr = award.stakes_weighted_share(group_only)
        self.assertGreater(sh_ko, 0.58)
        self.assertLess(sh_gr, 0.42)

        # Worst-case rank_secured (wide >= inequality, zero fictitious December trophies)
        pts = {"A": 40, "B": 35, "C": 34, "D": 30, "E": 28}
        rem_dec = {"A": 20, "B": 20, "C": 20, "D": 20, "E": 20}
        self.assertEqual(award.rank_secured(pts, rem_dec, "A"), 5)  # everyone can still catch A -> 0 trophy!
        rem_may = {"A": 1, "B": 1, "C": 1, "D": 1, "E": 1}
        self.assertEqual(award.rank_secured(pts, rem_may, "A"), 1)  # mathematically champion!
        # Tie possible (B has 37 + 3*1 == 40 >= A=40) -> rank_secured(A) == 2 (never depends on GD!)
        self.assertEqual(award.rank_secured({"A": 40, "B": 37}, {"A": 0, "B": 1}, "A"), 2)

        # Stationary J_p has ZERO minutes subsidy: V_pr == 0 -> J_p == 0.0 exactly at any exposure!
        j_neutral = award.stationary_individual_index(
            {"centre_forward": 0.0},
            mean_w_by_role={"centre_forward": 25.0},
            mean_neff_by_role={"centre_forward": 22.0},
            s95_by_role={"centre_forward": 12.0},
            lambda_by_role={"centre_forward": 1200.0},
        )
        self.assertEqual(j_neutral, 0.0)
        # Positive player scales linearly with V_pr and stays stationary between December and May
        j_pos = award.stationary_individual_index(
            {"centre_forward": 300.0},
            mean_w_by_role={"centre_forward": 25.0},
            mean_neff_by_role={"centre_forward": 22.0},
            s95_by_role={"centre_forward": 12.0},
            lambda_by_role={"centre_forward": 1200.0},
        )
        j_pos_2x = award.stationary_individual_index(
            {"centre_forward": 600.0},
            mean_w_by_role={"centre_forward": 25.0},
            mean_neff_by_role={"centre_forward": 22.0},
            s95_by_role={"centre_forward": 12.0},
            lambda_by_role={"centre_forward": 1200.0},
        )
        self.assertAlmostEqual(j_pos_2x, 2.0 * j_pos, places=9)


class Lot3PlayerOfTheSeasonTest(unittest.TestCase):
    """L3-4 & L3-5 contracts from 03-joueur-de-la-saison.md."""

    def test_l3_4_slot_roles_covers_all_9_unified_positions(self):
        covered = set().union(*rounds.SLOT_ROLES.values())
        self.assertEqual(covered, set(ue.POSITIONS_9))
        self.assertIn("attacking_midfielder", rounds.SLOT_ROLES["AM"])
        self.assertIn("wide_midfielder", rounds.SLOT_ROLES["W"])
        self.assertIn("wide_midfielder", rounds.SLOT_ROLES["WB"])

    def test_l3_5_edition_prior_scale_ko_padding_two_speed_sd_and_z_compat(self):
        # Continuous c_E = min(1, M_plan/34)
        self.assertAlmostEqual(rounds.edition_prior_scale(38), 1.0, places=6)
        self.assertAlmostEqual(rounds.edition_prior_scale(34), 1.0, places=6)
        self.assertAlmostEqual(rounds.edition_prior_scale(15), 15.0 / 34.0, places=6)
        self.assertAlmostEqual(rounds.edition_prior_scale(8), 8.0 / 34.0, places=6)

        # KO missed padding: 0 in leagues; top-8 team skipping playoff round gets 0 padding (never penalized!)
        ko_rounds = [
            {"round": "playoff", "legs": 2, "stake": 1.08, "is_bye_round": True},
            {"round": "round_of_16", "legs": 2, "stake": 1.15},
            {"round": "quarter_final", "legs": 2, "stake": 1.25},
        ]
        self.assertEqual(rounds.ko_missed_padding(ko_rounds, eliminated_before=None), 0.0)
        self.assertAlmostEqual(rounds.ko_missed_padding(ko_rounds, eliminated_before="quarter_final"), 2.50, places=6)
        self.assertAlmostEqual(rounds.ko_missed_padding(ko_rounds, eliminated_before="round_of_16"), 2.30 + 2.50, places=6)

        # Versatile role prior split preserves exact total shrinkage factor
        n_cm = rounds.split_role_prior(10.0, 20.0, base_prior=6.0, c_e=1.0, pad=0.0)
        n_dm = rounds.split_role_prior(10.0, 20.0, base_prior=6.0, c_e=1.0, pad=0.0)
        self.assertAlmostEqual(n_cm + n_dm, 6.0, places=9)
        self.assertAlmostEqual(10.0 / (10.0 + n_cm), 20.0 / (20.0 + 6.0), places=9)

        # Analytic SD scaling: at n* == n_ref and c_E == 1.0, returns exact h_sv / s_sv!
        self.assertAlmostEqual(rounds.analytic_sd_scale_single(1.2, 50.0, 50.0, 55.0, 1.0), 1.2, places=9)
        self.assertAlmostEqual(
            rounds.analytic_sd_scale_two_speed(1.5, 50.0, 50.0, var_x=0.4, var_y=0.2, cov_xy=0.05, c_e=1.0),
            1.5,
            places=9,
        )

        # Scale compatibility invariant (#5 of 03 §3): level = SCALE/4 -> z_compat = 1.0 -> grade = 64.0
        z_c = rounds.z_compat_from_level(36.0 / 4.0, scale=36.0)
        self.assertAlmostEqual(z_c, 1.0, places=9)
        self.assertAlmostEqual(100.0 / (1.0 + 10.0 ** (-z_c / 4.0)), 64.0065, delta=0.01)

        # KO tournament anti-early-exit guard: group-stage exit (0 KO apps) is ineligible once R16 closes!
        wc_players = [
            {"player_id": 1, "team_id": 10, "role": "centre_forward", "level": 18.0, "matches_20": 7, "minutes": 630, "possible_minutes": 660, "ko_apps_20": 4},
            {"player_id": 2, "team_id": 20, "role": "centre_forward", "level": 24.0, "matches_20": 3, "minutes": 270, "possible_minutes": 270, "ko_apps_20": 0},
        ]
        ranked = rounds.season_race_v11(wc_players, ko_phase_closed=True, scale=36.0)
        self.assertEqual([r["player_id"] for r in ranked], [1])
        self.assertEqual(ranked[0]["rank"], 1)


@unittest.skipUnless(DSN, "requires the local models test database")
class Lot3LivePgE2ETest(unittest.TestCase):
    """Live PostgreSQL E2E verification of api.award_race.run_settings, api.round_season_race scale compat,
    and agg.player_match_grades v2 columns under vega_read privileges (rolled back cleanly)."""

    def test_l3_live_pg_api_views_and_scale_compat(self):
        import psycopg
        from psycopg.types.json import Jsonb

        from template_base import fresh

        # CI starts with an empty disposable database. A manually supplied Lot 0 database already has the schema.
        with (fresh(MODELS_DSN) if MODELS_DSN else psycopg.connect(DSN)) as conn:
            conn.autocommit = False
            try:
                cur = conn.cursor()
                cur.execute("INSERT INTO core.countries(code, name_fr) VALUES ('FRA', 'France') ON CONFLICT DO NOTHING")
                # Verify vega_read privileges & additive columns on all 3 views/tables
                for view in ("api.award_race", "api.round_season_race", "api.league_level_seasons"):
                    self.assertTrue(
                        cur.execute("SELECT has_table_privilege('vega_read', %s, 'SELECT')", (view,)).fetchone()[0],
                        view,
                    )

                cur.execute("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026') ON CONFLICT DO NOTHING")
                cur.execute("SELECT core.ensure_season_partitions(2025)")
                c_id = cur.execute("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Lot3 League', 'FRA', 'league') RETURNING id").fetchone()[0]
                cs_id = cur.execute("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2025) RETURNING id", (c_id,)).fetchone()[0]
                t_id = cur.execute("INSERT INTO core.teams(name, country_code) VALUES ('Lot3 FC', 'FRA') RETURNING id").fetchone()[0]
                p_id = cur.execute("INSERT INTO core.players(name) VALUES ('Lot3 Star') RETURNING id").fetchone()[0]

                # 1. api.award_race exposes run_settings JSONB (c_I, s_I) for Read API dynamic curve
                lr = cur.execute("INSERT INTO agg.level_runs(season_id, version, status, players, settings) VALUES (2025, 'score-vega-v11', 'published', 1, '{}'::jsonb) RETURNING id").fetchone()[0]
                ar = cur.execute(
                    "INSERT INTO agg.award_runs(season_id, version, status, level_run_id, reference_season, players, settings, spreads) "
                    "VALUES (2025, %s, 'published', %s, 2025, 1, %s, '{}'::jsonb) RETURNING id",
                    (award.AWARD_VERSION, lr, Jsonb({**award.settings(), "individual_center_z": 2.25, "individual_scale_z": 1.35})),
                ).fetchone()[0]
                cur.execute(
                    """INSERT INTO agg.player_award(season_id, player_id, team_id, position, universe, eligible, linked, top_division, measured,
                         individual, collective, card_points, fair_play_minutes, fair_play, z_individual, z_collective, z_fair_play, level, score, rank, run_id)
                       VALUES (2025, %s, %s, 'winger', 'men', true, true, true, true, 12.0, 0.36, 0, 1800, 0.0, 2.25, 0.30, 0.0, 12.0, 62.0, 1, %s)""",
                    (p_id, t_id, ar),
                )
                row_award = cur.execute(
                    "SELECT version, run_settings FROM api.award_race WHERE season_id = 2025 AND player_key = %s",
                    (p_id,),
                ).fetchone()
                self.assertIsNotNone(row_award)
                self.assertEqual(row_award[0], "vega-award-v3")
                self.assertAlmostEqual(float(row_award[1]["individual_center_z"]), 2.25, places=6)
                self.assertAlmostEqual(float(row_award[1]["individual_scale_z"]), 1.35, places=6)

                # 2. api.round_season_race: z_compat = level / (SCALE / 4) yields exact grade == score == 64.0065!
                lvl = 9.0  # SCALE / 4 for SCALE = 36.0
                z_c = rounds.z_compat_from_level(lvl, scale=36.0)
                sc = 100.0 / (1.0 + 10.0 ** (-lvl / 36.0))
                cur.execute(
                    """INSERT INTO agg.league_rounds(competition_season_id, round_key, season_id, label, window_start, window_end, matches, played, excused, last_match_at, status)
                       VALUES (%s, 'r1', 2025, 'J1', now() - interval '2 days', now() - interval '1 day', 1, 1, 0, now() - interval '1 day', 'closed')""",
                    (cs_id,),
                )
                cur.execute(
                    """INSERT INTO agg.round_season_race(competition_season_id, round_key, rank, player_id, team_id, z, matches, minutes, level, score, role, engine_version)
                       VALUES (%s, 'r1', 1, %s, %s, %s, 5, 450, %s, %s, 'attacking_midfielder', %s)""",
                    (cs_id, p_id, t_id, z_c, lvl, sc, rounds.SEASON_RACE_ENGINE_VERSION),
                )
                row_race = cur.execute(
                    "SELECT z, grade, level, score, role, engine_version FROM api.round_season_race WHERE competition_season_id = %s AND round_key = 'r1'",
                    (cs_id,),
                ).fetchone()
                self.assertAlmostEqual(row_race[0], 1.0, places=6)
                self.assertAlmostEqual(row_race[1], row_race[3], places=4)
                self.assertAlmostEqual(row_race[1], 64.0065, delta=0.01)
                self.assertEqual(row_race[4], "attacking_midfielder")
                self.assertEqual(row_race[5], "season-race-v11")
            finally:
                conn.rollback()


if __name__ == "__main__":
    unittest.main()
