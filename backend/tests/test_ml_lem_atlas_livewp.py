"""Tests for offline exact Atlas similarity neighbors (PR 15) and LiveWP v2.1 Arm 4/5 checkpoints (PR 16)."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import urlparse
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from prerequisites import required  # noqa: E402
from vega import forecast, ml_lem_atlas_livewp, ml_registry  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")
_REL_LEM = UUID("20261212-0000-4000-8000-000000000053")
_SNAP_ID = UUID("20261212-0000-4000-8000-000000000153")


def _sha(label: str) -> bytes:
    return hashlib.sha256(label.encode("utf-8")).digest()


def _synthetic_livewp_bundle() -> dict:
    m1 = [0.5 * i for i in range(125)]
    rem1 = [max(0.5, 47.9 - x) for x in m1]
    m2 = [45.0 + 0.5 * i for i in range(135)]
    rem2 = [max(0.5, 95.7 - x) for x in m2]
    arms = {}
    for arm, dim in ml_lem_atlas_livewp.LIVEWP_ARM_DIMS.items():
        arms[arm] = {
            "mean": [0.0] * dim,
            "scale": [1.0] * dim,
            "weights": [
                [0.02 if i % 2 == 0 else -0.01 for i in range(dim)],
                [-0.015 if i % 2 == 0 else 0.015 for i in range(dim)],
            ],
        }
    return {
        "schema_version": "5.1",
        "primary": "4",
        "shadow": "5",
        "survival": {
            "mean_t1": 47.9,
            "mean_t2_dur": 50.7,
            "r0": 98.6,
            "m1_grid": m1,
            "rem1": rem1,
            "m2_grid": m2,
            "rem2": rem2,
        },
        "analytical": {
            "a_m2": 0.085,
            "a_m1": 0.133,
            "a_p1": 0.052,
            "a_p2": 0.099,
            "delta_own": -0.521,
            "delta_opp": 0.444,
        },
        "arms": arms,
    }


class AtlasAndLiveWpOfflineTest(unittest.TestCase):
    def test_exact_cosine_neighbors_separates_gk_and_never_synthesizes_missing(self):
        pool = [
            {"entity_id": 10, "role_group": "FW", "vector": [1.0, 0.0, 0.0, 0.0]},
            {"entity_id": 11, "role_group": "FW", "vector": [0.9, 0.43588989, 0.0, 0.0]},
            {"entity_id": 12, "role_group": "MF", "vector": [1.0, 0.0, 0.0, 0.0]},
            {"entity_id": 20, "role_group": "GK", "vector": [1.0, 0.0, 0.0, 0.0]},
            {"entity_id": 21, "role_group": "GK", "vector": [0.8, 0.6, 0.0, 0.0]},
        ]
        # Same-role only: FW 10 matches ONLY FW 11 (never GK 20 or MF 12).
        same = ml_lem_atlas_livewp.compute_exact_cosine_neighbors(pool, top_k=5, same_role_only=True)
        self.assertEqual([n["neighbor_entity_id"] for n in same[10]], [11])
        self.assertEqual([n["neighbor_entity_id"] for n in same[20]], [21])
        self.assertAlmostEqual(same[20][0]["cosine_similarity"], 0.8, places=6)
        self.assertNotIn(999, same)  # Absent player never gets a synthetic neighbor!

        # Cross-role outfield still NEVER mixes goalkeepers into outfield pool!
        cross = ml_lem_atlas_livewp.compute_exact_cosine_neighbors(pool, top_k=5, same_role_only=False)
        self.assertEqual([n["neighbor_entity_id"] for n in cross[10]], [12, 11])
        self.assertNotIn(20, [n["neighbor_entity_id"] for n in cross[10]])

    def test_livewp_v21_kickoff_parity_halftime_scores_2h_invariance_and_pca_ban(self):
        bundle = _synthetic_livewp_bundle()
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "livewp.json"
            fp.write_text(json.dumps(bundle), encoding="utf-8")
            sha = hashlib.sha256(fp.read_bytes()).digest()
            loaded = ml_lem_atlas_livewp.load_livewp_serving_bundle(fp, expected_sha256=sha)
            self.assertEqual(loaded["schema_version"], "5.1")

            # Permanently reject PCA bundles.
            bad_pca = Path(tmp) / "livewp_pca.json"
            bad_pca.write_text(json.dumps({**bundle, "pca_components": [[1.0]]}), encoding="utf-8")
            with self.assertRaises(ml_lem_atlas_livewp.LiveWpContractError):
                ml_lem_atlas_livewp.load_livewp_serving_bundle(bad_pca)

        # Kickoff pinning: period=1, minute=0, 0-0 -> tau == 1.0 -> exact pre-match Dixon-Coles 1X2!
        lh, la, rho = 1.45, 1.10, -0.06
        ko_pred = ml_lem_atlas_livewp.predict_livewp_checkpoint(
            model=bundle,
            arm="4",
            period_id=1,
            minute=0.0,
            home_score=0,
            away_score=0,
            red_cards_home=0,
            red_cards_away=0,
            lam_h_pre=lh,
            lam_a_pre=la,
            rho=rho,
            features=[0.25] * 43,
        )
        self.assertAlmostEqual(ko_pred["tau"], 1.0, places=12)
        dc_grid = forecast.score_grid(lh, la, rho)
        dc_h, dc_d, dc_a = forecast.outcome(dc_grid)
        self.assertAlmostEqual(ko_pred["p_home"], dc_h, places=5)
        self.assertAlmostEqual(ko_pred["p_draw"], dc_d, places=5)
        self.assertAlmostEqual(ko_pred["p_away"], dc_a, places=5)
        self.assertAlmostEqual(ko_pred["p_home"] + ko_pred["p_draw"] + ko_pred["p_away"], 1.0, places=12)

        # Halftime score accounting across 0-0, 1-0, 0-1, 1-1, 3-2: leading team has higher win prob & simplex holds!
        ht_probs = {}
        for hs, as_ in ((0, 0), (1, 0), (0, 1), (1, 1), (3, 2)):
            p = ml_lem_atlas_livewp.predict_livewp_checkpoint(
                model=bundle,
                arm="4",
                period_id=1,
                minute=45.0,
                home_score=hs,
                away_score=as_,
                red_cards_home=0,
                red_cards_away=0,
                lam_h_pre=lh,
                lam_a_pre=la,
                rho=rho,
                features=[0.1] * 43,
                is_halftime=True,
            )
            self.assertAlmostEqual(p["p_home"] + p["p_draw"] + p["p_away"], 1.0, places=12)
            ht_probs[(hs, as_)] = p
        self.assertGreater(ht_probs[(1, 0)]["p_home"], ht_probs[(0, 0)]["p_home"])
        self.assertGreater(ht_probs[(0, 1)]["p_away"], ht_probs[(0, 0)]["p_away"])
        self.assertGreater(ht_probs[(3, 2)]["p_home"], ht_probs[(1, 1)]["p_home"])

        # Gate C: appending any second-half event leaves first-half state digest byte-identical!
        p1_events = [
            {"period_id": 1, "seq": 1, "minute": 10, "second": 5, "event_type": "shot", "team_id": 1, "is_goal": True},
            {"period_id": 1, "seq": 2, "minute": 41, "second": 20, "event_type": "pass", "team_id": 2, "is_goal": False},
        ]
        d_before = ml_lem_atlas_livewp.compute_first_half_state_digest(p1_events)
        d_after = ml_lem_atlas_livewp.compute_first_half_state_digest(
            p1_events + [
                {"period_id": 2, "seq": 3, "minute": 60, "second": 0, "event_type": "goal", "team_id": 2, "is_goal": True},
                {"period_id": 2, "seq": 4, "minute": 88, "second": 40, "event_type": "red_card", "team_id": 1, "is_red": True},
            ]
        )
        self.assertEqual(d_before, d_after)


@required(DSN and psycopg, "requires disposable local agg DB (VEGA_V2_AGG_TEST_DSN) and psycopg")
class MlLemAtlasLiveWpPgTest(unittest.TestCase):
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

    def test_persist_neighbors_and_livewp_checkpoints_arm5_shadow_guard_and_explain(self):
        payload = {"program": "m1_lem", "model_version": "vega-lem-v5.1-atlas-livewp"}
        rel = ml_registry.ReleaseManifest(
            release_id=_REL_LEM,
            program="m1_lem",
            model_version="vega-lem-v5.1-atlas-livewp",
            git_sha="e510585000000000000000000000000000000000",
            schema_version="5.1",
            trained_through=datetime(2026, 9, 30, tzinfo=timezone.utc),
            frozen_at=datetime(2026, 12, 12, tzinfo=timezone.utc),
            manifest_sha256=ml_registry.compute_manifest_sha256(payload),
            artifact_uri="modal://vega-runs/01_vega_lem/v5_1/",
            artifact_sha256=_sha("bundle"),
            feature_schema_sha256=_sha("fs"),
            registry_sha256=_sha("reg"),
            runtime_digest="sha256:" + _sha("rt").hex(),
            scientific_status="shadow_admitted",
            permitted_uses=("historical_asof", "completed_match_serving"),
            manifest_payload=payload,
        )
        as_of_now = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc)
        bundle = _synthetic_livewp_bundle()

        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            ml_registry.admit_release(self.db, rel)
            ml_registry.register_input_snapshot(
                self.db,
                ml_registry.InputSnapshotSpec(
                    snapshot_id=_SNAP_ID,
                    as_of=as_of_now,
                    observation_cutoff=as_of_now,
                    identity_map_sha256=_sha("idmap"),
                    source_manifest_sha256=_sha("src"),
                    source_manifest_uri="modal://vega-runs/01_vega_lem/v5_1/manifest.json",
                ),
            )

            # 1. Persist exact Atlas similarity neighbors (idempotent reload!).
            pool = [
                {"entity_id": 1001, "role_group": "FW", "vector": [1.0, 0.0, 0.0]},
                {"entity_id": 1002, "role_group": "FW", "vector": [0.95, 0.31225, 0.0]},
                {"entity_id": 1003, "role_group": "FW", "vector": [0.2, 0.9798, 0.0]},
            ]
            r1 = ml_lem_atlas_livewp.persist_similarity_neighbors(
                self.db,
                release_id=_REL_LEM,
                snapshot_id=_SNAP_ID,
                family="A",
                anchor_entity_kind="player",
                items=pool,
                source_embedding_sha256=_sha("emb_a"),
                top_k=2,
            )
            self.assertEqual(r1, {"anchors_processed": 3, "neighbors_inserted": 6})
            r2 = ml_lem_atlas_livewp.persist_similarity_neighbors(
                self.db,
                release_id=_REL_LEM,
                snapshot_id=_SNAP_ID,
                family="A",
                anchor_entity_kind="player",
                items=pool,
                source_embedding_sha256=_sha("emb_a"),
                top_k=2,
            )
            self.assertEqual(r2["neighbors_inserted"], 0)

            # 2. Persist LiveWP v2.1 Arm 4 (replay_only) and Arm 5 (shadow); reject Arm 5 as primary_live!
            pred4 = ml_lem_atlas_livewp.predict_livewp_checkpoint(
                model=bundle, arm="4", period_id=1, minute=45.0, home_score=1, away_score=0,
                red_cards_home=0, red_cards_away=0, lam_h_pre=1.5, lam_a_pre=1.1, rho=-0.06,
                features=[0.05] * 43, is_halftime=True,
            )
            pred5 = ml_lem_atlas_livewp.predict_livewp_checkpoint(
                model=bundle, arm="5", period_id=1, minute=45.0, home_score=1, away_score=0,
                red_cards_home=0, red_cards_away=0, lam_h_pre=1.5, lam_a_pre=1.1, rho=-0.06,
                features=[0.05] * 52, is_halftime=True,
            )
            c4 = ml_lem_atlas_livewp.persist_livewp_checkpoint(
                self.db,
                release_id=_REL_LEM,
                season_id=2026,
                match_id=97001,
                arm="4",
                checkpoint_id="45m_HT",
                event_revision=1,
                period_id=1,
                checkpoint_at=as_of_now,
                requested_match_minute=45.0,
                last_event_seq=412,
                latest_event_received_at=as_of_now,
                input_state_sha256=_sha("state_ht"),
                home_score=1,
                away_score=0,
                red_cards_home=0,
                red_cards_away=0,
                active_xi_hash=_sha("xi_ht"),
                prediction=pred4,
                serving_status="replay_only",
            )
            c5 = ml_lem_atlas_livewp.persist_livewp_checkpoint(
                self.db,
                release_id=_REL_LEM,
                season_id=2026,
                match_id=97001,
                arm="5",
                checkpoint_id="45m_HT",
                event_revision=1,
                period_id=1,
                checkpoint_at=as_of_now,
                requested_match_minute=45.0,
                last_event_seq=412,
                latest_event_received_at=as_of_now,
                input_state_sha256=_sha("state_ht"),
                home_score=1,
                away_score=0,
                red_cards_home=0,
                red_cards_away=0,
                active_xi_hash=_sha("xi_ht"),
                prediction=pred5,
                serving_status="shadow",
            )
            self.assertTrue(c4["inserted"] and c5["inserted"])

            with self.assertRaises(ml_lem_atlas_livewp.LiveWpContractError):
                ml_lem_atlas_livewp.persist_livewp_checkpoint(
                    self.db,
                    release_id=_REL_LEM,
                    season_id=2026,
                    match_id=97001,
                    arm="5",
                    checkpoint_id="60m",
                    event_revision=1,
                    period_id=2,
                    checkpoint_at=as_of_now,
                    requested_match_minute=60.0,
                    last_event_seq=550,
                    latest_event_received_at=as_of_now,
                    input_state_sha256=_sha("state_60"),
                    home_score=1,
                    away_score=0,
                    red_cards_home=0,
                    red_cards_away=0,
                    active_xi_hash=_sha("xi_60"),
                    prediction=pred5,
                    serving_status="primary_live",
                )

        # Verify EXPLAIN 0 Temp Written Blocks on both tables.
        plan = self.db.execute(
            """EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
               SELECT arm, checkpoint_id, p_home, p_draw, p_away
               FROM ml_shadow.live_probability_checkpoints
               WHERE season_id = 2026 AND match_id = 97001 AND arm = '4'
               ORDER BY checkpoint_at DESC""",
        ).fetchone()[0]
        self.assertEqual(plan[0]["Plan"].get("Temp Written Blocks", 0), 0)


if __name__ == "__main__":
    unittest.main()
