"""Lot D tests: Shadow Score Vega v12 (orthogonal 3-pillar split) & League Levels v5 (Theorem 1 Effective-Resistance)."""

from __future__ import annotations

from datetime import datetime, timezone
import os
import unittest

from vega import league_v5_shadow, lem_sync, level, score_v12_shadow


class ScoreV12AndLeagueV5UnitTest(unittest.TestCase):
    def test_v12_excludes_choice_eb_and_total_epv_and_has_zero_cliff_fallback(self):
        """Strict orthogonal invariants: Choice EB & raw epv_total are ignored; non-LEM players keep exact v11 score."""
        live = [
            {"player_id": 1, "team_id": 10, "position": "centre_forward", "universe": "men", "eligible": True, "linked": True, "minutes": 1800, "own": 4.0, "club": 2.0, "level": 6.0, "score": level.score_from_level(6.0), "rank": 1},
            {"player_id": 2, "team_id": 10, "position": "centre_forward", "universe": "men", "eligible": True, "linked": True, "minutes": 1800, "own": 1.0, "club": 2.0, "level": 3.0, "score": level.score_from_level(3.0), "rank": 2},
            {"player_id": 3, "team_id": 11, "position": "centre_forward", "universe": "men", "eligible": True, "linked": True, "minutes": 1800, "own": 2.5, "club": 1.0, "level": 3.5, "score": level.score_from_level(3.5), "rank": 3},
            {"player_id": 4, "team_id": 10, "position": "goalkeeper", "universe": "men", "eligible": True, "linked": True, "minutes": 1800, "own": 3.0, "club": 2.0, "level": 5.0, "score": level.score_from_level(5.0), "rank": 4},
        ]
        lem_base = {
            1: {"n_actions": 400, "epv_non_shot_arrival_eb_per_100": 0.45, "epv_def_eb_per_100": 0.05, "choice_eb_per_100": 0.01, "total_epv_eb_per_100": 0.50},
            2: {"n_actions": 400, "epv_non_shot_arrival_eb_per_100": 0.10, "epv_def_eb_per_100": 0.02, "choice_eb_per_100": 0.50, "total_epv_eb_per_100": 0.60},
            # Player 3 intentionally has NO LEM coverage -> must keep exact live v11 score!
            4: {"n_actions": 200, "epv_non_shot_arrival_eb_per_100": 0.0, "epv_def_eb_per_100": 0.0, "gk_fisher_info_linear": 6.0, "gk_theta_eb": 0.25},
        }
        lem_mut = {
            pid: dict(v, choice_eb_per_100=999.0, total_epv_eb_per_100=-999.0)
            for pid, v in lem_base.items()
        }
        shots = {
            1: {"n_shots": 40, "plr_xg_sum": 12.0, "goals_sum": 14.0},
            2: {"n_shots": 30, "plr_xg_sum": 6.0, "goals_sum": 5.0},
        }
        out_base, sp = score_v12_shadow.compute_shadow_v12_scores(live, lem_base, shots)
        out_mut, _ = score_v12_shadow.compute_shadow_v12_scores(live, lem_mut, shots)
        by_b = {r["player_id"]: r for r in out_base}
        by_m = {r["player_id"]: r for r in out_mut}
        self.assertEqual(by_b, by_m, "Choice EB and epv_total must have zero effect on Score Vega v12")
        self.assertTrue(by_b[1]["has_lem_coverage"])
        self.assertFalse(by_b[3]["has_lem_coverage"])
        self.assertAlmostEqual(by_b[3]["score_v12"], by_b[3]["live_score_v11"], places=4)
        self.assertEqual(by_b[3]["score_delta"], 0.0)
        self.assertGreater(by_b[1]["score_v12"], by_b[2]["score_v12"])
        self.assertIsNotNone(sp)

    def test_theorem1_effective_resistance_bridge_recovers_gaps_and_shrinks_se(self):
        """Theorem 1 Laplacian solver recovers true league Elo gap, keeps 1780 anchor <=5 Elo, and shrinks R_eff with more links."""
        leagues_v41 = {
            1: {"level_v41": 1820.0, "linked": True, "universe": "men"},
            2: {"level_v41": 1780.0, "linked": True, "universe": "men"},
            3: {"level_v41": 1740.0, "linked": True, "universe": "men"},  # Prior too high; true gap vs league 1 is -180 Elo!
        }
        # Sparse links (2 transfers) vs rich links (30 transfers) between league 3 -> league 1
        sparse_obs = [{"from_comp": 3, "to_comp": 1, "implied_gap_elo": 180.0, "weight": 1.0} for _ in range(2)]
        rich_obs = [{"from_comp": 3, "to_comp": 1, "implied_gap_elo": 180.0, "weight": 1.0} for _ in range(30)]

        sol_sparse, drift_s = league_v5_shadow.solve_effective_resistance_bridge(leagues_v41, sparse_obs)
        sol_rich, drift_r = league_v5_shadow.solve_effective_resistance_bridge(leagues_v41, rich_obs)

        self.assertLessEqual(drift_s, league_v5_shadow.MAX_ANCHOR_DRIFT_ELO)
        self.assertLessEqual(drift_r, league_v5_shadow.MAX_ANCHOR_DRIFT_ELO)
        # More transfer links strictly reduce Effective Resistance & Elo standard error!
        self.assertLess(sol_rich[3]["effective_resistance"], sol_sparse[3]["effective_resistance"])
        self.assertLess(sol_rich[3]["se_elo"], sol_sparse[3]["se_elo"])
        # Rich bridge pulls league 1 - league 3 gap closer to true 180 Elo than sparse prior (80 Elo)
        gap_sparse = sol_sparse[1]["level_v5"] - sol_sparse[3]["level_v5"]
        gap_rich = sol_rich[1]["level_v5"] - sol_rich[3]["level_v5"]
        self.assertGreater(gap_rich, gap_sparse)
        self.assertGreater(gap_rich, 130.0)

    def test_universe_isolation_and_tie_aware_spearman(self):
        # Women's league gauge must stay completely isolated from men's transfer bridge
        leagues = {
            1: {"level_v41": 1820.0, "linked": True, "universe": "men"},
            2: {"level_v41": 1740.0, "linked": True, "universe": "men"},
            10: {"level_v41": 1520.0, "linked": True, "universe": "women"},
        }
        obs = [{"from_comp": 2, "to_comp": 1, "implied_gap_elo": 220.0, "weight": 1.0} for _ in range(15)]
        sol, drift = league_v5_shadow.solve_effective_resistance_bridge(leagues, obs)
        self.assertLessEqual(drift, league_v5_shadow.MAX_ANCHOR_DRIFT_ELO)
        self.assertAlmostEqual(sol[10]["level_v5"], 1520.0, places=3)
        self.assertEqual(sol[10]["delta_elo"], 0.0)
        # Exact tie-aware Spearman
        self.assertEqual(score_v12_shadow._spearman_corr([1.0, 2.0, 2.0, 4.0], [1.0, 2.0, 2.0, 4.0]), 1.0)


DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN") or os.environ.get("VEGA_V2_TEST_DSN")


@unittest.skipUnless(DSN, "Set VEGA_V2_AGG_TEST_DSN or VEGA_V2_TEST_DSN to run Lot D PG 18 E2E tests")
class ScoreV12LeagueV5PgE2ETest(unittest.TestCase):
    def setUp(self):
        from template_base import fresh

        self.db = fresh(DSN)
        self.x = self.db.execute

    def tearDown(self):
        try:
            self.db.execute("DROP SCHEMA IF EXISTS api, ops, agg, core CASCADE")
        finally:
            self.db.close()

    def test_migration_230_shadow_v12_and_league_v5_idempotence(self):
        from psycopg.types.json import Jsonb
        from vega import power
        from vega.store import Store

        Store(self.db).season("2023/2024")
        Store(self.db).season("2024/2025")
        self.x("INSERT INTO core.countries(code, name_fr) VALUES ('ENG', 'Angleterre'), ('FRA', 'France') ON CONFLICT DO NOTHING")
        c1 = self.x("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Premier League', 'ENG', 'league') RETURNING id").fetchone()[0]
        c2 = self.x("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Ligue 1', 'FRA', 'league') RETURNING id").fetchone()[0]
        cs1_23 = self.x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2023) RETURNING id", (c1,)).fetchone()[0]
        cs2_23 = self.x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2023) RETURNING id", (c2,)).fetchone()[0]
        cs1_24 = self.x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2024) RETURNING id", (c1,)).fetchone()[0]
        t_eng1 = self.x("INSERT INTO core.teams(name, country_code) VALUES ('Arsenal', 'ENG') RETURNING id").fetchone()[0]
        t_eng2 = self.x("INSERT INTO core.teams(name, country_code) VALUES ('Chelsea', 'ENG') RETURNING id").fetchone()[0]
        t_fra1 = self.x("INSERT INTO core.teams(name, country_code) VALUES ('Lille', 'FRA') RETURNING id").fetchone()[0]
        t_fra2 = self.x("INSERT INTO core.teams(name, country_code) VALUES ('Lyon', 'FRA') RETURNING id").fetchone()[0]

        self.x(
            "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) VALUES "
            "(%s, 2023, '2024-02-01', 'finished', %s, %s, 2, 1, 'pitchapi'), "
            "(%s, 2023, '2024-02-02', 'finished', %s, %s, 1, 1, 'pitchapi'), "
            "(%s, 2024, '2024-10-01', 'finished', %s, %s, 2, 0, 'pitchapi')",
            (cs1_23, t_eng1, t_eng2, cs2_23, t_fra1, t_fra2, cs1_24, t_eng1, t_eng2),
        )

        # Seed live agg.league_levels (v4.1) and agg.player_level (v11)
        pr_elo = self.x("INSERT INTO agg.power_runs(kind, method_version, status) VALUES ('elo', %s, 'published') RETURNING id", (power.METHOD_VERSION,)).fetchone()[0]
        self.x(
            "INSERT INTO agg.league_levels(competition_id, entry_level, level, teams, links, linked, run_id, universe) VALUES "
            "(%s, 1820, 1820, 20, 40, true, %s, 'men'), (%s, 1740, 1740, 18, 30, true, %s, 'men')",
            (c1, pr_elo, c2, pr_elo),
        )

        p1 = self.x("INSERT INTO core.players(name, position_id) VALUES ('Mover1', 10) RETURNING id").fetchone()[0]
        p2 = self.x("INSERT INTO core.players(name, position_id) VALUES ('Stay2', 10) RETURNING id").fetchone()[0]
        p3 = self.x("INSERT INTO core.players(name, position_id) VALUES ('NoLem3', 10) RETURNING id").fetchone()[0]
        gk1 = self.x("INSERT INTO core.players(name, position_id) VALUES ('Keeper1', 1) RETURNING id").fetchone()[0]

        lr23 = self.x("INSERT INTO agg.level_runs(season_id, version, status, players, settings) VALUES (2023, %s, 'published', 1, %s) RETURNING id", (level.LEVEL_VERSION, Jsonb(level.SETTINGS))).fetchone()[0]
        lr24 = self.x("INSERT INTO agg.level_runs(season_id, version, status, players, settings) VALUES (2024, %s, 'published', 4, %s) RETURNING id", (level.LEVEL_VERSION, Jsonb(level.SETTINGS))).fetchone()[0]
        # Mover1 played in Ligue 1 in 2023 (own=6.0) then moved to Premier League in 2024 (own=2.0) -> implies PL harder!
        self.x(
            "INSERT INTO agg.player_level(season_id, player_id, position, team_id, universe, eligible, linked, minutes, level, own, blocks, starts, club, start_share, club_level, score, rank, position_rank, run_id) VALUES "
            "(2023, %s, 'centre_forward', %s, 'men', true, true, 1800, 7.0, 6.0, 6.0, 0, 1.0, 1.0, 0.2, 65.0, 1, 1, %s), "
            "(2024, %s, 'centre_forward', %s, 'men', true, true, 1800, 4.0, 2.0, 2.0, 0, 2.0, 1.0, 0.5, 58.0, 2, 2, %s), "
            "(2024, %s, 'centre_forward', %s, 'men', true, true, 1800, 6.0, 4.0, 4.0, 0, 2.0, 1.0, 0.5, 62.0, 1, 1, %s), "
            "(2024, %s, 'centre_forward', %s, 'men', true, true, 1800, 3.0, 1.0, 1.0, 0, 2.0, 1.0, 0.5, 55.0, 3, 3, %s), "
            "(2024, %s, 'goalkeeper', %s, 'men', true, true, 1800, 5.0, 3.0, 3.0, 0, 2.0, 1.0, 0.5, 60.0, 4, 1, %s)",
            (p1, t_fra1, lr23, p1, t_eng1, lr24, p2, t_eng1, lr24, p3, t_eng2, lr24, gk1, t_eng1, lr24),
        )

        # Seed Lot B Vega-LEM v3.1 season rows for p1, p2, gk1 (NOT p3 -> zero-cliff fallback!)
        lem_run = self.x("INSERT INTO agg.lem_runs(version, split, status) VALUES (%s, 'prod', 'published') RETURNING id", (lem_sync.MODEL_VERSION,)).fetchone()[0]
        self.x(
            "INSERT INTO agg.player_lem_season(season_id, player_id, source, n_matches, n_actions, arrival_raw_per_100, arrival_eb_per_100, "
            "choice_raw_per_100, choice_eb_per_100, residual_raw_per_100, residual_eb_per_100, total_epv_eb_per_100, "
            "epv_non_shot_arrival_raw_per_100, epv_non_shot_arrival_eb_per_100, epv_def_raw_per_100, epv_def_eb_per_100, "
            "gk_shots_faced, gk_psxg_net, gk_fisher_info_linear, gk_score_var_quad, gk_theta_eb, gk_gsax_eb, run_id) VALUES "
            "(2024, %s, %s, 20, 600, 0.6, 0.55, 0, 0, 0, 0, 0.55, 0.35, 0.32, 0.08, 0.07, 0, NULL, NULL, NULL, NULL, NULL, %s), "
            "(2024, %s, %s, 20, 600, 0.2, 0.18, 0, 0, 0, 0, 0.18, 0.10, 0.08, 0.02, 0.02, 0, NULL, NULL, NULL, NULL, NULL, %s), "
            "(2024, %s, %s, 20, 200, 0.0, 0.0, 0, 0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 50, 4.5, 9.0, 9.0, 0.32, 2.88, %s)",
            (p1, lem_sync.SOURCE_LABEL, lem_run, p2, lem_sync.SOURCE_LABEL, lem_run, gk1, lem_sync.SOURCE_LABEL, lem_run),
        )

        now_t = datetime(2024, 11, 1, 12, 0, tzinfo=timezone.utc)
        sv1 = score_v12_shadow.refresh_shadow(self.db, 2024, now=now_t)
        self.assertEqual(sv1["players_scored"], 4)
        self.assertEqual(sv1["lem_covered_players"], 3)
        xmin_v12_1 = self.x("SELECT xmin::text FROM agg.player_level_v12_shadow WHERE season_id = 2024 AND player_id = %s", (p1,)).fetchone()[0]
        sv2 = score_v12_shadow.refresh_shadow(self.db, 2024, now=now_t)
        self.assertTrue(sv2["reused_run"])
        self.assertEqual(xmin_v12_1, self.x("SELECT xmin::text FROM agg.player_level_v12_shadow WHERE season_id = 2024 AND player_id = %s", (p1,)).fetchone()[0])

        # Verify live agg.player_level untouched
        self.assertAlmostEqual(float(self.x("SELECT score FROM agg.player_level WHERE season_id = 2024 AND player_id = %s", (p1,)).fetchone()[0]), 58.0, places=3)
        rep_v12 = score_v12_shadow.compare_v12_vs_v11(self.db, 2024)
        self.assertEqual(len(rep_v12["top_players"]), 4)
        self.assertEqual(len(rep_v12["top_goalkeepers"]), 1)

        # League Levels v5 shadow + xmin idempotence + zero touch on live agg.league_levels
        lv1 = league_v5_shadow.refresh_shadow(self.db, now=now_t)
        self.assertEqual(lv1["leagues_solved"], 2)
        self.assertEqual(lv1["transfer_edges"], 1)
        self.assertLessEqual(lv1["anchor_drift_elo"], league_v5_shadow.MAX_ANCHOR_DRIFT_ELO)
        xmin_lv1 = self.x("SELECT xmin::text FROM agg.league_levels_v5_shadow WHERE competition_id = %s", (c1,)).fetchone()[0]
        lv2 = league_v5_shadow.refresh_shadow(self.db, now=now_t)
        self.assertTrue(lv2["reused_run"])
        self.assertEqual(xmin_lv1, self.x("SELECT xmin::text FROM agg.league_levels_v5_shadow WHERE competition_id = %s", (c1,)).fetchone()[0])
        self.assertAlmostEqual(float(self.x("SELECT level FROM agg.league_levels WHERE competition_id = %s", (c1,)).fetchone()[0]), 1820.0, places=3)
        rep_lv = league_v5_shadow.compare_league_v5_vs_v41(self.db)
        self.assertEqual(len(rep_lv["leagues"]), 2)

        # Changing a value that alters z-scores with identical player/league counts must mint a new run via
        # content_fingerprint and update changed rows while preserving xmin on untouched rows.
        xmin_p3_before = self.x("SELECT xmin::text FROM agg.player_level_v12_shadow WHERE season_id = 2024 AND player_id = %s", (p3,)).fetchone()[0]
        self.x("UPDATE agg.player_lem_season SET epv_def_eb_per_100 = -0.10 WHERE season_id = 2024 AND player_id = %s", (p1,))
        sv3 = score_v12_shadow.refresh_shadow(self.db, 2024, now=now_t)
        self.assertFalse(sv3["reused_run"])
        self.assertNotEqual(sv3["run_id"], sv1["run_id"])
        self.assertEqual(
            xmin_p3_before,
            self.x("SELECT xmin::text FROM agg.player_level_v12_shadow WHERE season_id = 2024 AND player_id = %s", (p3,)).fetchone()[0],
        )

        self.x("UPDATE agg.player_level SET own = 0.5 WHERE season_id = 2024 AND player_id = %s", (p1,))
        lv3 = league_v5_shadow.refresh_shadow(self.db, now=now_t)
        self.assertFalse(lv3["reused_run"])
        self.assertNotEqual(lv3["run_id"], lv1["run_id"])


if __name__ == "__main__":
    unittest.main()
