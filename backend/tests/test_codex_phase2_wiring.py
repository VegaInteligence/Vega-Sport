"""TDD tests for Codex review fixes (Lot C: PR #415 Phase 2 Production Wiring).

Documented in docs/FAILURE_MODES_CODEX_PHASE2_WIRING.md.
"""

import inspect
from pathlib import Path
import unittest

from vega import actions, calculator, embedding, forecast, inplay, open_matchday_restore, xg
from vega.panna import catalog

ROOT = Path(__file__).resolve().parents[1]


class TestCodexPR415Wiring(unittest.TestCase):
    def test_cc_415_1_keeper_shot_totals_uses_saves_plus_goals_conceded(self):
        self.assertIn("209_codex_phase2_wiring.sql", open_matchday_restore.REVIEWED_SCHEMAS)
        sql = (ROOT / "sql" / "209_codex_phase2_wiring.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE OR REPLACE VIEW api.keeper_shot_totals", sql)
        idx = sql.index("CREATE OR REPLACE VIEW api.keeper_shot_totals")
        view_sql = sql[idx:idx + 1800]
        self.assertNotIn("shots_on_target", view_sql)
        self.assertIn("pms.saves", view_sql)
        self.assertIn("pms.goals_conceded", view_sql)
        self.assertIn("pms.saves IS NOT NULL", view_sql)

    def test_cc_415_2_and_3_shot_by_shot_xpts_in_calculator_and_api_match_xpts(self):
        sql = (ROOT / "sql" / "209_codex_phase2_wiring.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE OR REPLACE FUNCTION agg.match_xpts_v3", sql)
        self.assertIn("agg.xpts_shots", sql)
        self.assertIn("CREATE OR REPLACE VIEW api.match_xpts", sql)
        idx = sql.index("CREATE OR REPLACE VIEW api.match_xpts")
        self.assertIn("agg.match_xpts_v3", sql[idx:idx + 600])
        self.assertIn("agg.match_xpts_v3", calculator.TEAM_SQL)

    def test_cc_415_4_forecast_refresh_wires_attack_defense_national_and_probable_shift(self):
        src = inspect.getsource(forecast.refresh)
        self.assertIn("fit_attack_defense", src)
        self.assertIn("ad_rates", src)
        self.assertIn("fit_national_model", src)
        self.assertIn("prematch_lineup_shift", src)

    def test_cc_415_5_inplay_v3_routes_timeline_and_fit_state_through_ctmc(self):
        model_v2 = {"version": "inplay-v2", "profile": [0.13, 0.14, 0.18, 0.16, 0.16, 0.16, 0.07], "down": 0.6, "up": 1.7, "ahead": 0.85, "behind": 1.15}
        model_v3 = {**model_v2, "version": inplay.MODEL_VERSION}
        events = [(23, 0, "goal", "home"), (65, 0, "red", "away")]
        pts_v3 = inplay.timeline(1.6, 1.1, events, model_v3, rho=-0.03)
        direct_ctmc = inplay.ctmc_timeline(1.6, 1.1, events, model_v3)
        for p1, p2 in zip(pts_v3, direct_ctmc):
            for a, b in zip(p1[1:4], p2[1:4]):
                self.assertAlmostEqual(a, b, places=9)
        # v2 must still follow Poisson outcome path (different from CTMC at minute 65 with red card + state tilt)
        pts_v2 = inplay.timeline(1.6, 1.1, events, model_v2, rho=-0.03)
        self.assertNotAlmostEqual(pts_v3[65][1], pts_v2[65][1], places=3)
        self.assertIn("ctmc_outcome", inspect.getsource(inplay.fit_state))

    def test_cc_415_6_embedding_refresh_uses_embed_by_subspace_and_writes_subspace(self):
        src = inspect.getsource(embedding.refresh)
        self.assertIn("embed_by_subspace", src)
        self.assertIn("subspace", src)

    def test_cc_415_7_actions_refresh_applies_eb_shrinkage_and_refreshes_opta_xmetrics(self):
        self.assertIn("prior_minutes", actions.SELECT)
        self.assertIn("prior_minutes", actions.parameters(2025))
        src = inspect.getsource(actions.refresh)
        self.assertIn("refresh_opta_xmetrics", src)

    def test_cc_415_8_panna_ingest_drain_includes_log_distance(self):
        src = (ROOT / "vega" / "panna" / "ingest.py").read_text(encoding="utf-8")
        idx = src.index("def _drain_shots_agg_pending")
        snippet = src[idx:idx + 4500]
        self.assertIn("log_distance", snippet)
        self.assertIn("ln(1 + z.d)", snippet)

    def test_cc_415_9_and_11_calculator_consumes_enriched_stats_and_zonal_ppda(self):
        self.assertIn("team_match_stats_enriched", calculator.TEAM_SQL)
        self.assertIn("match_zonal_ppda", calculator.TEAM_SQL)
        self.assertIn("opp_passes_def60", calculator.TEAM_SQL)
        self.assertIn("def_actions_att60", calculator.TEAM_SQL)

    def test_cc_415_10_normalize_opta_shot_coords_uses_piecewise_opta_to_meters(self):
        # Opta penalty spot is (88.5, 50.0) -> exact FIFA 11m from 105m goal line = (94.0, 34.0), NOT linear 92.925!
        x, y, gy, gz = catalog.normalize_opta_shot_coords(88.5, 50.0, 45.2, 0.6)
        exp_x, exp_y = xg.opta_to_meters(88.5, 50.0)
        self.assertAlmostEqual(x, round(exp_x, 4), places=4)
        self.assertAlmostEqual(y, round(exp_y, 4), places=4)
        self.assertAlmostEqual(x, 94.0, places=3)
        self.assertAlmostEqual(gy, 30.34, places=3)
        self.assertAlmostEqual(gz, 0.0379, places=4)
        # Edge of 18-yard box (83.0, 21.1) -> (88.5, 13.84)
        x_box, y_box, _, _ = catalog.normalize_opta_shot_coords(83.0, 21.1, None, None)
        self.assertAlmostEqual(x_box, 88.5, places=2)
        self.assertAlmostEqual(y_box, 13.84, places=2)


if __name__ == "__main__":
    unittest.main()
