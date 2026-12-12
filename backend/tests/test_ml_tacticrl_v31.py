"""Tests for Vega-TacticRL v3.1 shadow serving, two-marginal IPF, caching & Gate F honesty (PRs 20-21)."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import sys
import unittest
from urllib.parse import urlparse
from uuid import UUID

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from prerequisites import required  # noqa: E402
from vega import ml_grid, ml_registry, ml_tacticrl  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")
_REL_M1 = UUID("20261212-0000-4000-8000-000000000061")
_REL_M2 = UUID("20261212-0000-4000-8000-000000000062")
_REL_M3 = UUID("20261212-0000-4000-8000-000000000063")
_SNAP_ID = UUID("20261212-0000-4000-8000-000000000163")


def _sha(label: str) -> bytes:
    return hashlib.sha256(label.encode("utf-8")).digest()


def _sample_grid(dim: int = 17) -> np.ndarray:
    i = np.arange(dim, dtype=np.float64)[:, None]
    j = np.arange(dim, dtype=np.float64)[None, :]
    g = np.exp(-0.75 * i - 0.90 * j)
    return g / float(np.sum(g))


def _base_cache_inputs(request_type: str, **overrides) -> ml_tacticrl.CacheIdentityInputs:
    defaults = dict(
        request_type=request_type,
        decision_cutoff="T60" if request_type == "prematch" else (
            "first-half-whistle" if request_type == "halftime" else "2026-12-12"
        ),
        decision_at=datetime(2026, 12, 12, 14, 0, tzinfo=timezone.utc),
        m1_release_sha256=_sha("m1-v51"),
        m1_snapshot_sha256=_sha("m1-snap"),
        m2_release_sha256=_sha("m2-v51"),
        m2_state_sha256=_sha("m2-state"),
        m3_release_sha256=_sha("m3-v31"),
        capability_manifest_sha256=ml_tacticrl.capability_manifest_sha256(),
        competition_registry_revision="comp-reg-v1",
        feature_schema_version="v3.1",
        match_id=91001 if request_type in ("prematch", "halftime") else None,
        season_id=2026 if request_type in ("prematch", "halftime") else None,
        acting_team_id=501 if request_type in ("prematch", "halftime") else None,
        player_id=77001 if request_type == "signing" else None,
        destination_team_id=502 if request_type == "signing" else None,
        incumbent_player_id=77099 if request_type == "signing" else None,
        event_revision="rev-1" if request_type == "halftime" else None,
    )
    defaults.update(overrides)
    return ml_tacticrl.CacheIdentityInputs(**defaults)


class TacticRLOfflineContractTests(unittest.TestCase):
    def test_two_marginal_ipf_converges_and_verifies_both_margins_below_1e10(self):
        anchor = _sample_grid(9)
        # Introduce a structural zero at (8, 8) and renormalize
        anchor[8, 8] = 0.0
        anchor /= float(np.sum(anchor))

        rng = np.random.default_rng(7)
        branches = np.stack([
            anchor * np.exp(0.35 * rng.standard_normal(anchor.shape)),
            anchor * np.exp(0.35 * rng.standard_normal(anchor.shape)),
            anchor * np.exp(0.35 * rng.standard_normal(anchor.shape)),
        ])
        branches /= branches.sum(axis=(1, 2), keepdims=True)
        pi_b = np.array([0.45, 0.35, 0.20], dtype=np.float64)

        res = ml_tacticrl.solve_two_marginal_ipf(branches, pi_b, anchor)
        self.assertTrue(res.converged)
        self.assertLess(res.row_margin_l1, 1e-10)
        self.assertLess(res.col_margin_l1, 1e-10)
        self.assertEqual(float(res.anchored_factual_grid[8, 8]), 0.0)
        self.assertTrue(np.allclose(res.anchored_branch_grids[:, 8, 8], 0.0))

    def test_halftime_scoreline_accounting_and_wdl_projection_parity(self):
        rem = _sample_grid(9)
        target_wdl = (0.42, 0.31, 0.27)
        proj, kl = ml_tacticrl.project_remaining_grid_to_wdl_anchor(
            rem, target_wdl, home_score_cur=1, away_score_cur=1
        )
        self.assertGreaterEqual(kl, 0.0)
        summary = ml_tacticrl.summarize_scoreline_grid(proj, home_score_cur=1, away_score_cur=1)
        self.assertAlmostEqual(summary["p_win"], 0.42, places=12)
        self.assertAlmostEqual(summary["p_draw"], 0.31, places=12)
        self.assertAlmostEqual(summary["p_loss"], 0.27, places=12)
        # At 1-1 halftime: final 0-0 is impossible, BTTS is certain, final 1-1 == P(dh=0, da=0).
        self.assertEqual(summary["p_0_0"], 0.0)
        self.assertAlmostEqual(summary["p_btts"], 1.0, places=12)
        self.assertAlmostEqual(summary["p_1_1"], float(proj[0, 0]), places=12)

    def test_gate_f_product_honesty_invariants_prematch_halftime_signing(self):
        # 1. Prematch with exact 17x17 MatchNet grid: ABSTAIN on intervention, empty HOLD, no uplift.
        grid = _sample_grid(17)
        grid_bytes, _, _ = ml_grid.encode_score_grid(grid.tolist(), expected_size=17)
        pm = ml_tacticrl.build_prematch_report(
            model_release_id=_REL_M3,
            input_snapshot_id=_SNAP_ID,
            cache_inputs=_base_cache_inputs("prematch"),
            anchor_grid_bytes=grid_bytes,
            anchor_grid_shape=(17, 17),
            repertoire_probs={"short": 0.5, "direct": 0.3, "wing": 0.2},
            repertoire_exposure=42.0,
            m2_release_id=_REL_M2,
        )
        self.assertEqual(pm.anchor_mode, "EXACT_17X17_GRID")
        self.assertEqual(pm.decision_status, "ABSTAIN")
        self.assertIsNone(pm.result_json["recommended_adjustment"])
        self.assertEqual(pm.result_json["hold_forecast"], {})

        # 2. Missing MatchNet issue -> UNAVAILABLE (never uniform 33/33/33 fallback!).
        pm_missing = ml_tacticrl.build_prematch_report(
            model_release_id=_REL_M3,
            input_snapshot_id=_SNAP_ID,
            cache_inputs=_base_cache_inputs("prematch"),
            anchor_grid_bytes=None,
            anchor_grid_shape=None,
            repertoire_probs=None,
        )
        self.assertEqual(pm_missing.anchor_mode, "UNAVAILABLE")
        self.assertEqual(pm_missing.decision_status, "UNAVAILABLE")
        self.assertEqual(pm_missing.result_json["normal_management_forecast"], {})

        # 3. Halftime uses HALFTIME_LIVEWP_PROJECTED_GRID (never EXACT_17X17_GRID); inconsistent 1H -> UNAVAILABLE.
        ht = ml_tacticrl.build_halftime_report(
            model_release_id=_REL_M3,
            input_snapshot_id=_SNAP_ID,
            cache_inputs=_base_cache_inputs("halftime"),
            home_score_ht=1,
            away_score_ht=0,
            first_half_consistent=True,
            livewp_wdl=(0.68, 0.20, 0.12),
            base_remaining_grid=_sample_grid(9),
            m1_release_id=_REL_M1,
        )
        self.assertEqual(ht.anchor_mode, "HALFTIME_LIVEWP_PROJECTED_GRID")
        self.assertEqual(ht.decision_status, "ABSTAIN")
        self.assertEqual(ht.result_json["normal_management_forecast"]["p_0_0"], 0.0)

        ht_bad_anchor = ml_tacticrl.DecisionReportPayload(
            **{**ht.__dict__, "anchor_mode": "EXACT_17X17_GRID"}
        )
        with self.assertRaises(ml_tacticrl.TacticRLContractError):
            ml_tacticrl.validate_decision_report(ht_bad_anchor)

        ht_inconsistent = ml_tacticrl.build_halftime_report(
            model_release_id=_REL_M3,
            input_snapshot_id=_SNAP_ID,
            cache_inputs=_base_cache_inputs("halftime"),
            home_score_ht=1,
            away_score_ht=0,
            first_half_consistent=False,
            livewp_wdl=(0.68, 0.20, 0.12),
            base_remaining_grid=_sample_grid(9),
        )
        self.assertEqual(ht_inconsistent.decision_status, "UNAVAILABLE")
        self.assertEqual(ht_inconsistent.anchor_mode, "UNAVAILABLE")

        # 4. Signing: missing destination -> portable_quality survives, immediate_fit becomes INSUFFICIENT_EVIDENCE {}.
        #    Revoked dimensions stay UNAVAILABLE {}; NO 85% minutes default; ZERO monetary fields.
        sg_no_dest = ml_tacticrl.build_signing_report(
            model_release_id=_REL_M3,
            input_snapshot_id=_SNAP_ID,
            cache_inputs=_base_cache_inputs("signing"),
            portable_profile={"portable_quality_score": 0.81, "observed_minutes": 1820},
            destination_profile_available=False,
            conditional_production={"pred_shots_xg_per_90": 0.41},
            m1_release_id=_REL_M1,
        )
        dim_map = {d.dimension: d for d in sg_no_dest.dimensions}
        self.assertEqual(dim_map["portable_quality"].status, "SUPPORTED")
        self.assertEqual(dim_map["immediate_fit"].status, "INSUFFICIENT_EVIDENCE")
        self.assertEqual(dim_map["immediate_fit"].metric_values, {})
        for revoked in ("teammate_redistribution", "unlocked_plans", "adaptation_burden"):
            self.assertEqual(dim_map[revoked].status, "UNAVAILABLE")
            self.assertEqual(dim_map[revoked].metric_values, {})

        # 5. Positive schema rejects unlisted keys (e.g., 85% utilization default, teammate arrows, disguised euro key).
        for bad_dim in (
            ml_tacticrl.DecisionDimensionPayload(
                dimension="immediate_fit",
                status="EXPLORATORY",
                metric_values={"conditional_min_minutes": 180, "expected_minutes_share": 0.85},
                uncertainty={},
                support_counts={},
                reason_codes=(),
            ),
            ml_tacticrl.DecisionDimensionPayload(
                dimension="teammate_redistribution",
                status="UNAVAILABLE",
                metric_values={"teammate_arrows": [{"to": 12, "delta": 0.04}]},
                uncertainty={},
                support_counts={},
                reason_codes=(),
            ),
            ml_tacticrl.DecisionDimensionPayload(
                dimension="portable_quality",
                status="SUPPORTED",
                metric_values={"portable_quality_score": 0.8, "predicted_value_eur": 35_000_000},
                uncertainty={},
                support_counts={},
                reason_codes=(),
            ),
            ml_tacticrl.DecisionDimensionPayload(
                dimension="portable_quality",
                status="SUPPORTED",
                metric_values={"portable_quality_score": 0.8},
                uncertainty={"nested": {"suggested_fee": 20.0}},
                support_counts={},
                reason_codes=(),
            ),
        ):
            with self.assertRaises(ml_tacticrl.TacticRLContractError):
                ml_tacticrl.validate_dimension_payload(bad_dim)

    def test_content_based_cache_key_sensitive_to_revisions(self):
        base = ml_tacticrl.compute_request_sha256(_base_cache_inputs("halftime", event_revision="rev-1"))
        rev2 = ml_tacticrl.compute_request_sha256(_base_cache_inputs("halftime", event_revision="rev-2"))
        m1_new = ml_tacticrl.compute_request_sha256(
            _base_cache_inputs("halftime", event_revision="rev-1", m1_release_sha256=_sha("m1-v52"))
        )
        self.assertNotEqual(base, rev2)
        self.assertNotEqual(base, m1_new)


@required(DSN and psycopg, "requires disposable local agg DB (VEGA_V2_AGG_TEST_DSN) and psycopg")
class TacticRLPgIntegrationTests(unittest.TestCase):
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

    def test_schema_constraints_caching_immutability_and_zero_temp_blocks(self):
        as_of_now = datetime(2026, 12, 12, 14, 0, tzinfo=timezone.utc)
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            for rel_id, program, ver, sha_hex in (
                (_REL_M1, "m1_lem", "5.1.0", "e510585000000000000000000000000000000000"),
                (_REL_M2, "m2_matchnet", "5.1.0", "2222222222222222222222222222222222222222"),
                (_REL_M3, "m3_tacticrl", "3.1.0", "8696b4a911d1450dfb351b8b88213b8badf9390e"),
            ):
                payload = {"program": program, "model_version": ver}
                ml_registry.admit_release(
                    self.db,
                    ml_registry.ReleaseManifest(
                        release_id=rel_id,
                        program=program,
                        model_version=ver,
                        git_sha=sha_hex,
                        schema_version="3.1",
                        trained_through=datetime(2026, 6, 30, tzinfo=timezone.utc),
                        frozen_at=as_of_now,
                        manifest_sha256=ml_registry.compute_manifest_sha256(payload),
                        artifact_uri=f"modal://vega-runs/{program}/",
                        artifact_sha256=_sha(f"bundle-{program}"),
                        feature_schema_sha256=_sha(f"schema-{program}"),
                        registry_sha256=_sha(f"reg-{program}"),
                        runtime_digest="sha256:" + _sha(f"rt-{program}").hex(),
                        scientific_status="shadow_admitted",
                        permitted_uses=("historical_asof", "prospective_shadow"),
                        manifest_payload=payload,
                    ),
                )
            ml_registry.register_input_snapshot(
                self.db,
                ml_registry.InputSnapshotSpec(
                    snapshot_id=_SNAP_ID,
                    as_of=as_of_now,
                    observation_cutoff=as_of_now,
                    identity_map_sha256=_sha("idmap"),
                    source_manifest_sha256=_sha("src"),
                    source_manifest_uri="modal://vega-runs/03_vega_tactic_rl/v3_1/manifest.json",
                ),
            )

            # 1. Persist prematch, halftime, and signing reports + verify content-hash cache hit preserves xmin.
            grid_bytes, _, _ = ml_grid.encode_score_grid(_sample_grid(17).tolist(), expected_size=17)
            pm = ml_tacticrl.build_prematch_report(
                model_release_id=_REL_M3,
                input_snapshot_id=_SNAP_ID,
                cache_inputs=_base_cache_inputs("prematch"),
                anchor_grid_bytes=grid_bytes,
                anchor_grid_shape=(17, 17),
                repertoire_probs={"short": 0.55, "direct": 0.25, "wing": 0.20},
                repertoire_exposure=38.0,
                m2_release_id=_REL_M2,
            )
            rid1, ins1 = ml_tacticrl.persist_decision_report(self.db, pm)
            self.assertTrue(ins1)
            xmin1 = self.db.execute(
                "SELECT xmin::text FROM ml_shadow.decision_reports WHERE report_id = %s", (rid1,)
            ).fetchone()[0]

            # Re-submitting identical content returns cached report_id without mutating xmin!
            rid2, ins2 = ml_tacticrl.persist_decision_report(self.db, pm)
            self.assertFalse(ins2)
            self.assertEqual(rid1, rid2)
            xmin2 = self.db.execute(
                "SELECT xmin::text FROM ml_shadow.decision_reports WHERE report_id = %s", (rid1,)
            ).fetchone()[0]
            self.assertEqual(xmin1, xmin2)

            cached = ml_tacticrl.load_cached_decision_report(self.db, pm.request_sha256)
            self.assertIsNotNone(cached)
            self.assertEqual(cached["report_id"], rid1)

            ht = ml_tacticrl.build_halftime_report(
                model_release_id=_REL_M3,
                input_snapshot_id=_SNAP_ID,
                cache_inputs=_base_cache_inputs("halftime"),
                home_score_ht=1,
                away_score_ht=1,
                first_half_consistent=True,
                livewp_wdl=(0.40, 0.35, 0.25),
                base_remaining_grid=_sample_grid(9),
                m1_release_id=_REL_M1,
            )
            _, ins_ht = ml_tacticrl.persist_decision_report(self.db, ht)
            self.assertTrue(ins_ht)

            sg = ml_tacticrl.build_signing_report(
                model_release_id=_REL_M3,
                input_snapshot_id=_SNAP_ID,
                cache_inputs=_base_cache_inputs("signing"),
                portable_profile={"portable_quality_score": 0.78, "observed_minutes": 1950},
                destination_profile_available=True,
                conditional_production={
                    "pred_shots_xg_per_90": 0.38,
                    "pred_prog_passes_per_90": 5.2,
                    "pred_def_actions_per_90": 1.9,
                },
                m1_state_overlap_cosine=0.84,
                m1_release_id=_REL_M1,
            )
            _, ins_sg = ml_tacticrl.persist_decision_report(self.db, sg)
            self.assertTrue(ins_sg)

            # 2. Persist conditional club repertoire (M=3, opponent_style_in_forecast=false) & verify idempotence.
            n_rep1 = ml_tacticrl.persist_repertoire_profile(
                self.db,
                release_id=_REL_M3,
                snapshot_id=_SNAP_ID,
                team_id=501,
                competition_scope="EPL",
                context_bucket="level_ht",
                opportunity_type="buildup_given_pass",
                probabilities={"short": 0.55, "direct": 0.25, "wing": 0.20},
                effective_exposure=38.0,
            )
            self.assertEqual(n_rep1, 3)
            n_rep2 = ml_tacticrl.persist_repertoire_profile(
                self.db,
                release_id=_REL_M3,
                snapshot_id=_SNAP_ID,
                team_id=501,
                competition_scope="EPL",
                context_bucket="level_ht",
                opportunity_type="buildup_given_pass",
                probabilities={"short": 0.55, "direct": 0.25, "wing": 0.20},
                effective_exposure=38.0,
            )
            self.assertEqual(n_rep2, 0)

            # 3. Verify SQL CHECK constraints & immutability triggers physically block violations.
            with self.assertRaises(psycopg.errors.CheckViolation):
                with self.db.transaction():
                    self.db.execute(
                        """
                        INSERT INTO ml_shadow.decision_dimensions (report_id, dimension, status, metric_values)
                        VALUES (%s, 'teammate_redistribution_bad', 'UNAVAILABLE', '{"delta": 0.1}'::jsonb)
                        """,
                        (rid1,),
                    )

            with self.assertRaises(psycopg.errors.CheckViolation):
                with self.db.transaction():
                    self.db.execute(
                        """
                        INSERT INTO ml_shadow.decision_dimensions (report_id, dimension, status, metric_values)
                        VALUES (%s, 'tactical_bad', 'ABSTAIN', '{"tactical_uplift_pts": 0.05}'::jsonb)
                        """,
                        (rid1,),
                    )

            with self.assertRaises(psycopg.errors.CheckViolation):
                with self.db.transaction():
                    self.db.execute(
                        """
                        INSERT INTO ml_shadow.repertoire_profiles (
                            release_id, snapshot_id, team_id, competition_scope, context_bucket,
                            opportunity_type, choice_category, conditional_probability,
                            effective_exposure, opponent_style_in_forecast
                        )
                        VALUES (%s, %s, 501, 'EPL', 'bad', 'buildup_given_pass', 'short', 0.5, 10.0, true)
                        """,
                        (_REL_M3, _SNAP_ID),
                    )

            # Under vega_ml_writer, UPDATE is denied by least-privilege grants; even owner is blocked by trigger.
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                with self.db.transaction():
                    self.db.execute(
                        "UPDATE ml_shadow.decision_reports SET decision_status = 'UNAVAILABLE' WHERE report_id = %s",
                        (rid1,),
                    )

            # 4. EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) -> 0 Temp Written Blocks.
            plan = self.db.execute(
                """
                EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
                SELECT r.report_id, r.decision_status, d.dimension, d.status
                FROM ml_shadow.decision_reports r
                JOIN ml_shadow.decision_dimensions d ON d.report_id = r.report_id
                WHERE r.request_sha256 = %s
                """,
                (pm.request_sha256,),
            ).fetchone()[0]

            def _max_temp_written(node: dict) -> int:
                val = int(node.get("Temp Written Blocks", 0))
                for child in node.get("Plans", []):
                    val = max(val, _max_temp_written(child))
                return val

            self.assertEqual(_max_temp_written(plan[0]["Plan"]), 0)

        # Verify owner-level immutability trigger and ZERO vega_read privileges.
        with self.db.transaction():
            with self.assertRaises(psycopg.errors.RestrictViolation):
                with self.db.transaction():
                    self.db.execute(
                        "UPDATE ml_shadow.decision_reports SET decision_status = 'UNAVAILABLE' WHERE report_id = %s",
                        (rid1,),
                    )
            for tbl in ("decision_reports", "decision_dimensions", "repertoire_profiles"):
                has_sel = self.db.execute(
                    "SELECT has_table_privilege('vega_read', %s, 'SELECT')",
                    (f"ml_shadow.{tbl}",),
                ).fetchone()[0]
                self.assertFalse(has_sel, f"vega_read must have ZERO access to ml_shadow.{tbl}")


if __name__ == "__main__":
    unittest.main()
