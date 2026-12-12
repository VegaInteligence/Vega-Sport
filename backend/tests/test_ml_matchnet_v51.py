"""Tests for Vega-MatchNet v5.1 (signed commit db5a8c6) Gate A/B admission & adapter (Phase 1 / PR 10)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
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
from vega import ml_ledger, ml_matchnet_v51, ml_observations, ml_registry  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")
_REL_M2 = UUID("20261212-0000-4000-8000-000000000072")
_SNAP_ID = UUID("20261212-0000-4000-8000-000000000172")
_EXP_ID = UUID("20270101-0000-4000-8000-000000000001")


def _sha_bytes(label: str) -> bytes:
    return hashlib.sha256(label.encode("utf-8")).digest()


def _create_fake_bundle(root: Path) -> tuple[Path, str]:
    """Create a synthetic MatchNet v5.1 bundle directory with exact constituent SHA-256 hashes."""
    files_content = {
        "predictor.pkl": b"fake-predictor-27-learners",
        "filters.pkl": b"fake-clean-a0-filter-state",
        "tm.pkl": b"fake-frozen-tm-snapshot",
    }
    file_hashes = {}
    for name, data in files_content.items():
        (root / name).write_bytes(data)
        file_hashes[name] = hashlib.sha256(data).hexdigest()

    meta = {
        "schema_version": "5.1",
        "through": ml_matchnet_v51.MATCHNET_V51_TRAINED_THROUGH,
        "native_models": ml_matchnet_v51.MATCHNET_V51_NATIVE_MODELS,
        "runtime": dict(ml_matchnet_v51.MATCHNET_V51_RUNTIME_PINS),
        "files": file_hashes,
        "replay_max_abs": {
            "archive_T60": 0.0,
            "archive_J2": 0.0,
            "predictor_T60": 0.0,
            "predictor_J2": 0.0,
            "restart_J2": 0.0,
            "restart_T60": 0.0,
        },
    }
    manifest_bytes = json.dumps(meta, sort_keys=True, indent=2).encode("utf-8")
    (root / "release.json").write_bytes(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    return root, manifest_sha


def _deterministic_17x17_runner(_bundle, validated_input):
    """Deterministic pure-Python 17x17 grid generator keyed only by horizon & team IDs."""
    h_id = int(validated_input["fixture"]["home_team_id"])
    a_id = int(validated_input["fixture"]["away_team_id"])
    lam_h = 1.45 + 0.01 * (h_id % 10) + (0.08 if validated_input["horizon"] == "T60" else 0.0)
    lam_a = 1.10 + 0.01 * (a_id % 10)
    raw = [
        [math.exp(-lam_h) * (lam_h**i) / math.factorial(i) * math.exp(-lam_a) * (lam_a**j) / math.factorial(j)
         for j in range(17)]
        for i in range(17)
    ]
    total = sum(sum(r) for r in raw)
    return {
        "grid": [[c / total for c in r] for r in raw],
        "feature_vector_sha256": f"fv:{validated_input['horizon']}:{h_id}:{a_id}",
    }


def _sample_issue_input(horizon: str = "J2", **overrides) -> dict:
    ko = datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc)
    cutoff = ko - timedelta(hours=1 if horizon == "T60" else 48)
    latest = cutoff - timedelta(minutes=15)
    hist_day = (ko.date() - timedelta(days=1 if horizon == "T60" else 3)).isoformat()
    base = {
        "match_id": "990001",
        "horizon": horizon,
        "kickoff": ko.isoformat(),
        "latest": latest.isoformat(),
        "fixture_asof": (latest - timedelta(hours=2)).isoformat(),
        "fixture": {
            "home_team_id": 101,
            "away_team_id": 202,
            "competition": "EPL",
            "is_neutral": False,
            "is_international": False,
        },
        "completed": [
            {
                "match": {
                    "match_id": "980001",
                    "match_date": "2026-12-20",
                    "is_international": False,
                    "stints": [{"duration": 90, "h": [1, 2], "a": [3, 4]}],
                },
                "available_at": "2026-12-20T22:00:00+00:00",
                "stint_xg_clean": [[1.1, 0.8]],
            }
        ],
        "history_through": hist_day,
        "lineup_uncertainty": 0.42,
        "public_snapshot": {
            "available_at": (latest - timedelta(days=1)).isoformat(),
            "latest_valuation_date": "2026-12-24",
            "latest_injury_onset_date": "2026-12-29",
        },
    }
    if horizon == "T60":
        base["h_starters"] = [[f"H{i}", "MF"] for i in range(1, 12)]
        base["a_starters"] = [[f"A{i}", "DF"] for i in range(1, 12)]
        base["xi_published"] = (latest - timedelta(minutes=5)).isoformat()
    base.update(overrides)
    return base


class MatchNetV51OfflineTests(unittest.TestCase):
    def test_gate_a_bundle_verification_rejects_tampering_and_bad_pins(self):
        with tempfile.TemporaryDirectory() as td:
            root, manifest_sha = _create_fake_bundle(Path(td))
            verified = ml_matchnet_v51.verify_matchnet_bundle(root, expected_manifest_sha256=manifest_sha)
            self.assertEqual(verified.native_models, 27)
            self.assertEqual(verified.manifest_sha256_hex, manifest_sha)
            # Validate full Gate A ReleaseManifest + constituent ArtifactSpec tuple offline
            manifest = ml_matchnet_v51.build_matchnet_v51_release_manifest(
                verified,
                release_id=_REL_M2,
                frozen_at=datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc),
            )
            validated = ml_registry.validate_release_manifest(manifest)
            self.assertEqual(len(validated["artifacts"]), 3)

            # Wrong out-of-band digest rejected before any artifact inspection
            with self.assertRaises(ml_matchnet_v51.MatchNetBundleError):
                ml_matchnet_v51.verify_matchnet_bundle(root, expected_manifest_sha256="0" * 64)

            # Tampered constituent file rejected
            (root / "filters.pkl").write_bytes(b"TAMPERED-STATE")
            with self.assertRaises(ml_matchnet_v51.MatchNetBundleError):
                ml_matchnet_v51.verify_matchnet_bundle(root, expected_manifest_sha256=manifest_sha)

    def test_gate_b_filtration_j2_xi_exclusion_uncertainty_cutoffs_and_zero_odds(self):
        # Valid J2 and T60 pass
        ml_matchnet_v51.validate_matchnet_issue_input(_sample_issue_input("J2"))
        ml_matchnet_v51.validate_matchnet_issue_input(_sample_issue_input("T60"))

        # 1. Target XI at J-2 physically forbidden
        with self.assertRaises(ml_matchnet_v51.MatchNetFiltrationError):
            ml_matchnet_v51.validate_matchnet_issue_input(
                _sample_issue_input("J2", h_starters=[[f"H{i}", "FW"] for i in range(1, 12)])
            )

        # 2. Negative lineup uncertainty (Astra sparse-squad bug) rejected
        with self.assertRaises(ml_matchnet_v51.MatchNetFiltrationError):
            ml_matchnet_v51.validate_matchnet_issue_input(_sample_issue_input("J2", lineup_uncertainty=-0.01))

        # 3. Valuation fresher than d-7 or injury fresher than d-3 rejected
        bad_snap_val = {
            "available_at": "2026-12-30T10:00:00+00:00",
            "latest_valuation_date": "2026-12-29",  # Ko is 2027-01-02 -> d-7 is 2026-12-26!
            "latest_injury_onset_date": "2026-12-29",
        }
        with self.assertRaises(ml_matchnet_v51.MatchNetFiltrationError):
            ml_matchnet_v51.validate_matchnet_issue_input(_sample_issue_input("J2", public_snapshot=bad_snap_val))

        bad_snap_inj = {
            "available_at": "2026-12-30T10:00:00+00:00",
            "latest_valuation_date": "2026-12-24",
            "latest_injury_onset_date": "2026-12-31",  # d-3 is 2026-12-30!
        }
        with self.assertRaises(ml_matchnet_v51.MatchNetFiltrationError):
            ml_matchnet_v51.validate_matchnet_issue_input(_sample_issue_input("J2", public_snapshot=bad_snap_inj))

        # 4. Club/national history contamination rejected
        mixed_completed = _sample_issue_input("J2")["completed"]
        mixed_completed[0]["match"]["is_international"] = True
        with self.assertRaises(ml_matchnet_v51.MatchNetFiltrationError):
            ml_matchnet_v51.validate_matchnet_issue_input(_sample_issue_input("J2", completed=mixed_completed))

        # 5. ZERO-ODDS enforcement: any betting/odds key anywhere in input rejected
        with self.assertRaises(ml_matchnet_v51.MatchNetFiltrationError):
            ml_matchnet_v51.validate_matchnet_issue_input(
                _sample_issue_input("J2", extra={"pinnacle_odds": [1.8, 3.5, 4.2]})
            )


@required(DSN and psycopg, "requires disposable local agg DB (VEGA_V2_AGG_TEST_DSN) and psycopg")
class MatchNetV51PgIntegrationTests(unittest.TestCase):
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

    def test_gate_a_admission_dual_horizon_issuance_missing_xi_fallback_and_exact_replay(self):
        ko = datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc)
        j2_issue_at = ko - timedelta(hours=48, seconds=30)
        t60_issue_at = ko - timedelta(minutes=60, seconds=30)
        obs_at = datetime(2026, 12, 20, 22, 0, tzinfo=timezone.utc)

        with tempfile.TemporaryDirectory() as td:
            root, manifest_sha = _create_fake_bundle(Path(td))
            verified = ml_matchnet_v51.verify_matchnet_bundle(root, expected_manifest_sha256=manifest_sha)
            adapter = ml_matchnet_v51.MatchNetSubprocessAdapter(
                verified, runner=_deterministic_17x17_runner
            )

            with self.db.transaction():
                self.db.execute("SET LOCAL ROLE vega_ml_writer")

                # Cannot admit MatchNet v5.1 directly as public_serving
                with self.assertRaises(ml_matchnet_v51.MatchNetBundleError):
                    ml_matchnet_v51.admit_matchnet_v51_release(
                        self.db,
                        verified,
                        release_id=_REL_M2,
                        permitted_uses=("public_serving",),
                    )

                ml_matchnet_v51.admit_matchnet_v51_release(
                    self.db,
                    verified,
                    release_id=_REL_M2,
                    frozen_at=datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc),
                )
                ml_registry.register_input_snapshot(
                    self.db,
                    ml_registry.InputSnapshotSpec(
                        snapshot_id=_SNAP_ID,
                        as_of=j2_issue_at,
                        observation_cutoff=j2_issue_at,
                        identity_map_sha256=_sha_bytes("idmap"),
                        source_manifest_sha256=_sha_bytes("src"),
                        source_manifest_uri="modal://vega-runs/02_vega_matchnet_v5_1/manifest.json",
                    ),
                )

                # Register J2 and T60 opportunities for 2027-01-02 fixture
                opp_j2 = ml_ledger.register_opportunity(
                    self.db,
                    experiment_id=_EXP_ID,
                    season_id=2026,
                    match_id=990001,
                    competition_id=1,
                    universe="men",
                    schedule_revision=1,
                    scheduled_kickoff_at=ko,
                    kickoff_precision="exact",
                    horizon="J2",
                    eligibility_rule_sha256=_sha_bytes("elig"),
                    schedule_snapshot_sha256=_sha_bytes("sched"),
                )
                opp_t60 = ml_ledger.register_opportunity(
                    self.db,
                    experiment_id=_EXP_ID,
                    season_id=2026,
                    match_id=990001,
                    competition_id=1,
                    universe="men",
                    schedule_revision=1,
                    scheduled_kickoff_at=ko,
                    kickoff_precision="exact",
                    horizon="T60",
                    eligibility_rule_sha256=_sha_bytes("elig"),
                    schedule_snapshot_sha256=_sha_bytes("sched"),
                )

                fx = {"home_team_id": 101, "away_team_id": 202, "competition": "EPL", "is_neutral": False}
                completed = _sample_issue_input("J2")["completed"]

                # 1. J-2 challenger issuance (17x17 exact grid, 2,312 bytes)
                res_j2 = ml_matchnet_v51.issue_matchnet_v51_challenger(
                    self.db,
                    adapter=adapter,
                    opportunity_id=opp_j2["opportunity_id"],
                    release_id=_REL_M2,
                    input_snapshot_id=_SNAP_ID,
                    fixture=fx,
                    home_team_id=101,
                    away_team_id=202,
                    completed=completed,
                    issued_at=j2_issue_at,
                    latest_observation_at=obs_at,
                    latest_available_at=obs_at,
                )
                self.assertEqual(res_j2["status"], "issued")
                self.assertEqual(res_j2["effective_model_horizon"], "J2")

                # Deterministic bit-exact replay verification on stored J-2 issue!
                replay_j2 = ml_matchnet_v51.replay_and_verify_matchnet_issue(
                    self.db,
                    adapter=adapter,
                    issue_id=res_j2["issue_id"],
                    archived_model_input=res_j2["model_input"],
                    issued_at=j2_issue_at,
                    tol=0.0,
                )
                self.assertTrue(replay_j2["verified"])
                self.assertEqual(replay_j2["grid_size"], 17)

                # 2. T-60 with NO confirmed XI -> routes cleanly to J-2 fallback with MISSING_CONFIRMED_XI!
                res_t60_fb = ml_matchnet_v51.issue_matchnet_v51_challenger(
                    self.db,
                    adapter=adapter,
                    opportunity_id=opp_t60["opportunity_id"],
                    release_id=_REL_M2,
                    input_snapshot_id=_SNAP_ID,
                    fixture=fx,
                    home_team_id=101,
                    away_team_id=202,
                    completed=completed,
                    issued_at=t60_issue_at,
                    latest_observation_at=obs_at,
                    latest_available_at=obs_at,
                )
                self.assertEqual(res_t60_fb["status"], "fallback_issued")
                self.assertEqual(res_t60_fb["effective_model_horizon"], "J2")
                self.assertEqual(res_t60_fb["fallback_code"], "MISSING_CONFIRMED_XI")

                # 3. Confirmed XI arrives late -> supplemental T-60 opportunity issues true confirmed T-60!
                xi_pub_at = ko - timedelta(minutes=45)
                xi_rec_at = ko - timedelta(minutes=44)
                for team_id, base_pid in ((101, 1000), (202, 2000)):
                    ml_observations.record_lineup_observation(
                        self.db,
                        season_id=2026,
                        match_id=990001,
                        team_id=team_id,
                        confirmation_status="confirmed",
                        starter_ids=list(range(base_pid + 1, base_pid + 12)),
                        bench_ids=list(range(base_pid + 12, base_pid + 19)),
                        source="opta_f9",
                        observed_at=xi_rec_at,
                        published_at=xi_pub_at,
                        received_at=xi_rec_at,
                    )
                supp = ml_ledger.register_supplemental_confirmed_xi_opportunity(
                    self.db,
                    primary_t60_opportunity_id=opp_t60["opportunity_id"],
                    confirmed_xi_received_at=xi_rec_at,
                    evidence_sha256=_sha_bytes("xi-late"),
                )
                res_supp = ml_matchnet_v51.issue_matchnet_v51_challenger(
                    self.db,
                    adapter=adapter,
                    opportunity_id=supp["opportunity_id"],
                    release_id=_REL_M2,
                    input_snapshot_id=_SNAP_ID,
                    fixture=fx,
                    home_team_id=101,
                    away_team_id=202,
                    completed=completed,
                    issued_at=ko - timedelta(minutes=42),
                    latest_observation_at=xi_rec_at,
                    latest_available_at=xi_rec_at,
                )
                self.assertEqual(res_supp["status"], "issued")
                self.assertEqual(res_supp["effective_model_horizon"], "T60")
                self.assertIsNone(res_supp["fallback_code"])


if __name__ == "__main__":
    unittest.main()
