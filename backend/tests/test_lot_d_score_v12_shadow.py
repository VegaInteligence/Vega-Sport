"""Lot D tests: Shadow Score Vega v12 (zero-cliff, variance-preserving orthogonal innovation)."""

from __future__ import annotations

from datetime import datetime, timezone
import os
import unittest

import numpy as np

from vega import ctthssm, lem_sync, level, score_v12_shadow


class ScoreV12UnitTest(unittest.TestCase):
    def test_innovation_zero_cliff_variance_preservation_and_role_mapping(self):
        """Arbitrage #3 theorems: zero mean shift, orthogonality, Var(v12) >= Var(v11), and level.ROLE mapping."""
        # Mix winger, attacking_midfielder, and wide_midfielder -> all map to role_group='winger' via level.ROLE (G-4)
        positions = [
            "winger", "attacking_midfielder", "wide_midfielder",
            "winger", "attacking_midfielder", "winger", "winger",
        ]
        owns = [5.0, 2.0, 3.5, 1.0, 4.2, 2.8, 3.0]
        live = []
        raw_sorted = sorted(range(len(owns)), key=lambda i: (-(owns[i] + 2.0), i + 1))
        rank_of = {i: r for r, i in enumerate(raw_sorted, start=1)}
        pos_seen: dict[str, int] = {}
        pos_rank_of: dict[int, int] = {}
        for i in raw_sorted:
            pos_seen[positions[i]] = pos_seen.get(positions[i], 0) + 1
            pos_rank_of[i] = pos_seen[positions[i]]

        for i in range(len(owns)):
            lvl = owns[i] + 2.0
            live.append({
                "player_id": i + 1, "team_id": 10, "position": positions[i], "universe": "men",
                "eligible": True, "linked": True, "minutes": 1800.0,
                "own": owns[i], "club": 2.0, "level": lvl,
                "score": level.score_from_level(lvl),
                "rank": rank_of[i], "position_rank": pos_rank_of[i],
            })

        # Players 1..6 have LEM-VAEP + CT-THSSM A0 (player 2 is massively stronger in LEM+A0 than in v11!);
        # Player 7 has NO LEM coverage -> exact zero-cliff fallback!
        vaep_vals = {1: 0.40, 2: 0.95, 3: 0.35, 4: 0.15, 5: 0.50, 6: 0.25}
        ct_vals = {
            ("men", 1): {"mu_off": 0.10, "mu_def": 0.05, "impact": 0.15},
            ("men", 2): {"mu_off": 0.45, "mu_def": 0.20, "impact": 0.65},
            ("men", 3): {"mu_off": 0.08, "mu_def": 0.02, "impact": 0.10},
            ("men", 4): {"mu_off": -0.15, "mu_def": -0.05, "impact": -0.20},
            ("men", 5): {"mu_off": 0.18, "mu_def": 0.05, "impact": 0.23},
            ("men", 6): {"mu_off": -0.02, "mu_def": -0.02, "impact": -0.04},
        }
        lem_base = {
            pid: {
                "n_spadl_actions": 450,
                "lem_vaep_eb_per_100": v,
                "choice_eb_per_100": 0.01,
                "total_epv_eb_per_100": 0.50,
                "arrival_eb_per_100": 0.20,
                "epv_def_eb_per_100": 0.05,
            }
            for pid, v in vaep_vals.items()
        }
        lem_mut = {
            pid: dict(v, choice_eb_per_100=999.0, total_epv_eb_per_100=-999.0, arrival_eb_per_100=-500.0, epv_def_eb_per_100=500.0)
            for pid, v in lem_base.items()
        }

        out_base, sp_base = score_v12_shadow.compute_shadow_v12_scores(live, lem_base, ct_vals)
        out_mut, _ = score_v12_shadow.compute_shadow_v12_scores(live, lem_mut, ct_vals)
        by_b = {r["player_id"]: r for r in out_base}
        by_m = {r["player_id"]: r for r in out_mut}
        self.assertEqual(by_b, by_m, "Choice EB, epv_total, arrival_eb, and epv_def must have zero effect on Score v12")

        # Uncovered player 7 keeps exact v11 score & zero delta
        self.assertFalse(by_b[7]["has_lem_coverage"])
        self.assertAlmostEqual(by_b[7]["score_v12"], by_b[7]["live_score_v11"], places=4)
        self.assertEqual(by_b[7]["score_delta"], 0.0)

        # Algebraic innovation invariants across covered cohort (pids 1..6)
        cov_v11 = np.array([owns[pid - 1] for pid in range(1, 7)], dtype=np.float64)
        cov_v12 = np.array([by_b[pid]["own_v12"] for pid in range(1, 7)], dtype=np.float64)
        cov_inn = np.array([by_b[pid]["innovation_z"] for pid in range(1, 7)], dtype=np.float64)
        self.assertAlmostEqual(float(np.mean(cov_v12 - cov_v11)), 0.0, places=5)
        self.assertAlmostEqual(float(np.mean((cov_v11 - np.mean(cov_v11)) * cov_inn)), 0.0, places=4)
        self.assertGreaterEqual(float(np.var(cov_v12)), float(np.var(cov_v11)) - 1e-10)
        # Player 2 (under-rated in v11 vs top LEM-VAEP + CT-THSSM A0) strictly gains in v12
        self.assertGreater(by_b[2]["own_v12"], owns[1])
        self.assertIsNotNone(sp_base["men"])

    def test_all_fallback_exact_rank_parity_with_level_py(self):
        """A-17: Ranking strictly by (-level_v12, player_id) yields rank_delta == 0 identically on all-fallback runs."""
        # Include ineligible/unlinked player with HIGHER level than eligible player (as in agg.player_level!)
        live = [
            {"player_id": 10, "team_id": 1, "position": "centre_forward", "universe": "men", "eligible": False, "linked": True, "minutes": 400.0, "own": 8.0, "club": 1.0, "level": 9.0, "score": level.score_from_level(9.0), "rank": 1, "position_rank": 1},
            {"player_id": 20, "team_id": 1, "position": "centre_forward", "universe": "men", "eligible": True, "linked": True, "minutes": 1800.0, "own": 5.0, "club": 1.0, "level": 6.0, "score": level.score_from_level(6.0), "rank": 2, "position_rank": 2},
            {"player_id": 30, "team_id": 2, "position": "goalkeeper", "universe": "men", "eligible": True, "linked": False, "minutes": 1800.0, "own": 4.0, "club": 1.0, "level": 5.0, "score": level.score_from_level(5.0), "rank": 3, "position_rank": 1},
            {"player_id": 40, "team_id": 2, "position": "goalkeeper", "universe": "men", "eligible": True, "linked": True, "minutes": 1800.0, "own": 2.0, "club": 1.0, "level": 3.0, "score": level.score_from_level(3.0), "rank": 4, "position_rank": 2},
        ]
        out, _ = score_v12_shadow.compute_shadow_v12_scores(live, {}, {})
        for row in out:
            self.assertFalse(row["has_lem_coverage"])
            self.assertEqual(row["rank_delta"], 0)
            self.assertEqual(row["position_rank_v12"], row["live_position_rank_v11"])
            self.assertEqual(row["score_delta"], 0.0)
        # Tie-aware Spearman & CLI DSN helper
        self.assertEqual(score_v12_shadow._spearman_corr([1.0, 2.0, 2.0, 4.0], [1.0, 2.0, 2.0, 4.0]), 1.0)
        self.assertEqual(score_v12_shadow._resolve_dsn("postgresql://unit-test"), "postgresql://unit-test")


DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN") or os.environ.get("VEGA_V2_TEST_DSN")


@unittest.skipUnless(DSN, "Set VEGA_V2_AGG_TEST_DSN or VEGA_V2_TEST_DSN to run Lot D PG 18 E2E tests")
class ScoreV12PgE2ETest(unittest.TestCase):
    def setUp(self):
        from template_base import fresh

        self.db = fresh(DSN)
        self.x = self.db.execute

    def tearDown(self):
        try:
            self.db.execute("DROP SCHEMA IF EXISTS api, ops, agg, core CASCADE")
        finally:
            self.db.close()

    def test_migration_230_score_v12_shadow_innovation_xmin_and_reports(self):
        from psycopg.types.json import Jsonb
        from vega.store import Store

        Store(self.db).season("2024/2025")
        self.x("INSERT INTO core.countries(code, name_fr) VALUES ('ENG', 'Angleterre') ON CONFLICT DO NOTHING")
        t1 = self.x("INSERT INTO core.teams(name, country_code) VALUES ('Arsenal', 'ENG') RETURNING id").fetchone()[0]

        # Seed 6 centre_forwards (5 covered + 1 uncovered) and 5 covered goalkeepers
        fw_pids = [
            self.x("INSERT INTO core.players(name, position_id) VALUES (%s, 3) RETURNING id", (f"FW{i}",)).fetchone()[0]
            for i in range(6)
        ]
        gk_pids = [
            self.x("INSERT INTO core.players(name, position_id) VALUES (%s, 11) RETURNING id", (f"GK{i}",)).fetchone()[0]
            for i in range(5)
        ]

        lr24 = self.x(
            "INSERT INTO agg.level_runs(season_id, version, status, players, settings) VALUES (2024, %s, 'published', 11, %s) RETURNING id",
            (level.LEVEL_VERSION, Jsonb(level.SETTINGS)),
        ).fetchone()[0]

        all_seed = []
        for idx, pid in enumerate(fw_pids):
            own = 6.0 - 0.8 * idx
            all_seed.append((pid, "centre_forward", own, own + 2.0))
        for idx, pid in enumerate(gk_pids):
            own = 5.0 - 0.7 * idx
            all_seed.append((pid, "goalkeeper", own, own + 2.0))
        all_seed.sort(key=lambda x: (-x[3], x[0]))
        pos_cnt: dict[str, int] = {}
        for rk, (pid, pos, own, lvl) in enumerate(all_seed, start=1):
            pos_cnt[pos] = pos_cnt.get(pos, 0) + 1
            self.x(
                "INSERT INTO agg.player_level(season_id, player_id, position, team_id, universe, eligible, linked, minutes, "
                "level, own, blocks, starts, club, start_share, club_level, score, rank, position_rank, run_id) "
                "VALUES (2024, %s, %s, %s, 'men', true, true, 1800, %s, %s, %s, 0, 2.0, 1.0, 0.5, %s, %s, %s, %s)",
                (pid, pos, t1, lvl, own, own, level.score_from_level(lvl), rk, pos_cnt[pos], lr24),
            )

        # Seed BOTH A3 (must be ignored!) and MV-free A0 (must be bound!) + Lot B LEM run
        self.x(
            "INSERT INTO agg.ctthssm_runs(version, arm_name, universe, status, as_of_date) VALUES (%s, %s, 'men', 'published', '2024-11-01')",
            (ctthssm.MODEL_VERSION, ctthssm.A3_ARM_NAME),
        )
        ct_run = self.x(
            "INSERT INTO agg.ctthssm_runs(version, arm_name, universe, status, as_of_date) VALUES (%s, %s, 'men', 'published', '2024-11-01') RETURNING id",
            (ctthssm.MODEL_VERSION, ctthssm.A0_ARM_NAME),
        ).fetchone()[0]
        lem_run = self.x("INSERT INTO agg.lem_runs(version, split, status) VALUES (%s, 'prod', 'published') RETURNING id", (lem_sync.MODEL_VERSION,)).fetchone()[0]

        for idx, pid in enumerate(fw_pids[:5]):  # FW5 intentionally uncovered -> zero-cliff fallback!
            vaep = 0.90 if idx == 4 else (0.20 + 0.12 * idx)
            self.x(
                "INSERT INTO agg.player_lem_season(season_id, player_id, source, n_matches, n_actions, arrival_raw_per_100, arrival_eb_per_100, "
                "choice_raw_per_100, choice_eb_per_100, residual_raw_per_100, residual_eb_per_100, total_epv_eb_per_100, "
                "epv_non_shot_arrival_raw_per_100, epv_non_shot_arrival_eb_per_100, epv_def_raw_per_100, epv_def_eb_per_100, "
                "n_spadl_actions, lem_vaep_raw_per_100, lem_vaep_eb_per_100, run_id) "
                "VALUES (2024, %s, %s, 20, 600, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 400, %s, %s, %s)",
                (pid, lem_sync.SOURCE_LABEL, vaep, vaep, lem_run),
            )
            self.x(
                "INSERT INTO agg.ctthssm_player_states(run_id, player_id, last_team_id, mu_off, mu_def, sd_off, sd_def, last_squad_date) "
                "VALUES (%s, %s, %s, %s, 0.05, 0.15, 0.15, '2024-11-01')",
                (ct_run, pid, t1, 0.40 if idx == 4 else (0.05 * idx)),
            )
        for idx, pid in enumerate(gk_pids):
            th = 0.35 if idx == 4 else (-0.10 + 0.08 * idx)
            self.x(
                "INSERT INTO agg.player_lem_season(season_id, player_id, source, n_matches, n_actions, arrival_raw_per_100, arrival_eb_per_100, "
                "choice_raw_per_100, choice_eb_per_100, residual_raw_per_100, residual_eb_per_100, total_epv_eb_per_100, "
                "epv_non_shot_arrival_raw_per_100, epv_non_shot_arrival_eb_per_100, epv_def_raw_per_100, epv_def_eb_per_100, "
                "gk_shots_faced, gk_psxg_net, gk_fisher_info_linear, gk_score_var_quad, gk_theta_eb, gk_gsax_eb, run_id) "
                "VALUES (2024, %s, %s, 20, 200, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 50, 3.0, 9.0, 9.0, %s, 2.0, %s)",
                (pid, lem_sync.SOURCE_LABEL, th, lem_run),
            )
            self.x(
                "INSERT INTO agg.ctthssm_player_states(run_id, player_id, last_team_id, mu_off, mu_def, sd_off, sd_def, last_squad_date) "
                "VALUES (%s, %s, %s, 0.0, %s, 0.15, 0.15, '2024-11-01')",
                (ct_run, pid, t1, 0.30 if idx == 4 else (0.04 * idx)),
            )

        now_t = datetime(2024, 11, 1, 12, 0, tzinfo=timezone.utc)
        sv1 = score_v12_shadow.refresh_shadow(self.db, 2024, now=now_t)
        self.assertEqual(sv1["ctthssm_run_id"], ct_run)  # Strictly MV-free A0 arm!
        self.assertEqual(sv1["players_scored"], 11)
        self.assertEqual(sv1["lem_covered_players"], 10)

        xmin_fw0_1 = self.x("SELECT xmin::text FROM agg.player_level_v12_shadow WHERE season_id = 2024 AND player_id = %s", (fw_pids[0],)).fetchone()[0]
        sv2 = score_v12_shadow.refresh_shadow(self.db, 2024, now=now_t)
        self.assertTrue(sv2["reused_run"])
        self.assertEqual(xmin_fw0_1, self.x("SELECT xmin::text FROM agg.player_level_v12_shadow WHERE season_id = 2024 AND player_id = %s", (fw_pids[0],)).fetchone()[0])

        # ON DELETE RESTRICT protects shadow rows from accidental run deletion
        with self.assertRaises(Exception):
            with self.db.transaction():
                self.x("DELETE FROM agg.level_v12_shadow_runs WHERE id = %s", (sv1["run_id"],))

        # Verify GK compare report uses like-for-like position ranks (A-18: rank_v11 <= 5, NOT overall rank 1..11!)
        rep = score_v12_shadow.compare_v12_vs_v11(self.db, 2024)
        self.assertEqual(len(rep["top_players"]), 11)
        self.assertEqual(len(rep["top_goalkeepers"]), 5)
        for gk_row in rep["top_goalkeepers"]:
            self.assertLessEqual(gk_row["rank_v11"], 5)
            self.assertEqual(gk_row["rank_delta"], gk_row["rank_v11"] - gk_row["rank_v12"])

        # Updating LEM-VAEP on FW0 mints a new run and leaves uncovered FW5 xmin untouched
        xmin_fw5_before = self.x("SELECT xmin::text FROM agg.player_level_v12_shadow WHERE season_id = 2024 AND player_id = %s", (fw_pids[5],)).fetchone()[0]
        self.x("UPDATE agg.player_lem_season SET lem_vaep_eb_per_100 = 0.05 WHERE season_id = 2024 AND player_id = %s", (fw_pids[0],))
        sv3 = score_v12_shadow.refresh_shadow(self.db, 2024, now=now_t)
        self.assertFalse(sv3["reused_run"])
        self.assertNotEqual(sv3["run_id"], sv1["run_id"])
        self.assertEqual(
            xmin_fw5_before,
            self.x("SELECT xmin::text FROM agg.player_level_v12_shadow WHERE season_id = 2024 AND player_id = %s", (fw_pids[5],)).fetchone()[0],
        )

        # Removing FW5 from agg.player_level prunes stale shadow row (M-12)
        self.x("DELETE FROM agg.player_level WHERE season_id = 2024 AND player_id = %s", (fw_pids[5],))
        sv4 = score_v12_shadow.refresh_shadow(self.db, 2024, now=now_t)
        self.assertEqual(sv4["players_scored"], 10)
        self.assertEqual(
            self.x("SELECT count(*) FROM agg.player_level_v12_shadow WHERE season_id = 2024 AND player_id = %s", (fw_pids[5],)).fetchone()[0],
            0,
        )


if __name__ == "__main__":
    unittest.main()
