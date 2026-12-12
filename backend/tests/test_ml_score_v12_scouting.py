"""Tests for Score Vega v12 pure-A0 challenger (PR 22) & Scouting Evidence Profiles (PR 19)."""

from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import os
from pathlib import Path
import sys
import unittest
from urllib.parse import urlparse
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from prerequisites import required  # noqa: E402
from vega import ml_registry, ml_score_v12_scouting  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")
_REL_V12 = UUID("20261212-0000-4000-8000-000000000082")
_SNAP_ID = UUID("20261212-0000-4000-8000-000000000182")


def _sha(label: str) -> bytes:
    return hashlib.sha256(label.encode("utf-8")).digest()


class ScoreV12ScoutingOfflineTests(unittest.TestCase):
    def test_cross_fitted_innovation_smooth_shrinkage_and_exact_v11_fallback_parity(self):
        as_of = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)

        # 1. Exact Astra §16.2 equation: own_12 = own_11 + gamma_r * R * s_r * (Z - E_past[Z])
        row = ml_score_v12_scouting.compute_cross_fitted_score_v12(
            season_id=2026,
            player_id=5001,
            arm="v12_c_joint",
            role_group="MF",
            as_of=as_of,
            own_11=74.5,
            raw_signal_z=1.20,
            expected_past_z=0.40,
            effective_exposure=240.0,
            uncertainty_sd=1.8,
            gamma_r=0.35,
            scale_s=2.0,
            prior_k=120.0,
        )
        expected_r = 240.0 / (240.0 + 120.0)
        expected_o12 = 74.5 + 0.35 * expected_r * 2.0 * (1.20 - 0.40)
        self.assertAlmostEqual(row.reliability_r, expected_r, places=12)
        self.assertAlmostEqual(row.innovation_e, 0.80, places=12)
        self.assertAlmostEqual(row.own_12, expected_o12, places=12)
        self.assertIsNone(row.fallback_reason)

        # 2. Smooth monotonicity around legacy 150-action cliff (no discontinuity at 149 vs 150 vs 151!)
        r149 = ml_score_v12_scouting.compute_smooth_reliability(149.0, prior_k=120.0)
        r150 = ml_score_v12_scouting.compute_smooth_reliability(150.0, prior_k=120.0)
        r151 = ml_score_v12_scouting.compute_smooth_reliability(151.0, prior_k=120.0)
        self.assertLess(r149, r150)
        self.assertLess(r150, r151)
        self.assertLess(r150 - r149, 0.005)
        self.assertLess(r151 - r150, 0.005)

        # 3. Missing challenger signal -> exact 0.0 innovation & exact v11 fallback parity
        fb = ml_score_v12_scouting.compute_cross_fitted_score_v12(
            season_id=2026,
            player_id=5002,
            arm="v12_b_pure_a0",
            role_group="FW",
            as_of=as_of,
            own_11=68.25,
            raw_signal_z=None,
            expected_past_z=None,
            effective_exposure=900.0,
            uncertainty_sd=2.1,
            gamma_r=0.4,
        )
        self.assertEqual(fb.innovation_e, 0.0)
        self.assertEqual(fb.own_12, 68.25)
        self.assertEqual(fb.fallback_reason, "missing_challenger_signal")

    def test_pure_a0_no_m3_bonus_and_gk_non_double_counting_guards(self):
        as_of = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
        with self.assertRaises(ml_score_v12_scouting.ScoreV12ContractError):
            ml_score_v12_scouting.compute_cross_fitted_score_v12(
                season_id=2026, player_id=1, arm="v12_b_pure_a0", role_group="FW", as_of=as_of,
                own_11=70.0, raw_signal_z=0.5, expected_past_z=0.1, effective_exposure=300.0,
                uncertainty_sd=1.5, gamma_r=0.2, is_pure_a0=False,
            )
        with self.assertRaises(ml_score_v12_scouting.ScoreV12ContractError):
            ml_score_v12_scouting.compute_cross_fitted_score_v12(
                season_id=2026, player_id=1, arm="v12_c_joint", role_group="FW", as_of=as_of,
                own_11=70.0, raw_signal_z=0.5, expected_past_z=0.1, effective_exposure=300.0,
                uncertainty_sd=1.5, gamma_r=0.2, has_m3_destination_bonus=True,
            )
        with self.assertRaises(ml_score_v12_scouting.ScoreV12ContractError):
            ml_score_v12_scouting.compute_cross_fitted_score_v12(
                season_id=2026, player_id=1, arm="gk_v5_fisher", role_group="GK", as_of=as_of,
                own_11=72.0, raw_signal_z=0.6, expected_past_z=0.2, effective_exposure=300.0,
                uncertainty_sd=1.5, gamma_r=0.2, gk_replaces_v11_save_evidence=False,
            )


