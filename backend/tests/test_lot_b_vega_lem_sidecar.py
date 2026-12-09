"""Lot B (Model 1) tests: Vega-LEM v3.1 sidecar RDS schema, linear-Fisher PSxG EB, and Parquet sync."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from vega import lem_sync


def _max_temp_written_blocks(plan: dict) -> int:
    cur = int(plan.get("Temp Written Blocks", 0) or 0)
    for child in plan.get("Plans") or ():
        cur = max(cur, _max_temp_written_blocks(child))
    return cur


class LemSyncMathAndParquetTest(unittest.TestCase):
    def test_linear_fisher_gk_unbiased_across_context_weights(self):
        """PR #487 erratum invariant: weighted linear Fisher sensitivity keeps theta unbiased across w=0.60/1.00/1.40."""
        theta_true = 0.25
        ps = np.array([0.20, 0.35, 0.50, 0.30, 0.45, 0.25], dtype=np.float64)
        # Expected goals under linear Fisher model: E[p_s - g_s] = theta * p_s * (1 - p_s)
        expected_g = ps - theta_true * ps * (1.0 - ps)
        for w_val in (0.60, 1.00, 1.40):
            ws = np.full_like(ps, w_val)
            st = lem_sync.compute_gk_sufficient_stats(ps, expected_g, weights=ws)
            theta_hat = st["gk_psxg_net"] / st["gk_fisher_info_linear"]
            self.assertAlmostEqual(theta_hat, theta_true, places=10, msg=f"Biased at w={w_val}")
            # Quadratic variance scales as w^2 while linear sensitivity scales as w
            self.assertAlmostEqual(st["gk_score_var_quad"] / st["gk_fisher_info_linear"], w_val, places=10)

    def test_dersimonian_laird_gk_eb_shrinkage_monotonic(self):
        gk_stats = {
            f"gk_{i}": {
                "n_shots_faced": 40,
                "gk_psxg_net": (0.4 * (i - 5)),
                "gk_fisher_info_linear": 8.0,
                "gk_score_var_quad": 8.0,
            }
            for i in range(11)
        }
        gk_stats["small_sample"] = {
            "n_shots_faced": 5,
            "gk_psxg_net": 1.0,
            "gk_fisher_info_linear": 1.0,
            "gk_score_var_quad": 1.0,
        }
        gk_stats["large_sample"] = {
            "n_shots_faced": 100,
            "gk_psxg_net": 20.0,
            "gk_fisher_info_linear": 20.0,
            "gk_score_var_quad": 20.0,
        }
        prior = lem_sync.fit_gk_psxg_eb_prior(gk_stats)
        self.assertGreater(prior["tau2"], 0.0)
        eb = lem_sync.apply_gk_psxg_eb(gk_stats, prior)
        # Same raw rate (+1.0), large sample shrinks strictly less toward prior mean than small sample
        self.assertGreater(eb["large_sample"]["shrinkage_weight"], eb["small_sample"]["shrinkage_weight"])
        self.assertGreater(eb["large_sample"]["theta_eb"], eb["small_sample"]["theta_eb"])

    def test_parquet_bundle_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            pq.write_table(pa.Table.from_pylist([
                {
                    "match_id": "opta_m1", "event_id": "ev_1", "player_id": "opta_p1", "team_id": "opta_t1",
                    "gk_player_id": "opta_gk1", "is_goal": True, "is_on_target": True, "is_blocked": False,
                    "is_penalty": False, "has_valid_xy": True, "has_gm_yz": True, "gk_ambiguous": False,
                    "xg_lem_v31": 0.42, "xg_lgbm_v31": 0.40, "xg_stack_v31": 0.41,
                    "psxg_lem_v31": 0.65, "psxg_place_v31": 0.63, "psxg_lgbm_v31": 0.64, "psxg_stack_v31": 0.64,
                }
            ]), d / "phase2_shots_dev2.parquet", compression="zstd")
            pq.write_table(pa.Table.from_pylist([
                {
                    "split": "dev2", "match_id": "opta_m1", "match_date": "2026-02-01", "player_id": "opta_p1",
                    "n_actions": 45, "epv_total": 0.35, "epv_arrival": 0.25, "epv_choice": 0.05,
                    "epv_residual": 0.05, "epv_non_shot_arrival": 0.14, "epv_def": 0.04,
                }
            ]), d / "player_match_v31_dev2.parquet", compression="zstd")
            bundle = lem_sync.load_parquet_bundle(d, "dev2")
            self.assertEqual(len(bundle["shots"]), 1)
            self.assertEqual(len(bundle["player_match"]), 1)
            self.assertEqual(bundle["gk_match"], [])

    def test_ambiguous_multiseason_player_eb_rejected_without_explicit_season(self):
        """Codex #4858087718: reject multi-season player_eb lacking season_id unless season_override is passed."""

        class _FakeResult:
            def __init__(self, rows):
                self._rows = rows

            def fetchall(self):
                return self._rows

            def fetchone(self):
                return self._rows[0] if self._rows else None

        class _FakeConn:
            def execute(self, sql, params=None):
                if "entity_type = 'match'" in sql:
                    return _FakeResult([("om_23", 101, 2023), ("om_24", 102, 2024)])
                if "entity_type = 'player'" in sql:
                    return _FakeResult([("op_1", 7)])
                if "entity_type = 'team'" in sql:
                    return _FakeResult([])
                return _FakeResult([])

        bundle = {
            "player_match": [
                {"match_id": "om_23", "player_id": "op_1", "n_actions": 30, "epv_total": 0.2, "epv_arrival": 0.1,
                 "epv_choice": 0.05, "epv_residual": 0.05, "epv_non_shot_arrival": 0.05, "epv_def": 0.02},
                {"match_id": "om_24", "player_id": "op_1", "n_actions": 35, "epv_total": 0.3, "epv_arrival": 0.2,
                 "epv_choice": 0.05, "epv_residual": 0.05, "epv_non_shot_arrival": 0.08, "epv_def": 0.03},
            ],
            "player_eb": [
                {"player_id": "op_1", "n_matches": 2, "n_actions": 65, "arrival_eb_per_100": 0.4},
            ],
        }
        with self.assertRaisesRegex(ValueError, "Ambiguous multi-season"):
            lem_sync.ingest_lem_bundle(_FakeConn(), bundle, split="prod")


DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN") or os.environ.get("VEGA_V2_TEST_DSN")


@unittest.skipUnless(DSN, "Set VEGA_V2_AGG_TEST_DSN or VEGA_V2_TEST_DSN to run Lot B PG 18 E2E tests")
class LemSyncPgE2ETest(unittest.TestCase):
    def setUp(self):
        from template_base import fresh

        self.db = fresh(DSN)
        self.x = self.db.execute

    def tearDown(self):
        try:
            self.db.execute("DROP SCHEMA IF EXISTS api, ops, agg, core CASCADE")
        finally:
            self.db.close()

    def test_migration_228_ingest_redirect_xmin_idempotence_and_compare(self):
        from vega.store import Store

        Store(self.db).season("2024/2025")
        self.x("INSERT INTO core.countries(code, name_fr) VALUES ('ENG', 'Angleterre') ON CONFLICT DO NOTHING")
        comp = self.x("INSERT INTO core.competitions(name, country_code, kind) VALUES ('Premier League', 'ENG', 'league') RETURNING id").fetchone()[0]
        cs = self.x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2024) RETURNING id", (comp,)).fetchone()[0]
        t1 = self.x("INSERT INTO core.teams(name, country_code) VALUES ('Arsenal', 'ENG') RETURNING id").fetchone()[0]
        t2 = self.x("INSERT INTO core.teams(name, country_code) VALUES ('Chelsea', 'ENG') RETURNING id").fetchone()[0]

        # Canonical player + merged duplicate player to test merged_into resolution!
        p_canon = self.x("INSERT INTO core.players(name, position_id) VALUES ('Saka', 10) RETURNING id").fetchone()[0]
        p_dup = self.x("INSERT INTO core.players(name, position_id, merged_into) VALUES ('Saka Dup', 10, %s) RETURNING id", (p_canon,)).fetchone()[0]
        gk1 = self.x("INSERT INTO core.players(name, position_id) VALUES ('Raya', 1) RETURNING id").fetchone()[0]
        m1 = self.x(
            "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) "
            "VALUES (%s, 2024, '2024-10-05', 'finished', %s, %s, 2, 1, 'opta') RETURNING id",
            (cs, t1, t2),
        ).fetchone()[0]
        self.x(
            "INSERT INTO core.shots(season_id, match_id, team_id, shot_no, provider_shot_key, period, minute, player_id, keeper_id, x, y, xg, outcome) "
            "VALUES (2024, %s, %s, 1, 'ev_101', 'first_half', 22, %s, %s, 94.0, 34.0, 0.30, 'goal')",
            (m1, t1, p_canon, gk1),
        )
        # Seed live xg-v3 so compare_lem_shadow() can join without mutating agg.shot_xg
        xm_id = self.x(
            "INSERT INTO agg.xg_models(version, shots, goals, penalty, intercept, angle, distance, distance_sq, angle_distance, "
            "header, other_body, from_corner, set_piece, fast_break, free_kick, throw_in, individual_play, header_distance, log_distance) "
            "VALUES ('xg-v3', 20000, 2200, 0.78, 0, 1, -0.1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0) RETURNING id"
        ).fetchone()[0]
        self.x("INSERT INTO agg.shot_xg(season_id, match_id, shot_no, xg, model_id) VALUES (2024, %s, 1, 0.28, %s)", (m1, xm_id))

        # Wire Opta provider_ids (pointing opta_p_dup to p_dup so merged_into -> p_canon is exercised!)
        self.x(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES "
            "('match', 'opta', 'om_1', %s, true), ('team', 'opta', 'ot_1', %s, true), ('team', 'opta', 'ot_2', %s, true), "
            "('player', 'opta', 'op_saka', %s, true), ('player', 'opta', 'op_raya', %s, true)",
            (m1, t1, t2, p_dup, gk1),
        )

        bundle = {
            "shots": [{
                "match_id": "om_1", "event_id": "ev_101", "player_id": "op_saka", "team_id": "ot_1", "gk_player_id": "op_raya",
                "is_goal": True, "is_on_target": True, "is_blocked": False, "is_penalty": False,
                "has_valid_xy": True, "has_gm_yz": True, "gk_ambiguous": False,
                "xg_lem_v31": 0.44, "xg_lgbm_v31": 0.42, "xg_stack_v31": 0.43,
                "psxg_lem_v31": 0.70, "psxg_place_v31": 0.68, "psxg_lgbm_v31": 0.69, "psxg_stack_v31": 0.69,
            }],
            "player_match": [{
                "match_id": "om_1", "player_id": "op_saka", "n_actions": 62,
                "epv_total": 0.55, "epv_arrival": 0.42, "epv_choice": 0.08, "epv_residual": 0.05,
                "epv_non_shot_arrival": 0.19, "epv_def": 0.03,
            }],
            "gk_match": [{
                "match_id": "om_1", "gk_player_id": "op_raya", "n_shots_faced": 4, "n_goals_conceded": 1,
                "psxg_sum": 1.65, "gk_psxg_net": 0.65, "gk_fisher_info_linear": 0.92, "gk_score_var_quad": 0.92,
            }],
            "team_match": [{
                "match_id": "om_1", "team_id": "ot_1", "opponent_team_id": "ot_2", "is_home": True,
                "v10_mean": 0.042, "delta_k": 0.31, "epv_sum": 1.40, "epv_diff": 0.69,
                "goals_for": 2, "goals_against": 1, "xg_for": 1.85, "xg_against": 0.95, "psxg_conceded": 1.65,
            }],
            "player_eb": [{
                "player_id": "op_saka", "n_matches": 1, "n_actions": 62,
                "arrival_raw_per_100": 0.68, "arrival_eb_per_100": 0.52,
                "choice_raw_per_100": 0.12, "choice_eb_per_100": 0.04,
                "residual_raw_per_100": 0.08, "residual_eb_per_100": 0.02,
                "epv_non_shot_arrival_raw_per_100": 0.31, "epv_non_shot_arrival_eb_per_100": 0.24,
                "epv_def_raw_per_100": 0.05, "epv_def_eb_per_100": 0.04,
            }],
        }

        now_t = datetime(2024, 10, 6, 12, 0, tzinfo=timezone.utc)
        res1 = lem_sync.ingest_lem_bundle(self.db, bundle, split="prod", source_uri="s3://lem/v3.1", now=now_t)
        self.assertFalse(res1["reused_run"])
        self.assertEqual(res1["shots_loaded"], 1)
        self.assertEqual(res1["player_matches_loaded"], 1)
        self.assertEqual(res1["gk_matches_loaded"], 1)
        self.assertEqual(res1["team_matches_loaded"], 1)
        self.assertEqual(res1["players_season_loaded"], 2)  # Saka + Raya GK

        # Verify merged_into redirect resolved op_saka -> p_canon (NOT p_dup) and shot_no matched 1
        shot_pid, shot_no = self.x(
            "SELECT player_id, shot_no FROM agg.shot_lem_scores WHERE season_id = 2024 AND match_id = %s", (m1,)
        ).fetchone()
        self.assertEqual(shot_pid, p_canon)
        self.assertEqual(shot_no, 1)

        # Live agg.shot_xg stayed completely untouched
        self.assertAlmostEqual(float(self.x("SELECT xg FROM agg.shot_xg WHERE season_id = 2024 AND match_id = %s", (m1,)).fetchone()[0]), 0.28, places=5)

        # Verify 0 Temp Written Blocks on partition-pruned core.shots key match
        plan = self.x(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
            "SELECT s.season_id, s.match_id, s.provider_shot_key, s.shot_no FROM core.shots s "
            "WHERE s.season_id = ANY(%s::smallint[]) AND s.match_id = ANY(%s::integer[])",
            ([2024], [m1]),
        ).fetchone()[0][0]["Plan"]
        self.assertEqual(_max_temp_written_blocks(plan), 0)

        # Second identical ingest must reuse run and preserve xmin on all 5 sidecar tables
        xmin_s1 = self.x("SELECT xmin::text FROM agg.shot_lem_scores WHERE season_id = 2024 AND match_id = %s", (m1,)).fetchone()[0]
        xmin_pm1 = self.x("SELECT xmin::text FROM agg.player_match_lem WHERE season_id = 2024 AND match_id = %s", (m1,)).fetchone()[0]
        xmin_gm1 = self.x("SELECT xmin::text FROM agg.gk_match_lem WHERE season_id = 2024 AND match_id = %s", (m1,)).fetchone()[0]
        xmin_tm1 = self.x("SELECT xmin::text FROM agg.team_match_lem WHERE season_id = 2024 AND match_id = %s", (m1,)).fetchone()[0]
        xmin_ps1 = self.x("SELECT xmin::text FROM agg.player_lem_season WHERE season_id = 2024 AND player_id = %s", (p_canon,)).fetchone()[0]

        res2 = lem_sync.ingest_lem_bundle(self.db, bundle, split="prod", source_uri="s3://lem/v3.1", now=now_t)
        self.assertTrue(res2["reused_run"])
        self.assertEqual(res2["run_id"], res1["run_id"])
        self.assertEqual(xmin_s1, self.x("SELECT xmin::text FROM agg.shot_lem_scores WHERE season_id = 2024 AND match_id = %s", (m1,)).fetchone()[0])
        self.assertEqual(xmin_pm1, self.x("SELECT xmin::text FROM agg.player_match_lem WHERE season_id = 2024 AND match_id = %s", (m1,)).fetchone()[0])
        self.assertEqual(xmin_gm1, self.x("SELECT xmin::text FROM agg.gk_match_lem WHERE season_id = 2024 AND match_id = %s", (m1,)).fetchone()[0])
        self.assertEqual(xmin_tm1, self.x("SELECT xmin::text FROM agg.team_match_lem WHERE season_id = 2024 AND match_id = %s", (m1,)).fetchone()[0])
        self.assertEqual(xmin_ps1, self.x("SELECT xmin::text FROM agg.player_lem_season WHERE season_id = 2024 AND player_id = %s", (p_canon,)).fetchone()[0])

        # Verify compare_lem_shadow() joins PLR xG vs live xg-v3 and lists linear Fisher GK
        rep = lem_sync.compare_lem_shadow(self.db, 2024)
        self.assertIsNotNone(rep["shot_xg_comparison"])
        self.assertEqual(rep["shot_xg_comparison"]["matched_shots"], 1)
        self.assertLess(rep["shot_xg_comparison"]["delta_ll"], 0.0)  # 0.43 beats 0.28 on a goal
        self.assertEqual(len(rep["top_gks_psxg_fisher"]), 1)
        self.assertEqual(rep["top_gks_psxg_fisher"][0]["player_id"], gk1)

        # Codex #4858087707 + #4858087679: replacement bundle with SAME row counts & source_uri
        # changing only is_goal, xg_lgbm, psxg_place, and choice_eb_per_100 must mint a new run
        # (different bundle_fingerprint), update those exact columns, and preserve xmin on untouched tables.
        bundle_v2 = {
            "shots": [{**bundle["shots"][0], "is_goal": False, "xg_lgbm_v31": 0.37, "psxg_place_v31": 0.61}],
            "player_match": list(bundle["player_match"]),
            "gk_match": list(bundle["gk_match"]),
            "team_match": list(bundle["team_match"]),
            "player_eb": [{**bundle["player_eb"][0], "choice_eb_per_100": 0.09}],
        }
        res3 = lem_sync.ingest_lem_bundle(self.db, bundle_v2, split="prod", source_uri="s3://lem/v3.1", now=now_t)
        self.assertFalse(res3["reused_run"])
        self.assertNotEqual(res3["run_id"], res1["run_id"])
        self.assertNotEqual(res3["bundle_fingerprint"], res1["bundle_fingerprint"])
        old_status = self.x("SELECT status FROM agg.lem_runs WHERE id = %s", (res1["run_id"],)).fetchone()[0]
        self.assertEqual(old_status, "superseded")

        is_goal_v2, xg_lgbm_v2, psxg_place_v2 = self.x(
            "SELECT is_goal, xg_lgbm::float8, psxg_place::float8 FROM agg.shot_lem_scores WHERE season_id = 2024 AND match_id = %s",
            (m1,),
        ).fetchone()
        self.assertFalse(is_goal_v2)
        self.assertAlmostEqual(xg_lgbm_v2, 0.37, places=5)
        self.assertAlmostEqual(psxg_place_v2, 0.61, places=5)

        choice_eb_v2 = float(self.x(
            "SELECT choice_eb_per_100::float8 FROM agg.player_lem_season WHERE season_id = 2024 AND player_id = %s",
            (p_canon,),
        ).fetchone()[0])
        self.assertAlmostEqual(choice_eb_v2, 0.09, places=5)

        # Unchanged tables keep exact xmin even under the new run_id (W2 zero MVCC bloat)
        self.assertEqual(xmin_pm1, self.x("SELECT xmin::text FROM agg.player_match_lem WHERE season_id = 2024 AND match_id = %s", (m1,)).fetchone()[0])
        self.assertEqual(xmin_gm1, self.x("SELECT xmin::text FROM agg.gk_match_lem WHERE season_id = 2024 AND match_id = %s", (m1,)).fetchone()[0])
        self.assertEqual(xmin_tm1, self.x("SELECT xmin::text FROM agg.team_match_lem WHERE season_id = 2024 AND match_id = %s", (m1,)).fetchone()[0])

        # Codex #4858087718: multi-season player_eb without season_id rejected unless season_override is passed
        Store(self.db).season("2023/2024")
        cs23 = self.x("INSERT INTO core.competition_seasons(competition_id, season_id) VALUES (%s, 2023) RETURNING id", (comp,)).fetchone()[0]
        m23 = self.x(
            "INSERT INTO core.matches(competition_season_id, season_id, match_date, status, home_team_id, away_team_id, home_score, away_score, source) "
            "VALUES (%s, 2023, '2023-10-05', 'finished', %s, %s, 1, 0, 'opta') RETURNING id",
            (cs23, t1, t2),
        ).fetchone()[0]
        self.x("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match', 'opta', 'om_23', %s, true)", (m23,))
        multi_bundle = {
            "player_match": [
                {**bundle["player_match"][0], "match_id": "om_23"},
                dict(bundle["player_match"][0]),
            ],
            "player_eb": [{**bundle["player_eb"][0], "arrival_eb_per_100": 0.61}],
        }
        with self.assertRaisesRegex(ValueError, "Ambiguous multi-season"):
            lem_sync.ingest_lem_bundle(self.db, multi_bundle, split="multi", now=now_t)

        # With explicit season_override=2023, season_override takes precedence cleanly
        res_ov = lem_sync.ingest_lem_bundle(self.db, multi_bundle, split="multi", season_override=2023, now=now_t)
        self.assertEqual(res_ov["players_season_loaded"], 1)
        arr_23 = float(self.x(
            "SELECT arrival_eb_per_100::float8 FROM agg.player_lem_season WHERE season_id = 2023 AND player_id = %s",
            (p_canon,),
        ).fetchone()[0])
        self.assertAlmostEqual(arr_23, 0.61, places=5)


if __name__ == "__main__":
    unittest.main()
