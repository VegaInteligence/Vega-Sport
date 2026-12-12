"""Tests for Vega-LEM v5.1 GK Fisher-EB frozen prior, Atomic A2, and Family A/B representations."""

from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import urlparse
from uuid import UUID

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from prerequisites import required  # noqa: E402
from vega import ml_lem_ingest, ml_lem_profiles, ml_registry  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")
_REL_LEM = UUID("20261212-0000-4000-8000-000000000052")
_SNAP_ID = UUID("20261212-0000-4000-8000-000000000152")


def _sha(label: str) -> bytes:
    return hashlib.sha256(label.encode("utf-8")).digest()


def _build_rep_parquet(path: Path, *, family: str, as_of_date: date, entity_rows: list[tuple[str, str, str, int]]) -> dict:
    cols: dict[str, list] = {c: [] for c in ml_lem_profiles.REP_REQUIRED_COLUMNS}
    for et, eid, role, n_act in entity_rows:
        counts = np.full(16, n_act / 16.0)
        ch = np.linspace(-0.2, 0.2, 8) * n_act
        ex = np.linspace(-0.1, 0.1, 16) * (n_act / 16.0)
        sm = ml_lem_profiles.compute_smoothed_representation_from_sufficient_stats(
            n_actions=n_act, occ_counts=counts, choice_sums=ch, exec_sums=ex
        )
        for k, v in enumerate(sm["occupancy_vec"]):
            cols[f"occ_pc{k}"].append(v)
        for k, v in enumerate(sm["choice_vec"]):
            cols[f"choice_{k}"].append(v)
        for k, v in enumerate(sm["state_prob_vec"]):
            cols[f"state_prob_{k}"].append(v)
        for k, v in enumerate(sm["exec_vec"]):
            cols[f"q_exec_state_{k}"].append(v)
        cols["exec_per_100"].append(0.15)
        cols["n_actions_prior"].append(n_act)
        cols["posterior_se_bound"].append(1.0 / math.sqrt(max(1, n_act)))
        cols["entity_id"].append(eid)
        cols["role_group"].append(role)
        cols["entity_type"].append(et)
        cols["as_of_date"].append(as_of_date.isoformat())
        cols["as_of_utc"].append(f"{as_of_date.isoformat()}T23:59:59+00:00")
        cols["latest_source_event_utc"].append(f"{as_of_date.isoformat()}T21:00:00+00:00")
        cols["role_as_of"].append(as_of_date.isoformat())
        cols["encoder_train_end"].append("2025-12-31" if family == "B" else None)
        cols["basis_fit_end"].append("2025-12-31" if family == "B" else None)
        cols["baseline_fit_end"].append("2025-12-31")
        cols["encoder_version"].append("v4_frozen" if family == "B" else "fixed_4x4_grid")
        cols["family"].append(family)
        cols["schema_version"].append("5.1")
        cols["coverage_status"].append("sufficient")
        cols["is_strict_asof"].append(True)

    pq.write_table(pa.table(cols), path)
    return {
        "artifact_name": f"chronological_player_club_reps_v5_1_{family.lower()}",
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "schema_version": "5.1",
        "scientific_status": "VALIDATED",
        "n_rows": len(entity_rows),
        "primary_key": ["as_of_date", "entity_type", "entity_id", "role_group"],
        "columns": list(ml_lem_profiles.REP_REQUIRED_COLUMNS),
        "family": family,
        "regime": "historical_asof",
        "is_strict_asof": True,
    }


def _build_atomic_a2_parquet(path: Path) -> dict:
    data = {
        "split": ["test_2026", "test_2026"],
        "arm": ["A2", "A2"],
        "player_id": ["opta_p_10", "opta_p_missing"],
        "position_group": ["FW", "MF"],
        "n_spadl_actions": [420, 180],
        "atomic_lem_vaep_raw_per_100": [0.42, -0.05],
        "atomic_lem_vaep_eb_per_100": [0.31, -0.02],
        "A2": [0.31, -0.02],
        "schema_version": ["5.1", "5.1"],
        "regime": ["research_only", "research_only"],
    }
    pq.write_table(pa.table(data), path)
    return {
        "artifact_name": "atomic_a2_v5_1",
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "schema_version": "5.1",
        "scientific_status": "VALIDATED",
        "n_rows": 2,
        "primary_key": ["split", "player_id"],
        "columns": list(data.keys()),
        "regime": "research_only",
        "is_strict_asof": False,
    }


