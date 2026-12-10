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
        # §92: refresh takes the hybrid through the terms a forecast is published with (match_terms, forecast_with).
        self.assertIn("match_terms", src)
        self.assertIn("forecast_with", src)
        self.assertIn("hybrid_rates", inspect.getsource(forecast.match_terms))
        self.assertIn("ad_rates", inspect.getsource(forecast.hybrid_rates))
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
        # Regression guard: TEAM_SQL must scope action/shot enrichment and scoring via picked_matches,
        # never bare LEFT JOIN agg.match_zonal_ppda / agg.team_match_stats_enriched (causes 14 GB full-season scans).
        self.assertIn("picked_matches AS MATERIALIZED", calculator.TEAM_SQL)
        self.assertIn("picked_action_teams AS MATERIALIZED", calculator.TEAM_SQL)
        self.assertIn("match_scoring_scoped AS MATERIALIZED", calculator.TEAM_SQL)
        self.assertNotIn("LEFT JOIN agg.match_zonal_ppda", calculator.TEAM_SQL)
        self.assertNotIn("LEFT JOIN agg.team_match_stats_enriched", calculator.TEAM_SQL)
        self.assertNotIn("LEFT JOIN LATERAL (SELECT ms.* FROM agg.match_scoring", calculator.TEAM_SQL)

    def test_migration_222_perf_and_role_fixes_contract(self):
        self.assertIn("222_perf_and_role_fixes.sql", open_matchday_restore.REVIEWED_SCHEMAS)
        sql = (ROOT / "sql" / "222_perf_and_role_fixes.sql").read_text(encoding="utf-8")
        self.assertRegex(sql, r"(?m)^-- vega:online[ \t]*$")
        self.assertIn("SET LOCAL lock_timeout = '3s';", sql)
        # 1. agg.match_xpts_v3 must be SECURITY DEFINER with search_path=pg_catalog for vega_read api.match_xpts
        xpts_idx = sql.index("CREATE OR REPLACE FUNCTION agg.match_xpts_v3")
        xpts_end = sql.index("CREATE OR REPLACE VIEW api.keeper_shot_totals")
        xpts_sql = sql[xpts_idx:xpts_end]
        self.assertIn("SECURITY DEFINER SET search_path = pg_catalog", xpts_sql)
        self.assertIn("REVOKE ALL ON FUNCTION agg.match_xpts_v3", xpts_sql)
        self.assertIn("TO vega_calc, vega_read;", xpts_sql)
        # 2. api.keeper_shot_totals must not materialize a shared cross-season from_shots CTE
        keeper_end = sql.index("CREATE OR REPLACE FUNCTION api.home_importance_v2")
        keeper_sql = sql[xpts_end:keeper_end]
        self.assertNotIn("WITH from_shots AS", keeper_sql)
        self.assertIn("pms.saves + pms.goals_conceded", keeper_sql)
        self.assertIn("GRANT SELECT ON api.keeper_shot_totals TO vega_read;", keeper_sql)
        # 3. api.home_importance_v2 must push th/ta NULL guards inside LATERAL WHERE
        imp_sql = sql[keeper_end:]
        self.assertIn("WHERE th.team_id IS NULL AND ts.team_id = p.home_team_id", imp_sql)
        self.assertIn("WHERE ta.team_id IS NULL AND ts.team_id = p.away_team_id", imp_sql)
        self.assertIn("SELECT ops.track_data_changes();", imp_sql)

    def test_worker_calculate_drains_dirty_editions_before_process_dirty(self):
        from unittest.mock import MagicMock, patch
        from vega import models
        from vega.worker import Worker

        order = []
        store = MagicMock()
        calc_conn = MagicMock()
        def fake_exec(stmt, *args, **kwargs):
            res = MagicMock()
            if "drain_dirty_editions" in str(stmt):
                order.append("drain_dirty_editions")
                res.fetchone.return_value = (1,)
            else:
                res.fetchall.return_value = []
                res.fetchone.return_value = (0,)
            return res
        calc_conn.execute.side_effect = fake_exec
        store.conn = calc_conn
        w = Worker(store, MagicMock(), calc_conn=calc_conn)
        with (
            patch.object(calculator, "process_dirty", side_effect=lambda *a, **kw: order.append("process_dirty") or 0),
            patch.object(models, "process_cohorts", return_value=0),
        ):
            w.calculate()
        self.assertEqual(order, ["drain_dirty_editions", "process_dirty"])
        # When process_dirty actually refreshes scopes, calculate() drains dirty_editions again afterward
        # so resource_versions bumps from process_dirty do not leave /api/read/home on dirty_ranked.
        order.clear()
        with (
            patch.object(calculator, "process_dirty", side_effect=lambda *a, **kw: order.append("process_dirty") or 3),
            patch.object(models, "process_cohorts", return_value=0),
        ):
            w.calculate()
        self.assertEqual(order, ["drain_dirty_editions", "process_dirty", "drain_dirty_editions"])

    def test_lot3_process_cohorts_skips_player_index_for_team_only_cohorts(self):
        from unittest.mock import MagicMock, patch
        from vega import models

        conn = MagicMock()
        res_claim = MagicMock()
        res_claim.fetchall.return_value = [(1, 10, 1, "2026-12-07T15:00:00Z")]
        res_del = MagicMock()
        res_del.rowcount = 1
        conn.execute.side_effect = [res_claim, res_del, MagicMock()]
        with (
            patch.object(models, "refresh_cohort", return_value={"season": 2026, "entity": "team"}),
            patch.object(models, "refresh_player_index") as mock_idx,
        ):
            self.assertEqual(models.process_cohorts(conn), 1)
            mock_idx.assert_not_called()

        conn2 = MagicMock()
        conn2.execute.side_effect = [res_claim, res_del, MagicMock()]
        with (
            patch.object(models, "refresh_cohort", return_value={"season": 2026, "entity": "player"}),
            patch.object(models, "refresh_player_index") as mock_idx2,
        ):
            self.assertEqual(models.process_cohorts(conn2), 1)
            mock_idx2.assert_called_once_with(conn2, 2026)

    def test_lot3_probable_watermarks_avoids_lineup_players_group_by_spill(self):
        import inspect
        from vega import probable

        src = inspect.getsource(probable._refresh_watermarks)
        self.assertNotIn("GROUP BY lp.season_id, lp.match_id, lp.team_id", src)
        self.assertIn("l.season_id >= %(first)s", src)
        self.assertIn("count(*) FILTER (WHERE lp.is_starter)", src)

    def test_probable_refresh_reuses_watermark_when_cached_tick_changes(self):
        from datetime import datetime, timezone
        from unittest.mock import MagicMock, patch
        from vega import probable

        probable.reset_refresh_cache()
        conn = MagicMock()
        conn.info.dsn = "fake://probable-reuse"
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        probable._LAST_REFRESH[conn.info.dsn] = {
            "method": probable.METHOD,
            "fingerprint": ("old",),
            "history_pairs": (),
            "players": (),
            "earliest_at": None,
            "written_with_method": set(),
            "player_sig": (0, 0),
            "matches": 0,
            "sides": 0,
        }
        wm_calls = []
        def fake_wm(c, first):
            wm_calls.append(first)
            return ("wm",)
        try:
            with (
                patch.object(probable, "_refresh_watermarks", side_effect=fake_wm),
                patch.object(probable, "_refresh_fingerprint", return_value=("new",)),
                patch.object(probable, "compute", return_value=[]),
                patch.object(probable, "_output_integrity", return_value=(set(), (0, 0))),
            ):
                res = probable.refresh(conn, now)
            self.assertFalse(res["skipped"])
            # Exactly 2 watermark calls (pre + post), never 3 (cache-check + duplicate pre + post).
            self.assertEqual(len(wm_calls), 2)
        finally:
            probable.reset_refresh_cache()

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