@required(DSN and psycopg, "requires disposable local agg DB (VEGA_V2_AGG_TEST_DSN) and psycopg")
class ScoreV12ScoutingPgIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or target.path != "/vega_v2_agg_test":
            raise RuntimeError("dedicated local agg DB required")
        from template_base import fresh

        cls.db = fresh(DSN)

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("RESET ROLE")
        cls.db.execute("DROP SCHEMA IF EXISTS ml_shadow,api,ops,agg,core CASCADE")
        cls.db.close()

    def test_persist_score_v12_scouting_and_market_context_guards_xmin_and_explain(self):
        as_of = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
        payload = {"program": "score_v12_scouting", "model_version": "vega-score-v12-shadow"}

        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            ml_registry.admit_release(
                self.db,
                ml_registry.ReleaseManifest(
                    release_id=_REL_V12,
                    program="score_v12_scouting",
                    model_version="vega-score-v12-shadow",
                    git_sha="db5a8c6a4e68ff5be601e3d0889c0015ac250af4",
                    schema_version="12.0",
                    trained_through=datetime(2026, 12, 7, tzinfo=timezone.utc),
                    frozen_at=as_of,
                    manifest_sha256=ml_registry.compute_manifest_sha256(payload),
                    artifact_uri="modal://vega-runs/score_v12_shadow/",
                    artifact_sha256=_sha("art"),
                    feature_schema_sha256=_sha("fs"),
                    registry_sha256=_sha("reg"),
                    runtime_digest="sha256:" + _sha("rt").hex(),
                    scientific_status="shadow_admitted",
                    permitted_uses=("historical_asof", "prospective_shadow"),
                    manifest_payload=payload,
                ),
            )
            ml_registry.register_input_snapshot(
                self.db,
                ml_registry.InputSnapshotSpec(
                    snapshot_id=_SNAP_ID,
                    as_of=as_of,
                    observation_cutoff=as_of,
                    identity_map_sha256=_sha("idmap"),
                    source_manifest_sha256=_sha("src"),
                    source_manifest_uri="modal://vega-runs/score_v12_shadow/snap.json",
                ),
            )

            # 1. Persist Score Vega v12 arms + GK challenger + verify no-op xmin preservation
            rows = [
                ml_score_v12_scouting.compute_cross_fitted_score_v12(
                    season_id=2026, player_id=5001, arm="v11_incumbent", role_group="MF",
                    as_of=as_of, own_11=74.5, raw_signal_z=None, expected_past_z=None,
                    effective_exposure=1800.0, uncertainty_sd=1.8, gamma_r=0.0,
                ),
                ml_score_v12_scouting.compute_cross_fitted_score_v12(
                    season_id=2026, player_id=5001, arm="v12_c_joint", role_group="MF",
                    as_of=as_of, own_11=74.5, raw_signal_z=1.1, expected_past_z=0.3,
                    effective_exposure=1800.0, uncertainty_sd=1.6, gamma_r=0.3, scale_s=1.5,
                ),
                ml_score_v12_scouting.compute_cross_fitted_score_v12(
                    season_id=2026, player_id=5099, arm="gk_v5_fisher", role_group="GK",
                    as_of=as_of, own_11=72.0, raw_signal_z=0.5, expected_past_z=0.1,
                    effective_exposure=200.0, uncertainty_sd=2.0, gamma_r=0.25,
                    gk_replaces_v11_save_evidence=True,
                ),
            ]
            ins1 = ml_score_v12_scouting.persist_ability_candidates(
                self.db, release_id=_REL_V12, snapshot_id=_SNAP_ID, rows=rows
            )
            self.assertEqual(ins1, 3)
            xmin1 = self.db.execute(
                """SELECT xmin::text FROM ml_shadow.player_ability_candidates
                   WHERE release_id = %s AND player_id = 5001 AND arm = 'v12_c_joint'""",
                (_REL_V12,),
            ).fetchone()[0]
            ins2 = ml_score_v12_scouting.persist_ability_candidates(
                self.db, release_id=_REL_V12, snapshot_id=_SNAP_ID, rows=rows
            )
            self.assertEqual(ins2, 0)
            xmin2 = self.db.execute(
                """SELECT xmin::text FROM ml_shadow.player_ability_candidates
                   WHERE release_id = %s AND player_id = 5001 AND arm = 'v12_c_joint'""",
                (_REL_V12,),
            ).fetchone()[0]
            self.assertEqual(xmin1, xmin2)

            # 2. Persist multi-dimensional Scouting Profile & reject AI transfer fee key
            prof = ml_score_v12_scouting.ScoutingProfileRow(
                season_id=2026,
                player_id=5001,
                role_group="MF",
                as_of=as_of,
                ability_percentile=89.4,
                ability_uncertainty_sd=1.6,
                recent_minutes=1420.0,
                historical_minutes=6400.0,
                opp_adjusted_contribution=0.28,
                atomic_receiving_contribution=0.11,
                evidence_coverage=0.96,
                availability_ratio=0.91,
                age_years=23.4,
                dimensions_json={"style_cluster": "deep_progressor", "conditional_fit_status": "EXPLORATORY"},
            )
            self.assertEqual(
                ml_score_v12_scouting.persist_scouting_profiles(
                    self.db, release_id=_REL_V12, snapshot_id=_SNAP_ID, profiles=[prof]
                ),
                1,
            )
            bad_prof = ml_score_v12_scouting.ScoutingProfileRow(
                **{**prof.__dict__, "player_id": 5002, "dimensions_json": {"recommended_fee": 25_000_000}}
            )
            with self.assertRaises(ml_score_v12_scouting.ScoreV12ContractError):
                ml_score_v12_scouting.persist_scouting_profiles(
                    self.db, release_id=_REL_V12, snapshot_id=_SNAP_ID, profiles=[bad_prof]
                )

            # 3. Persist observed market context & enforce strict d-7 valuation cutoff
            mc = ml_score_v12_scouting.PlayerMarketContextRow(
                player_id=5001,
                as_of_date=date(2026, 12, 12),
                valuation_as_of_date=date(2026, 12, 1),
                observed_market_value_eur=22_000_000,
                contract_expires_on=date(2028, 6, 30),
                source_name="transfermarkt_observed",
                source_coverage=1.0,
                source_sha256=_sha("tm-row"),
            )
            self.assertEqual(
                ml_score_v12_scouting.persist_player_market_context(
                    self.db, snapshot_id=_SNAP_ID, records=[mc]
                ),
                1,
            )
            bad_mc = ml_score_v12_scouting.PlayerMarketContextRow(
                **{**mc.__dict__, "player_id": 5002, "valuation_as_of_date": date(2026, 12, 10)}
            )
            with self.assertRaises(ml_score_v12_scouting.ScoreV12ContractError):
                ml_score_v12_scouting.persist_player_market_context(
                    self.db, snapshot_id=_SNAP_ID, records=[bad_mc]
                )

            # 4. DB CHECK constraints block d-7 bypass & GK double-counting directly in SQL
            with self.assertRaises(psycopg.errors.CheckViolation):
                with self.db.transaction():
                    self.db.execute(
                        """INSERT INTO ml_shadow.player_market_context (
                               snapshot_id, player_id, as_of_date, valuation_as_of_date,
                               source_name, source_coverage, source_sha256
                           ) VALUES (%s, 5003, '2026-12-12', '2026-12-11', 'tm', 1.0, %s)""",
                        (_SNAP_ID, _sha("bad")),
                    )

            # 5. EXPLAIN -> 0 Temp Written Blocks
            plan = self.db.execute(
                """EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
                   SELECT c.player_id, c.own_12, p.ability_percentile
                   FROM ml_shadow.player_ability_candidates c
                   JOIN ml_shadow.scouting_profiles p
                     ON p.release_id = c.release_id AND p.snapshot_id = c.snapshot_id
                    AND p.season_id = c.season_id AND p.player_id = c.player_id
                   WHERE c.release_id = %s AND c.season_id = 2026 AND c.arm = 'v12_c_joint'""",
                (_REL_V12,),
            ).fetchone()[0]

            def _max_temp_written(node: dict) -> int:
                val = int(node.get("Temp Written Blocks", 0))
                for child in node.get("Plans", []):
                    val = max(val, _max_temp_written(child))
                return val

            self.assertEqual(_max_temp_written(plan[0]["Plan"]), 0)

        # Verify ZERO vega_read privileges on all 3 new tables
        with self.db.transaction():
            for tbl in ("player_ability_candidates", "scouting_profiles", "player_market_context"):
                has_sel = self.db.execute(
                    "SELECT has_table_privilege('vega_read', %s, 'SELECT')",
                    (f"ml_shadow.{tbl}",),
                ).fetchone()[0]
                self.assertFalse(has_sel, f"vega_read must have ZERO access to ml_shadow.{tbl}")


if __name__ == "__main__":
    unittest.main()