class LemProfilesOfflineMathTest(unittest.TestCase):
    def test_gk_fisher_eb_frozen_prior_and_unattributed_shots(self):
        shots = [
            {"goalkeeper_id": 101, "psxg": 0.4, "is_goal": False, "is_on_target": True, "has_valid_gm102": True, "is_penalty": False},
            {"goalkeeper_id": 101, "psxg": 0.2, "is_goal": False, "is_on_target": True, "has_valid_gm102": True, "is_penalty": False},
            {"goalkeeper_id": 101, "psxg": 0.8, "is_goal": True, "is_on_target": True, "has_valid_gm102": True, "is_penalty": True},  # excluded!
            {"goalkeeper_id": None, "psxg": 0.5, "is_goal": False, "is_on_target": True, "has_valid_gm102": True, "is_penalty": False},  # unattributed!
            {"goalkeeper_id": 101, "psxg": None, "is_goal": False, "is_on_target": False, "has_valid_gm102": False, "is_penalty": False},
        ]
        ev = ml_lem_profiles.compute_goalkeeper_match_evidence(shots, penalty_policy="exclude_penalties")
        self.assertEqual(ev[101]["eligible_shots"], 2)
        self.assertEqual(ev[101]["unattributed_shots"], 1)
        self.assertAlmostEqual(ev[101]["score_sum"], -0.6, places=12)
        expected_info = 0.4 * 0.6 + 0.2 * 0.8
        self.assertAlmostEqual(ev[101]["fisher_information"], expected_info, places=12)

        eb = ml_lem_profiles.shrink_goalkeeper_fisher_eb(
            score_sum=ev[101]["score_sum"],
            fisher_information=ev[101]["fisher_information"],
            prior_precision=10.0,
        )
        self.assertAlmostEqual(eb["theta_eb"], -0.6 / (expected_info + 10.0), places=12)
        self.assertAlmostEqual(eb["posterior_sd"], 1.0 / math.sqrt(expected_info + 10.0), places=12)
        self.assertEqual(eb["coverage_status"], "low_information")

    def test_leave_player_out_club_subtraction_exact_v51_parity(self):
        club_total = {
            "n": 100.0,
            "occ_counts": np.full(16, 6.25),
            "choice_sums": np.full(8, 2.0),
            "exec_sums": np.full(16, 0.5),
        }
        focal_player = {
            "n": 40.0,
            "occ_counts": np.full(16, 2.5),
            "choice_sums": np.full(8, 0.8),
            "exec_sums": np.full(16, 0.2),
        }
        lpo = ml_lem_profiles.compute_leave_player_out_club_profile(club_stats=club_total, player_contrib=focal_player)
        self.assertIsNotNone(lpo)
        self.assertEqual(lpo["n_actions_prior"], 60)
        np.testing.assert_allclose(lpo["occupancy_vec"], np.full(16, 3.75 / (60.0 + 50.0)), atol=1e-12)
        np.testing.assert_allclose(lpo["choice_vec"], np.full(8, 1.2 / (60.0 + 50.0)), atol=1e-12)
        np.testing.assert_allclose(lpo["state_prob_vec"], np.full(16, (3.75 + 0.5) / (60.0 + 8.0)), atol=1e-12)
        np.testing.assert_allclose(lpo["exec_vec"], np.full(16, 0.3 / (3.75 + 30.0)), atol=1e-12)

        # If focal player accounted for ALL actions at (club, role), leave-out returns None (never substitutes player!).
        self.assertIsNone(
            ml_lem_profiles.compute_leave_player_out_club_profile(club_stats=club_total, player_contrib=club_total)
        )


