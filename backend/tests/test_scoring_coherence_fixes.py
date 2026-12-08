"""Regression tests for the 6 mathematical & statistical coherence fixes across
Ballon d'Or v3, Score Vega v11, Elo v2, GK Fisher variance, honest engine versions,
atomic Club Elo invalidation (migration 226), and RDS partition pruning."""

from __future__ import annotations

import ast
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from vega import arrival_grades, award, elo_v2, level, open_matchday_restore, power, rounds, unified_engine as ue  # noqa: E402

DSN = os.environ.get("VEGA_V2_LOT0_TEST_DSN") or os.environ.get("DATABASE_URL")


class ScoringMathematicalCoherenceTest(unittest.TestCase):
    """Covers all 6 mathematical & statistical coherence fixes (offline unit + static checks)."""

    def test_fix1_ballon_dor_uses_deterministic_facteur_rivaux_not_end_of_season_monte_carlo(self):
        # Dominant champions must NEVER be penalized below Europa League (0.360) for finishing with high Elo!
        pl_elos = {10: 2020.0, 11: 1950.0, 12: 1920.0, 13: 1880.0, 14: 1860.0}
        bundes_elos = {20: 1970.0, 21: 1930.0, 22: 1840.0, 23: 1830.0, 24: 1790.0}
        l1_elos = {30: 1950.0, 31: 1765.0, 32: 1750.0, 33: 1735.0, 34: 1700.0}
        max_riv = award.max_rivals_reference({100: pl_elos, 200: bundes_elos, 300: l1_elos})

        inputs = {
            "editions": {
                100: (award.LEAGUE, 1826.0, None, None, None, "ENG"),
                200: (award.LEAGUE, 1740.0, None, None, None, "DEU"),
                300: (award.LEAGUE, 1682.0, None, None, None, "FRA"),
                301: (award.NATIONAL_CUP, None, None, "open-cups:FRA:coupe", None, "FRA"),
            },
            "teams": {
                (100, 10): {"played": 38, "matches": 38, "national": False},  # Dominant PL champ
                (200, 20): {"played": 34, "matches": 34, "national": False},  # Leverkusen beating Bayern
                (300, 30): {"played": 34, "matches": 34, "national": False},  # PSG cruising L1
                (300, 31): {"played": 34, "matches": 34, "national": False},  # Monaco upsetting PSG
                (301, 999): {"played": 6, "matches": 6, "national": False},   # Lower-tier D2 cup upset!
            },
            "progress": {100: (380, 380), 200: (306, 306), 300: (306, 306)},
            "ranks": {(100, 10): 1, (200, 20): 1, (300, 30): 1, (300, 31): 1},
            "strongest": 1826.0,
            "country_leagues": {"ENG": 1826.0, "DEU": 1740.0, "FRA": 1682.0},
            "country_club_elos": {"ENG": pl_elos, "DEU": bundes_elos, "FRA": l1_elos},
            "club_leagues": {},
            "league_club_elos": {100: pl_elos, 200: bundes_elos, 300: l1_elos},
            "max_rivals_elo": max_riv,
            "minutes": {
                (100, 10): {1: 3420.0},
                (200, 20): {2: 3060.0},
                (300, 30): {3: 3060.0},
                (300, 31): {4: 3060.0},
                (301, 999): {5: 540.0},
            },
            "honoured": {(301, 999): ("winner", None)},
            "windows": {},
            "seen": set(),
        }
        hs = {h["player"]: h for h in award.honours_of(inputs, {1, 2, 3, 4, 5})}
        pl_val = 0.50 * hs[1]["factor"]
        bundes_val = 0.50 * hs[2]["factor"]
        psg_val = 0.50 * hs[3]["factor"]
        monaco_val = 0.50 * hs[4]["factor"]
        d2_cup_factor = hs[5]["factor"]

        uel = award.COMPETITION_VALUE["europa_league"]  # 0.36
        # Dominant PL champion keeps full 0.500 (> UEL 0.360)
        self.assertAlmostEqual(pl_val, 0.500, places=6)
        # Leverkusen beating Bayern > UEL 0.360
        self.assertGreater(bundes_val, uel)
        # Monaco upsetting PSG > UEL 0.360 > PSG cruising L1
        self.assertGreater(monaco_val, uel)
        self.assertLess(psg_val, uel)
        self.assertGreater(psg_val, 0.25)  # never crushed to 0.11!
        # Lower-tier D2 cup winner faces top-3 D1 clubs INCLUDING PSG (factor == facteur_rivaux(None, l1_elos))
        self.assertAlmostEqual(
            d2_cup_factor,
            award.facteur_rivaux(None, l1_elos, max_rivals_elo=max_riv),
            places=6,
        )
        self.assertGreater(d2_cup_factor, hs[3]["factor"])
        self.assertEqual(award.settings()["league_factor_mode"], "top3_rivals_gaussian")

    def test_fix2_score_vega_live_read_people_of_levels_propagates_league_elo_and_women_1780_gauge(self):
        # End-to-end read() -> people_of() -> levels() WITHOUT mocking people["league_elo"]!
        # Two players with identical raw match stats: one in PL (1826), one in MLS (1521).
        base_stats = {}
        for specs in list(power.OUTFIELD_BLOCKS.values()) + list(level.V10_OUTFIELD_BLOCKS.values()):
            for spec in specs:
                base_stats[spec[0]] = None
                if len(spec) > 3 and spec[3]:
                    base_stats[spec[3]] = None

        def _row(pid, tid, comp_id, own_elo, opp_elo, goals, shots_on, mid):
            return {
                **base_stats,
                "match_id": mid,
                "player_id": pid,
                "team_id": tid,
                "competition_id": comp_id,
                "competition_season_id": comp_id * 10,
                "role": level.CENTRE_FORWARD,
                "position_id": 100,
                "minutes_played": 90,
                "is_starter": True,
                "national": False,
                "delta": 0.0,
                "own_elo": own_elo,
                "opponent_elo": opp_elo,
                "goals": goals,
                "np_goals": goals,
                "assists": 0,
                "xg": 0.8 if goals else 0.1,
                "npxg": 0.8 if goals else 0.1,
                "xa": 0.1,
                "shots": 4 if goals else 1,
                "shots_on_target": shots_on,
                "key_passes": 2 if goals else 0,
                "accurate_passes": 20,
                "accurate_passes_total": 25,
                "touches": 35,
                "tackles": 1,
                "interceptions": 0,
                "clearances": 0,
                "duels_won": 4,
                "duels_total": 7,
                "aerials_won": 1,
                "aerials_total": 2,
                "dribbles_succeeded": 1,
                "dribbles_total": 2,
                "recoveries": 2,
                "dispossessed": 1,
                "fouls_committed": 1,
                "was_fouled": 1,
                "penalties_won": 0,
                "penalties_conceded": 0,
                "own_goals": 0,
                "errors_led_to_goal": 0,
                "goals_prevented": None,
            }

        rows = []
        mid = 1
        # Build 20 matches per player across 4 players: PL+, MLS+, PL-, MLS-, plus 2 women's players at 1500 Elo
        for _ in range(20):
            rows.append(_row(1, 10, 1, 1826.0, 1826.0, 1, 2, mid)); mid += 1   # PL strong (+)
            rows.append(_row(2, 20, 2, 1521.0, 1521.0, 1, 2, mid)); mid += 1   # MLS strong (+)
            rows.append(_row(3, 11, 1, 1826.0, 1826.0, 0, 0, mid)); mid += 1   # PL weak (-)
            rows.append(_row(4, 21, 2, 1521.0, 1521.0, 0, 0, mid)); mid += 1   # MLS weak (-)
            rows.append(_row(5, 30, 3, 1500.0, 1500.0, 1, 2, mid)); mid += 1   # Women top league (+)
            rows.append(_row(6, 31, 3, 1500.0, 1500.0, 0, 0, mid)); mid += 1   # Women top league (-)

        reading = level.read(rows, league_elos={1: 1826.0, 2: 1521.0, 3: 1500.0})
        self.assertIn("league_elo", reading)
        self.assertAlmostEqual(reading["league_elo"][1], 1826.0, places=6)
        self.assertAlmostEqual(reading["league_elo"][2], 1521.0, places=6)
        self.assertAlmostEqual(reading["league_elo"][5], 1500.0, places=6)

        scored = {
            p: {"universe": "women" if p in (5, 6) else "men", "eligible": True, "linked": True}
            for p in (1, 2, 3, 4, 5, 6)
        }
        people = level.people_of(reading, scored)
        # Bug fix regression: people_of MUST propagate league_elo!
        self.assertAlmostEqual(people[1]["league_elo"], 1826.0, places=6)
        self.assertAlmostEqual(people[2]["league_elo"], 1521.0, places=6)

        refs = {
            "lam": {(p, b): 100.0 for p in level.OUTFIELD for b in range(level.NB)},
            "sd": {(p, b): 1.0 for p in level.OUTFIELD for b in range(level.NB)},
            "rho": {(a, b): 0.5 for a in (True, False) for b in range(level.NB)},
            "delta": {(a, b): 0.0 for a in (True, False) for b in range(level.NB)},
            "prices": {p: [level.E * w for w in level.announced(p)] for p in level.OUTFIELD},
            "centres": {"men": {level.CENTRE_FORWARD: 0.0}, "women": {level.CENTRE_FORWARD: 0.0}},
        }
        out = level.levels(reading["cells"], {}, refs, people)
        tau_mls = ue.league_translation(1521.0)
        self.assertGreater(out[1]["blocks"], 0.0)
        self.assertAlmostEqual(out[2]["blocks"] / out[1]["blocks"], tau_mls, places=4)
        # Negative excess is NEVER forgiven by lower league tau
        self.assertLess(out[3]["blocks"], 0.0)
        self.assertAlmostEqual(out[4]["blocks"], out[3]["blocks"], places=6)
        # Women's top league at 1500 Elo is anchored to 1780 (tau == 1.0), NOT penalized by men's tau(1500)=0.508!
        self.assertAlmostEqual(out[5]["blocks"], out[1]["blocks"], places=4)
        self.assertTrue(level.SETTINGS.get("league_translation_live"))

    def test_fix3_mathematical_coherence_bridge_gk_variance_and_no_missing_block_rescaling(self):
        # 3a) Club <-> Nation bridge fallback matches 05 §4.1: 1750 + 0.50 * (R_nat - 1900)
        self.assertAlmostEqual(elo_v2.bridge_elo(2120.0), 1860.0, places=6)  # Spain
        self.assertAlmostEqual(elo_v2.bridge_elo(2050.0), 1825.0, places=6)  # France
        self.assertAlmostEqual(elo_v2.bridge_elo(1850.0), 1725.0, places=6)  # Morocco
        self.assertAlmostEqual(elo_v2.bridge_elo(900.0), 1250.0, places=6)   # San Marino

        # 3b) GK Bernoulli weighted variance uses w^2 * p * (1 - p), NOT w * p * (1 - p)
        shots_garbage = [{"xgot": 0.40, "is_goal": False, "weight": 0.60}]
        shots_final = [{"xgot": 0.40, "is_goal": False, "weight": 1.40}]
        _, v_g = ue.ledger_gk_match(t_m=1.0, shots_on_target=shots_garbage)
        _, v_f = ue.ledger_gk_match(t_m=1.0, shots_on_target=shots_final)
        self.assertAlmostEqual(v_g, (0.60 ** 2) * 0.40 * 0.60, places=9)
        self.assertAlmostEqual(v_f, (1.40 ** 2) * 0.40 * 0.60, places=9)

        # 3c) award.individual stationary_v3 imputes missing blocks at 0.0 without variance-inflating rescaling
        refs = {
            "prices": {level.WINGER: [10.0, 4.0, 2.0, 2.0, 2.0]},
            "sd": {(level.WINGER, b): 1.0 for b in range(5)},
        }
        people = {
            1: {"position": level.WINGER, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True, "measured": True},
            2: {"position": level.WINGER, "universe": "men", "reference": True, "eligible": True, "linked": True, "top_division": True, "measured": True},
        }
        # Player 1 has full coverage with 0.0 on blocks 1..4; Player 2 has None on blocks 1..4 (same block 0 score)
        matches = [
            {"player_id": 1, "team_id": 10, "position": level.WINGER, "minutes": 900.0, "scores": [5.0, 0.0, 0.0, 0.0, 0.0], "stakes": 1.0, "env_elo": 1780.0},
            {"player_id": 2, "team_id": 10, "position": level.WINGER, "minutes": 900.0, "scores": [5.0, None, None, None, None], "stakes": 1.0, "env_elo": 1780.0},
        ]
        res = award.individual({}, refs, people, award_matches=matches, mode="stationary_v3")
        self.assertAlmostEqual(res[1]["individual"], res[2]["individual"], places=9)

    def test_fix4_honest_engine_versions_and_no_dead_import_in_arrival_grades(self):
        self.assertEqual(power.MATCH_GRADE_ENGINE_VERSION, "match-grade-v1")
        self.assertEqual(arrival_grades.ENGINE_VERSION, "match-grade-v1")
        # Ensure arrival_grades no longer imports unused unified_engine
        tree = ast.parse((ROOT / "backend/vega/arrival_grades.py").read_text())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    imported.add(alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name)
        self.assertNotIn("unified_engine", imported)
        # rounds.season_race_enriched uses honest v8 tag; season_race_v11 keeps v11 tag
        enriched = rounds.season_race_enriched(
            [(1, 10, 90, 1.0, "centre_forward")] * 3,
            {10: 3},
        )
        self.assertEqual(enriched[0]["engine_version"], "season-race-v8")
        v11 = rounds.season_race_v11(
            [{"player_id": 1, "team_id": 10, "role": "centre_forward", "matches_20": 3, "minutes": 270.0, "possible_minutes": 270.0, "level": 9.0}]
        )
        self.assertEqual(v11[0]["engine_version"], "season-race-v11")

    def test_fix5_migration_226_club_elo_runs_hygiene_and_wiring(self):
        mig = (ROOT / "backend/sql/226_club_elo_runs.sql").read_text()
        self.assertIn("-- vega:online", mig)
        self.assertIn("SET LOCAL lock_timeout = '3s'", mig)
        self.assertIn("CREATE TABLE IF NOT EXISTS agg.club_elo_runs", mig)
        self.assertNotIn("REFERENCES", mig)
        self.assertIn("226_club_elo_runs.sql", open_matchday_restore.REVIEWED_SCHEMAS)
        worker_src = (ROOT / "backend/vega/worker.py").read_text()
        power_src = (ROOT / "backend/vega/power.py").read_text()
        self.assertIn("agg.club_elo_runs", worker_src)
        self.assertIn("power.CLUB_ELO_VERSION", worker_src)
        self.assertIn("INSERT INTO agg.club_elo_runs", power_src)
        self.assertIn("c.version AS club_version", power_src)

    def test_fix6_award_core_matches_queries_prune_by_season_id(self):
        for name, sql in (
            ("LEAGUE_CLUB_ELOS", award.LEAGUE_CLUB_ELOS),
            ("LEAGUE_POINTS_REMAINING", award.LEAGUE_POINTS_REMAINING),
            ("INTL_TEAM_MATCH_STAKES", award.INTL_TEAM_MATCH_STAKES),
        ):
            self.assertIn("m.season_id = ANY(%(seasons)s)", sql, f"{name} must bind m.season_id for partition pruning")
        award_src = (ROOT / "backend/vega/award.py").read_text()
        self.assertIn("WHERE season_id = ANY(%s) AND competition_season_id = ANY(%s)", award_src)


