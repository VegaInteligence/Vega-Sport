"""Strict TDD tests for #429 / VI-221 (Audit secondary refinements: §4.3, §4.12, §4.17, §4.18)."""
from datetime import date, datetime, timedelta, timezone
from math import sqrt
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    import psycopg
except ImportError:
    psycopg = None

from vega import arrival_grades, power, rounds

DSN = os.environ.get("VEGA_V2_MODELS_TEST_DSN") or os.environ.get("VEGA_V2_TEST_DSN")


class MatchGradeRefinementsTest(unittest.TestCase):
    def _empty_outfield(self, role="centre_back", **overrides):
        row = {"role": role, **{spec[0]: None for b in power.OUTFIELD_BLOCKS.values() for spec in b}}
        row.update(dribbles_total=None, duels_attempted=None, aerials_total=None, accurate_passes_total=None)
        row.update(overrides)
        return row

    def test_ref1_goalkeeper_zero_shots_faced_keeps_neutral_shot_stopping(self):
        refs = {
            ("goalkeeper", "goals_prevented"): (lambda r: 0.0, 0.5),
            ("goalkeeper", "accurate_passes"): (lambda r: 0.8 * r["accurate_passes_total"], 2.0),
        }
        # Clean sheet with 0 shots faced (saves=0, goals_conceded=0, goals_prevented=None):
        # shot_stopping (weight 0.60) MUST stay neutral 0.0 instead of inflating distribution 2.5x.
        row = {
            "role": "goalkeeper", "goals_prevented": None, "high_claims": None, "punches": None,
            "sweeper_actions": None, "accurate_passes": 12, "accurate_passes_total": 10,
            "long_balls_accurate": None, "long_balls_total": None,
            "saves": 0, "goals_conceded": 0,
        }
        scores, c = power.match_contribution(row, refs)
        self.assertIn("shot_stopping", scores)
        self.assertEqual(scores["shot_stopping"], 0.0)
        # distribution z = (12 - 8) / 2 = +2.0; with shot_stopping=0 (0.60) & distribution (0.15):
        # C = (0.60*0 + 0.15*2.0) / (0.60 + 0.15) = 0.40 (vs inflated +2.0 without fix!)
        self.assertAlmostEqual(c, 0.40, places=6)

        # Genuinely unmeasured keeper (saves=None, goals_conceded=None) preserves renormalization.
        unmeasured = dict(row, saves=None, goals_conceded=None)
        scores_u, c_u = power.match_contribution(unmeasured, refs)
        self.assertNotIn("shot_stopping", scores_u)
        self.assertAlmostEqual(c_u, 2.0, places=6)

    def test_ref2_discipline_and_major_error_penalties(self):
        refs = {("centre_back", "tackles"): (lambda r: 2.0, 1.0)}
        clean = self._empty_outfield("centre_back", tackles=3.0)
        _, c_clean = power.match_contribution(clean, refs)
        self.assertAlmostEqual(c_clean, 1.0, places=6)

        _, c_red = power.match_contribution(dict(clean, red_card=1), refs)
        _, c_sy = power.match_contribution(dict(clean, second_yellow=1), refs)
        _, c_og = power.match_contribution(dict(clean, own_goals=1), refs)
        _, c_pen = power.match_contribution(dict(clean, penalties_conceded=1), refs)
        self.assertLess(c_red, c_clean - 0.5)
        self.assertLess(c_sy, c_clean - 0.3)
        self.assertLess(c_og, c_clean - 0.4)
        self.assertLess(c_pen, c_clean - 0.3)
        self.assertLess(c_red, c_sy)
        # PLAYER_MATCHES SQL must project these fields.
        for col in ("own_goals", "penalties_conceded", "goals_conceded", "red_card", "second_yellow"):
            self.assertIn(col, power.PLAYER_MATCHES)

    def test_ref3_block_covariance_normalization_prevents_partial_variance_inflation(self):
        # Independent blocks with variance 1.0 each (cov = I):
        # Full weights (0.45, 0.20, 0.15, 0.10, 0.10) => w^T I w = 0.285
        # Partial subset {finishing} (w_M = 0.45) => w_M^T I w_M = 0.2025
        # Covariance-normalized scale = sqrt(0.285 / 0.2025) ≈ 1.186 vs naive 1/0.45 = 2.222!
        refs = {("centre_forward", "npxg"): (lambda r: 0.5, 0.25)}
        row = self._empty_outfield("centre_forward", npxg=1.0)
        blocks = list(power.WEIGHTS["centre_forward"].keys())
        cov = {"centre_forward": {(a, b): (1.0 if a == b else 0.0) for a in blocks for b in blocks}}
        _, c_naive = power.match_contribution(row, refs)
        _, c_cov = power.match_contribution(row, refs, block_cov=cov)
        self.assertAlmostEqual(c_naive, 2.0, places=6)
        w_full = sum(w * w for w in power.WEIGHTS["centre_forward"].values())
        expected = (0.45 * 2.0) * sqrt(w_full / (0.45 * 0.45))
        self.assertAlmostEqual(c_cov, expected, places=6)
        self.assertLess(c_cov, c_naive)

        # block_covariances helper computes empirical covariance matrix from rows.
        self.assertTrue(hasattr(power, "block_covariances"))
        sample = []
        for i in range(40):
            sample.append(self._empty_outfield(
                "centre_forward", minutes_played=90,
                npxg=0.5 + (0.25 if i % 2 == 0 else -0.25),
                assists=0.25 + (0.5 if i % 3 == 0 else -0.25),
            ))
        refs2 = {
            ("centre_forward", "npxg"): (lambda r: 0.5, 0.25),
            ("centre_forward", "assists"): (lambda r: 0.25, 0.5),
        }
        emp = power.block_covariances(sample, refs2)
        self.assertIn("centre_forward", emp)
        self.assertGreater(emp["centre_forward"][("finishing", "finishing")], 0.0)