@required(DSN and psycopg, "requires disposable local agg DB (VEGA_V2_AGG_TEST_DSN) and psycopg")
class MlLemProfilesRepsPgTest(unittest.TestCase):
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

    def test_gk_profiles_atomic_a2_and_family_ab_anti_backdate_pg18(self):
        with self.db.transaction():
            self.db.execute("INSERT INTO core.teams(id, name) VALUES (9611, 'Rep Club') ON CONFLICT DO NOTHING")
            self.db.execute("INSERT INTO core.players(id, name) VALUES (9621, 'Rep GK'), (9622, 'Rep FW') ON CONFLICT DO NOTHING")
            self.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES
                     ('team', 'opta', 'opta_t_9611', 9611),
                     ('player', 'opta', 'opta_p_10', 9622)
                   ON CONFLICT DO NOTHING"""
            )
        payload = {"program": "m1_lem", "model_version": "vega-lem-v5.1-reps"}
        rel = ml_registry.ReleaseManifest(
            release_id=_REL_LEM,
            program="m1_lem",
            model_version="vega-lem-v5.1-reps",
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

            # 1. GK Fisher-EB evidence + frozen-prior profile.
            shots = [
                {"goalkeeper_id": 9621, "psxg": 0.5, "is_goal": False, "is_on_target": True, "has_valid_gm102": True, "is_penalty": False}
                for _ in range(8)
            ]
            ins = ml_lem_profiles.persist_goalkeeper_match_evidence(
                self.db, release_id=_REL_LEM, season_id=2026, match_id=96501, shots=shots, as_of=as_of_now
            )
            self.assertEqual(ins, 1)
            prof = ml_lem_profiles.build_goalkeeper_profiles(
                self.db,
                release_id=_REL_LEM,
                snapshot_id=_SNAP_ID,
                universe="men",
                prior_id="lem_v5_1_frozen_tau2_0_1",
                prior_precision=10.0,
                as_of=as_of_now,
            )
            self.assertEqual(prof, {"goalkeepers_evaluated": 1, "profiles_inserted": 1})

            # 2. Atomic A2 distinct metric_id + descriptive_research_only.
            with tempfile.TemporaryDirectory() as tmp:
                a2_path = Path(tmp) / "atomic_a2.parquet"
                a2_m = _build_atomic_a2_parquet(a2_path)
                a2_res = ml_lem_profiles.ingest_atomic_a2_parquet(
                    self.db, release_id=_REL_LEM, snapshot_id=_SNAP_ID, manifest=a2_m, parquet_path=a2_path
                )
                self.assertEqual(a2_res, {"rows_read": 2, "rows_inserted": 1, "exclusions_logged": 1})

                # 3. Family A & Family B representations + anti-backdating Family B!
                fam_a_p = Path(tmp) / "reps_a.parquet"
                fam_a_m = _build_rep_parquet(
                    fam_a_p,
                    family="A",
                    as_of_date=date(2026, 6, 30),
                    entity_rows=[("player", "opta_p_10", "FW", 120), ("club_role", "opta_t_9611", "FW", 300)],
                )
                res_a = ml_lem_profiles.ingest_representation_snapshots_parquet(
                    self.db,
                    release_id=_REL_LEM,
                    manifest=fam_a_m,
                    parquet_path=fam_a_p,
                    contribution_sha256=_sha("contrib_a"),
                    expected_family="A",
                )
                self.assertEqual(res_a, {"rows_read": 2, "rows_inserted": 2, "exclusions_logged": 0})

                fam_b_bad = Path(tmp) / "reps_b_backdated.parquet"
                fam_b_bad_m = _build_rep_parquet(
                    fam_b_bad,
                    family="B",
                    as_of_date=date(2024, 12, 31),
                    entity_rows=[("player", "opta_p_10", "FW", 120)],
                )
                with self.assertRaises(ml_lem_ingest.LemAdmissionError):
                    ml_lem_profiles.ingest_representation_snapshots_parquet(
                        self.db,
                        release_id=_REL_LEM,
                        manifest=fam_b_bad_m,
                        parquet_path=fam_b_bad,
                        contribution_sha256=_sha("contrib_b"),
                        expected_family="B",
                    )

        # Verify distinct metric_id and EXPLAIN 0 Temp Written Blocks.
        a2_row = self.db.execute(
            "SELECT metric_id, is_strict_asof, evidence_status, shrunken_value FROM ml_shadow.player_contributions WHERE release_id = %s",
            (_REL_LEM,),
        ).fetchone()
        self.assertEqual(a2_row, ("atomic_receiving_contribution", False, "descriptive_research_only", 0.31))

        plan = self.db.execute(
            """EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
               SELECT entity_type, entity_id, role_group, exec_per_100
               FROM ml_shadow.representation_snapshots
               WHERE release_id = %s AND family = 'A' AND entity_type = 'player' AND entity_id = 9622
               ORDER BY as_of_utc DESC LIMIT 1""",
            (_REL_LEM,),
        ).fetchone()[0]
        self.assertEqual(plan[0]["Plan"].get("Temp Written Blocks", 0), 0)


if __name__ == "__main__":
    unittest.main()