@unittest.skipUnless(DSN, "PostgreSQL DSN not set")
class ScoringCoherencePgE2ETest(unittest.TestCase):
    """Live PG 18 verification of agg.club_elo_runs atomic invalidation in worker.elo_due & power.stale_rankings."""

    def test_club_elo_version_change_wakes_elo_due(self):
        import psycopg
        from vega import worker

        with psycopg.connect(DSN, autocommit=False) as conn:
            try:
                cur = conn.cursor()
                run_id = cur.execute(
                    "INSERT INTO agg.power_runs(kind, method_version, status, started_at, finished_at) VALUES ('elo', %s, 'published', now(), now()) RETURNING id",
                    (power.METHOD_VERSION,),
                ).fetchone()[0]
                cnt, digest = cur.execute(power.NATION_SET).fetchone()
                cur.execute(
                    "INSERT INTO agg.nation_elo_runs(run_id, version, k, start_date, national_teams, national_teams_md5) VALUES (%s, %s, 30, '2021-07-01', %s, %s)",
                    (run_id, power.NATION_ELO_VERSION, cnt, digest),
                )
                # Missing agg.club_elo_runs row -> elo_due MUST be True!
                self.assertTrue(worker.elo_due(conn))
                # Stale club-elo-v1 version -> elo_due MUST be True!
                cur.execute(
                    "INSERT INTO agg.club_elo_runs(run_id, version, margin_lam, margin_a, margin_b, pooled_home_prior) VALUES (%s, 'club-elo-v1', 0.0, 0.0, 0.0, 0.0)",
                    (run_id,),
                )
                self.assertTrue(worker.elo_due(conn))
                # Matching club-elo-v2 version -> elo_due is False (no pending complementary matches)
                cur.execute("UPDATE agg.club_elo_runs SET version = %s WHERE run_id = %s", (power.CLUB_ELO_VERSION, run_id))
                self.assertFalse(worker.elo_due(conn))
            finally:
                worker._ELO_CLEAN_WATERMARK.clear()
                conn.rollback()


if __name__ == "__main__":
    unittest.main()