class RoundsRefinementsTest(unittest.TestCase):
    def test_ref5_slot_roles_differentiate_dm_and_wb(self):
        self.assertEqual(rounds.SLOT_ROLES["DM"], ("defensive_midfielder",))
        self.assertEqual(rounds.SLOT_ROLES["WB"], ("full_back", "wide_midfielder"))
        self.assertNotIn("central_midfielder", rounds.SLOT_ROLES["DM"])
        self.assertNotIn("winger", rounds.SLOT_ROLES["WB"])

    def test_ref5_double_gameweek_requires_single_match_minutes_gate(self):
        # Two 30-min sub cameos (sum = 60, max_single = 30) MUST NOT pass TEAM_MINUTES=60!
        base = [
            (1, "goalkeeper", 90, 1.0),
            (2, "centre_back", 90, 1.0), (3, "centre_back", 90, 1.0),
            (4, "full_back", 90, 1.0), (5, "full_back", 90, 1.0),
            (6, "defensive_midfielder", 90, 1.0),
            (7, "central_midfielder", 90, 1.0), (8, "central_midfielder", 90, 1.0),
            (9, "winger", 90, 1.0), (10, "winger", 90, 1.0),
            (11, "centre_forward", 90, 0.5),
        ]
        # Candidate 99 has total=60 across two 30-min appearances, z=3.5 -> max_minutes=30!
        # Candidate format supports optional max_minutes (or publish filters before calling team_of_round).
        grades_rows = [
            (101, 1, 10, "goalkeeper", 90, 1.0),
            (101, 2, 10, "centre_back", 90, 1.0), (101, 3, 10, "centre_back", 90, 1.0),
            (101, 4, 10, "full_back", 90, 1.0), (101, 5, 10, "full_back", 90, 1.0),
            (101, 6, 10, "defensive_midfielder", 90, 1.0),
            (101, 7, 10, "central_midfielder", 90, 1.0), (101, 8, 10, "central_midfielder", 90, 1.0),
            (101, 9, 10, "winger", 90, 1.0), (101, 10, 10, "winger", 90, 1.0),
            (101, 11, 10, "centre_forward", 90, 0.5),
            # Player 99 plays 30' in match 101 and 30' in match 102 with huge z=3.5:
            (101, 99, 11, "centre_forward", 30, 3.5),
            (102, 99, 11, "centre_forward", 30, 3.5),
        ]
        cands = rounds.round_candidates(grades_rows)
        formation, _, slots = rounds.team_of_round(cands)
        picked_ids = {s[3][0] for s in slots}
        self.assertIn(11, picked_ids)
        self.assertNotIn(99, picked_ids, "two 30-min cameos must not beat a 90-min starter via summed minutes")


