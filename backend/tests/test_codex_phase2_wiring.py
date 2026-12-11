"""TDD tests for Codex review fixes (Lot C: PR #415 Phase 2 Production Wiring).

Documented in docs/FAILURE_MODES_CODEX_PHASE2_WIRING.md.
"""

import inspect
import unittest

from vega import calculator, inplay, xg
from vega.panna import catalog


class TestCodexPR415Wiring(unittest.TestCase):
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
