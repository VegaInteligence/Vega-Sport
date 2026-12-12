"""Tests for migration 232_ml_shadow_registry.sql and Gate A ml_registry admission."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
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
from vega import ml_registry  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")

_CLEAN_SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
_RID_1 = UUID("11111111-2222-4333-8444-555555555551")
_RID_2 = UUID("11111111-2222-4333-8444-555555555552")
_SID_1 = UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeee1")


def _digest(label: str) -> bytes:
    return hashlib.sha256(label.encode("utf-8")).digest()


def _sample_manifest(
    *,
    release_id: UUID = _RID_1,
    git_sha: str = _CLEAN_SHA,
    scientific_status: str = "shadow_admitted",
    permitted_uses: tuple[str, ...] = ("prospective_shadow", "historical_asof"),
    model_version: str = "matchnet-v5.1",
) -> ml_registry.ReleaseManifest:
    payload = {
        "program": "m2_matchnet",
        "model_version": model_version,
        "git_sha": git_sha,
        "schema_version": "1.0.0",
    }
    return ml_registry.ReleaseManifest(
        release_id=release_id,
        program="m2_matchnet",
        model_version=model_version,
        git_sha=git_sha,
        schema_version="1.0.0",
        trained_through=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
        frozen_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        manifest_sha256=ml_registry.compute_manifest_sha256(payload),
        artifact_uri="s3://vega-ml-releases/matchnet/v5.1/bundle.tar.zst",
        artifact_sha256=_digest(f"bundle:{model_version}"),
        feature_schema_sha256=_digest(f"features:{model_version}"),
        registry_sha256=_digest(f"registry:{model_version}"),
        runtime_digest="sha256:" + _digest(f"runtime:{model_version}").hex(),
        scientific_status=scientific_status,
        permitted_uses=permitted_uses,
        artifacts=(
            ml_registry.ArtifactSpec(
                artifact_name="calibrator_v5_1",
                object_uri="s3://vega-ml-releases/matchnet/v5.1/calibrator.json",
                object_version="v1",
                sha256=_digest(f"cal:{model_version}"),
                schema_sha256=_digest("cal_schema:1"),
                regime="prospective_shadow",
                available_after=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
                row_count=289,
                minimum_date=date(2020, 8, 1),
                maximum_date=date(2026, 12, 1),
            ),
        ),
        manifest_payload=payload,
    )


class GateAOfflineValidationTest(unittest.TestCase):
    def test_rejects_dirty_and_malformed_git_shas(self):
        for bad_sha in (
            "",
            "abc123",
            "working_tree",
            "dirty",
            _CLEAN_SHA + "-dirty",
            _CLEAN_SHA.upper(),
            "g" * 40,
        ):
            with self.subTest(bad_sha=bad_sha):
                with self.assertRaises(ml_registry.GateAValidationError):
                    ml_registry.validate_clean_git_sha(bad_sha)
                with self.assertRaises(ml_registry.GateAValidationError):
                    ml_registry.validate_release_manifest(_sample_manifest(git_sha=bad_sha))

    def test_rejects_bad_sha256_unknown_uses_and_manifest_payload_mismatch(self):
        with self.assertRaises(ml_registry.GateAValidationError):
            ml_registry.parse_sha256(b"too-short")
        with self.assertRaises(ml_registry.GateAValidationError):
            ml_registry.parse_sha256("A" * 64)
        with self.assertRaises(ml_registry.GateAValidationError):
            ml_registry.validate_release_manifest(_sample_manifest(permitted_uses=()))
        with self.assertRaises(ml_registry.GateAValidationError):
            ml_registry.validate_release_manifest(_sample_manifest(permitted_uses=("public_override",)))
        with self.assertRaises(ml_registry.GateAValidationError):
            ml_registry.validate_release_manifest(_sample_manifest(scientific_status="VALIDATED"))

        bad_payload_manifest = ml_registry.ReleaseManifest(
            **{
                **_sample_manifest().__dict__,
                "manifest_sha256": _digest("wrong-manifest-hash"),
            }
        )
        with self.assertRaises(ml_registry.GateAValidationError):
            ml_registry.validate_release_manifest(bad_payload_manifest)

    def test_canonical_manifest_and_file_sha256_verification(self):
        a = {"b": 2, "a": [1, {"z": 9, "y": 8}]}
        b = {"a": [1, {"y": 8, "z": 9}], "b": 2}
        self.assertEqual(ml_registry.canonical_manifest_bytes(a), ml_registry.canonical_manifest_bytes(b))
        self.assertEqual(ml_registry.compute_manifest_sha256(a), ml_registry.compute_manifest_sha256(b))

        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "artifact.bin"
            fp.write_bytes(b"frozen-weights-v5.1")
            expected = hashlib.sha256(b"frozen-weights-v5.1").digest()
            self.assertEqual(ml_registry.verify_artifact_sha256(fp, expected), expected)
            self.assertEqual(ml_registry.verify_artifact_sha256(fp, expected.hex()), expected)
            fp.write_bytes(b"tampered-weights-v5.1")
            with self.assertRaises(ml_registry.GateAValidationError):
                ml_registry.verify_artifact_sha256(fp, expected)


@required(DSN and psycopg, "requires disposable local agg DB (VEGA_V2_AGG_TEST_DSN) and psycopg")
class MlShadowRegistryPgTest(unittest.TestCase):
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

    def setUp(self):
        self.db.execute("RESET ROLE")

    def tearDown(self):
        self.db.execute("RESET ROLE")

    def _assert_denied(self, role: str, sql_text: str, params=()):
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            with self.db.transaction():
                self.db.execute(f"SET LOCAL ROLE {role}")
                self.db.execute(sql_text, params)

    def test_1_role_isolation_and_zero_odds_enforced(self):
        tables = (
            "ml_shadow.model_releases",
            "ml_shadow.release_artifacts",
            "ml_shadow.release_gate_results",
            "ml_shadow.input_snapshots",
            "ml_shadow.snapshot_sources",
            "ml_shadow.release_events",
        )
        # vega_read has zero access to ml_shadow schema or any ml_shadow table.
        self.assertFalse(
            self.db.execute("SELECT has_schema_privilege('vega_read', 'ml_shadow', 'USAGE')").fetchone()[0]
        )
        for tbl in tables:
            self.assertFalse(
                self.db.execute("SELECT has_table_privilege('vega_read', %s, 'SELECT')", (tbl,)).fetchone()[0],
                f"vega_read must not read {tbl}",
            )
            self._assert_denied("vega_read", f"SELECT 1 FROM {tbl} LIMIT 1")

        # vega_ml_inference and vega_ml_writer are DB-enforced ZERO-ODDS.
        for role in ("vega_ml_inference", "vega_ml_writer"):
            for odds_tbl in ("core.match_odds", "core.footballdata_matches"):
                self.assertFalse(
                    self.db.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, odds_tbl)).fetchone()[0],
                    f"{role} must not read {odds_tbl}",
                )
                self._assert_denied(role, f"SELECT 1 FROM {odds_tbl} LIMIT 1")

        # vega_ml_evaluator CAN read both ml_shadow registry tables and odds tables.
        for tbl in (*tables, "core.match_odds", "core.footballdata_matches"):
            self.assertTrue(
                self.db.execute("SELECT has_table_privilege('vega_ml_evaluator', %s, 'SELECT')", (tbl,)).fetchone()[0],
                f"vega_ml_evaluator must read {tbl}",
            )

        # vega_ml_inference is strictly read-only on ml_shadow.
        self._assert_denied(
            "vega_ml_inference",
            "INSERT INTO ml_shadow.release_events(release_id, event_type, reason, evidence_sha256) VALUES (%s, 'admitted', 'x', %s)",
            (_RID_1, _digest("x")),
        )

    def test_2_gate_a_admission_idempotency_immutability_and_explain(self):
        manifest = _sample_manifest()
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            res1 = ml_registry.admit_release(self.db, manifest)
            self.assertEqual(res1["status"], "admitted")

        xmin_1 = self.db.execute(
            "SELECT xmin::text FROM ml_shadow.model_releases WHERE release_id = %s",
            (_RID_1,),
        ).fetchone()[0]
        events_1 = self.db.execute(
            "SELECT count(*) FROM ml_shadow.release_events WHERE release_id = %s",
            (_RID_1,),
        ).fetchone()[0]
        self.assertEqual(events_1, 1)

        # Re-admitting the exact same release is a zero-write no-op (xmin unchanged!).
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            res2 = ml_registry.admit_release(self.db, manifest)
            self.assertEqual(res2["status"], "already_admitted")

        xmin_2 = self.db.execute(
            "SELECT xmin::text FROM ml_shadow.model_releases WHERE release_id = %s",
            (_RID_1,),
        ).fetchone()[0]
        self.assertEqual(xmin_2, xmin_1, "idempotent re-admission must preserve xmin")

        # Conflicting manifest with same release_id must raise ReleaseConflictError.
        with self.assertRaises(ml_registry.ReleaseConflictError):
            with self.db.transaction():
                self.db.execute("SET LOCAL ROLE vega_ml_writer")
                ml_registry.admit_release(self.db, _sample_manifest(model_version="matchnet-v5.2"))

        # Conflicting release_id with same manifest_sha256 must raise ReleaseConflictError.
        same_hash_other_id = ml_registry.ReleaseManifest(**{**manifest.__dict__, "release_id": _RID_2})
        with self.assertRaises(ml_registry.ReleaseConflictError):
            with self.db.transaction():
                self.db.execute("SET LOCAL ROLE vega_ml_writer")
                ml_registry.admit_release(self.db, same_hash_other_id)

        # Immutability: vega_ml_writer cannot UPDATE/DELETE immutable tables or provenance columns.
        self._assert_denied(
            "vega_ml_writer",
            "UPDATE ml_shadow.model_releases SET git_sha = %s WHERE release_id = %s",
            ("0" * 40, _RID_1),
        )
        self._assert_denied(
            "vega_ml_writer",
            "DELETE FROM ml_shadow.model_releases WHERE release_id = %s",
            (_RID_1,),
        )
        self._assert_denied(
            "vega_ml_writer",
            "UPDATE ml_shadow.release_artifacts SET object_uri = 's3://evil' WHERE release_id = %s",
            (_RID_1,),
        )
        self._assert_denied(
            "vega_ml_writer",
            "DELETE FROM ml_shadow.release_events WHERE release_id = %s",
            (_RID_1,),
        )

        # Defensive immutability triggers block even the table owner (postgres)!
        for stmt, params in (
            ("UPDATE ml_shadow.model_releases SET git_sha = %s WHERE release_id = %s", ("0" * 40, _RID_1)),
            ("DELETE FROM ml_shadow.model_releases WHERE release_id = %s", (_RID_1,)),
            ("UPDATE ml_shadow.release_artifacts SET object_uri = 's3://evil' WHERE release_id = %s", (_RID_1,)),
            ("DELETE FROM ml_shadow.release_artifacts WHERE release_id = %s", (_RID_1,)),
            ("DELETE FROM ml_shadow.release_events WHERE release_id = %s", (_RID_1,)),
        ):
            with self.assertRaises(psycopg.errors.RestrictViolation):
                with self.db.transaction():
                    self.db.execute(stmt, params)

        # Gate recording + permission verification + status transition (no-op preserves xmin).
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            st = ml_registry.record_gate_result(
                self.db,
                release_id=_RID_1,
                gate_name="gate_a",
                scope="global",
                result="pass",
                metric="manifest_integrity",
                threshold=1.0,
                estimate=1.0,
                ci_low=1.0,
                ci_high=1.0,
                cohort_n=1,
                evidence_sha256=_digest("gate_a_ok"),
                evaluated_at=datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc),
            )
            self.assertEqual(st, "recorded")
            self.assertEqual(
                ml_registry.record_gate_result(
                    self.db,
                    release_id=_RID_1,
                    gate_name="gate_a",
                    scope="global",
                    result="pass",
                    metric="manifest_integrity",
                    threshold=1.0,
                    estimate=1.0,
                    ci_low=1.0,
                    ci_high=1.0,
                    cohort_n=1,
                    evidence_sha256=_digest("gate_a_ok"),
                    evaluated_at=datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc),
                ),
                "already_recorded",
            )

        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_inference")
            info = ml_registry.verify_release_permitted(self.db, _RID_1, "prospective_shadow")
            self.assertEqual(info["model_version"], "matchnet-v5.1")
            with self.assertRaises(ml_registry.ReleasePermissionError):
                ml_registry.verify_release_permitted(self.db, _RID_1, "public_serving")
            art = ml_registry.verify_artifact_regime(
                self.db,
                _RID_1,
                "calibrator_v5_1",
                "prospective_shadow",
                as_of=datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc),
            )
            self.assertEqual(art["regime"], "prospective_shadow")
            with self.assertRaises(ml_registry.ReleasePermissionError):
                ml_registry.verify_artifact_regime(
                    self.db,
                    _RID_1,
                    "calibrator_v5_1",
                    "prospective_shadow",
                    as_of=datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc),
                )

        # Transition to same status/uses must be a zero-write no-op (xmin unchanged!).
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            changed_noop = ml_registry.transition_release(
                self.db,
                release_id=_RID_1,
                scientific_status="shadow_admitted",
                permitted_uses=("prospective_shadow", "historical_asof"),
                reason="noop",
                evidence_sha256=_digest("noop"),
            )
            self.assertFalse(changed_noop)
        self.assertEqual(
            self.db.execute("SELECT xmin::text FROM ml_shadow.model_releases WHERE release_id = %s", (_RID_1,)).fetchone()[0],
            xmin_1,
        )

        # Transition to revoked blocks verify_release_permitted.
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            changed = ml_registry.transition_release(
                self.db,
                release_id=_RID_1,
                scientific_status="revoked",
                permitted_uses=("retrospective_research",),
                reason="superseded_by_v5_2",
                evidence_sha256=_digest("revoke"),
                event_type="revoked",
            )
            self.assertTrue(changed)
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_inference")
            with self.assertRaises(ml_registry.ReleasePermissionError):
                ml_registry.verify_release_permitted(self.db, _RID_1, "retrospective_research")

        # Input snapshot registration + idempotency + immutability.
        as_of = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
        snap = ml_registry.InputSnapshotSpec(
            snapshot_id=_SID_1,
            as_of=as_of,
            observation_cutoff=as_of - timedelta(minutes=5),
            identity_map_sha256=_digest("idmap:1"),
            source_manifest_sha256=_digest("srcmanifest:1"),
            source_manifest_uri="s3://vega-ml-snapshots/2026-12-12/s1.json",
            sources=(
                ml_registry.SnapshotSourceSpec(
                    source_kind="matches",
                    source_revision="rev-42",
                    content_sha256=_digest("matches:42"),
                    latest_event_at=as_of - timedelta(minutes=10),
                    latest_published_at=as_of - timedelta(minutes=8),
                    latest_received_at=as_of - timedelta(minutes=6),
                    coverage=1.0,
                ),
            ),
        )
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            self.assertEqual(ml_registry.register_input_snapshot(self.db, snap)["status"], "registered")
            self.assertEqual(ml_registry.register_input_snapshot(self.db, snap)["status"], "already_registered")

        # EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON): 0 Temp Written Blocks.
        plan = self.db.execute(
            """EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
               SELECT r.release_id, r.model_version, count(e.event_id)
               FROM ml_shadow.model_releases r
               LEFT JOIN ml_shadow.release_events e ON e.release_id = r.release_id
               WHERE r.release_id = %s
               GROUP BY r.release_id, r.model_version""",
            (_RID_1,),
        ).fetchone()[0]
        self.assertEqual(plan[0]["Plan"].get("Temp Written Blocks", 0), 0)


if __name__ == "__main__":
    unittest.main()