class ArrivalGradesSqlRefinementsTest(unittest.TestCase):
    def test_ref4_arrival_grades_sql_contracts(self):
        self.assertIn("match_id DESC", arrival_grades.LAST_ELO)
        self.assertIn("coalesce(m.kickoff_at", arrival_grades.DUE.lower())


@unittest.skipUnless(DSN and psycopg, "requires disposable local DB and psycopg")
class SecondaryRefinementsDbTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from template_base import fresh
        from vega.store import Store

        cls.db = fresh(DSN)
        with cls.db.transaction():
            Store(cls.db).season("2025/2026")
        x = cls.db.execute
        x("INSERT INTO core.countries(code) VALUES ('FRA'),('INT') ON CONFLICT DO NOTHING")
        x("INSERT INTO core.competitions(id,name,kind,country_code) VALUES (1,'Ligue 1','league','FRA'),(2,'UEFA Euro','cup','INT')")
        x("INSERT INTO core.competition_seasons(id,competition_id,season_id,native_label) VALUES (1,1,2025,'2025/2026'),(2,2,2025,'2025/2026')")
        x("INSERT INTO core.teams(id,name) VALUES (10,'Club A'),(11,'Club B'),(12,'Debut FC')")
        x("INSERT INTO core.players(id,name) VALUES (101,'Opta Mid'),(102,'Opta Mate'),(103,'Pitch Player')")
        x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date,kickoff_at)
             VALUES (1,1,2025,'opta','finished',10,11,2,1,'2025-10-01',NULL),
                    (2,1,2025,'pitchapi','finished',10,11,1,0,'2025-10-08','2025-10-08T19:00:00Z'),
                    (3,2,2025,'opta','not_started',10,11,NULL,NULL,'2025-10-15','2025-10-15T19:00:00Z')""")
        x("""INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,goals,accurate_passes,touches)
             VALUES (2025,1,10,101,90,1,30,45),(2025,1,10,102,90,0,25,35),(2025,2,10,103,90,0,20,30)""")
        # Opta match_actions for match 1 (finished, no PitchAPI heatmap/pass_network/half_stats):
        # 3 actions for player 101: own_third/right (10,10), middle_third/centre (50,50), final_third/left (90,90)
        # Plus a successful pass (type_code=1, outcome_code=1) from 101 -> 102 in period 1, and a bench card (type_code=17) ignored.
        x("""INSERT INTO core.match_actions(season_id,match_id,ordinal,team_id,player_id,x,y,end_x,end_y,type_code,period_code,minute,second,outcome_code)
             VALUES (2025,1,1,10,101,10.0,10.0,40.0,40.0,1,1,5,0,1),
                    (2025,1,2,10,102,40.0,40.0,55.0,50.0,1,1,5,3,1),
                    (2025,1,3,10,101,50.0,50.0,85.0,80.0,1,1,20,0,1),
                    (2025,1,4,10,102,85.0,80.0,90.0,85.0,1,1,20,4,1),
                    (2025,1,5,10,101,90.0,90.0,NULL,NULL,16,2,70,0,1),
                    (2025,1,6,10,101,0.0,0.0,NULL,NULL,17,2,75,0,1)""")
        # PitchAPI 16x12 heatmap for player 103 in match 2: uniform 1 action per cell (192 actions total).
        # Exact geometric thirds MUST give 64 / 64 / 64 (NOT 60 / 72 / 60!).
        cells = [1] * 192
        x("""INSERT INTO core.player_heatmaps(season_id,match_id,player_id,team_id,actions,cells)
             VALUES (2025,2,103,10,192,%s)""", (cells,))
        x("""INSERT INTO agg.power_runs(id,kind,season_id,method_version,status,finished_at,elo_home_advantage)
             VALUES (1,'elo',2025,'elo-v1','published','2025-10-01T00:00:00Z',60)""")

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("DROP SCHEMA IF EXISTS api,ops,agg,core CASCADE")
        cls.db.close()

    def test_ref7_exact_pitch_thirds_and_opta_zones_fallback(self):
        # Uniform 16x12 grid (192 cells): exact thirds = 64, 64, 64!
        row = self.db.execute("SELECT actions, own_third, middle_third, final_third, right_side, centre, left_side FROM api.player_zones(2025::smallint, 103)").fetchone()
        self.assertEqual(row, (192, 64, 64, 64, 64, 64, 64))

        # Opta player 101 without PitchAPI heatmap gets exact thirds/sides from core.match_actions (excluding card type_code=17).
        opta = self.db.execute("SELECT matches, minutes, actions, own_third, middle_third, final_third, right_side, centre, left_side FROM api.player_zones(2025::smallint, 101)").fetchone()
        self.assertEqual(opta, (1, 90, 3, 1, 1, 1, 1, 1, 1))

    def test_ref7_opta_pass_partners_edges_and_halves_fallback(self):
        partners = self.db.execute(
            "SELECT partner_key, given, received, matches FROM api.player_pass_partners WHERE season_id=2025 AND player_key=101"
        ).fetchall()
        self.assertEqual(partners, [(102, 2, 1, 1)])

        edges = self.db.execute(
            "SELECT from_player_id, to_player_id, passes FROM api.team_pass_edges WHERE season_id=2025 AND team_key=10 ORDER BY from_player_id, to_player_id"
        ).fetchall()
        self.assertEqual(edges, [(101, 102, 2), (102, 101, 1)])

        halves = self.db.execute(
            "SELECT period, matches, passes_sum, touches_sum FROM api.player_half_coverage WHERE season_id=2025 AND player_key=101 ORDER BY period"
        ).fetchall()
        self.assertEqual([r[0] for r in halves], ["first_half", "second_half"])
        self.assertEqual(halves[0][2], 2)  # 2 accurate passes in period 1

    def test_ref6_home_importance_recognizes_opta_international_competitions(self):
        # Competition 2 ('UEFA Euro', no PitchAPI key) gets stakes=1.20 instead of 1.0!
        self.db.execute("""INSERT INTO agg.team_power(season_id,team_id,scope,elo,elo_change,matches,rank,run_id)
                           VALUES (2025,10,'clubs',1600,0,10,1,1),(2025,11,'clubs',1600,0,10,2,1)""")
        # level = (1600 - 1400) / 100 = 2.0; balance = 1 - |p_h - p_a|; stakes=1.20 -> weight = 1.20*2.0 + balance > 2.4 + balance_min
        w_euro = self.db.execute("SELECT weight FROM api.home_importance_v2(2025::smallint, ARRAY[3])").fetchone()[0]
        # Same match with stakes=1.0 would have weight = 2.0 + balance; with stakes=1.20 it gains +0.40!
        bal = 1 - abs(2 / (1 + 10 ** (-60 / 400)) - 1)
        self.assertAlmostEqual(w_euro, 1.20 * 2.0 + bal, places=4)

    def test_ref4_arrival_grades_elo_debut_seed_and_null_kickoff(self):
        # Debut club 12 has no agg.team_elo; league 1 has level 1620.0 -> _elo seeds 1620.0 (and works with kickoff_at IS NULL!)
        self.db.execute("""INSERT INTO agg.league_levels(competition_id,universe,entry_level,level,teams,links,linked,run_id)
                           VALUES (1,'men',1600.0,1620.0,18,10,true,1)""")
        self.db.execute("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date,kickoff_at)
                           VALUES (4,1,2025,'opta','finished',10,12,1,1,'2025-10-12',NULL)""")
        rows = [{"team_id": 10, "own_elo": None, "opponent_elo": None}, {"team_id": 12, "own_elo": None, "opponent_elo": None}]
        arrival_grades._elo(self.db, 4, rows)
        self.assertAlmostEqual(rows[0]["opponent_elo"], 1620.0, places=2)
        self.assertAlmostEqual(rows[1]["own_elo"], 1620.0, places=2)


if __name__ == "__main__":
    unittest.main()
