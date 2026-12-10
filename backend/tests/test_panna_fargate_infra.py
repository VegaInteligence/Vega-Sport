"""Infrastructure and sync-resilience tests for native ECS Fargate PannaData sync & 24h schedule (PN-27..PN-30).

Written BEFORE changing infra/aws/worker.yaml, backend/Dockerfile, and backend/requirements.txt.
"""

import hashlib
import io
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from vega.panna import sync as panna_sync

ROOT = Path(__file__).resolve().parents[2]
WORKER_YAML = ROOT / "infra/aws/worker.yaml"
DOCKERFILE = ROOT / "backend/Dockerfile"
REQUIREMENTS = ROOT / "backend/requirements.txt"


class _FakeHTTPResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def _block(text: str, name: str) -> str:
    m = re.search(rf"\n  {name}:\n((?:    [^\n]*\n|\n)+)", text)
    assert m, f"Resource {name} missing"
    return m.group(1)


class PannaFargateInfraTest(unittest.TestCase):
    def test_PN27_PN28_fargate_task_uses_ephemeral_storage_and_vega_collect(self):
        text = WORKER_YAML.read_text()
        task = _block(text, "PannaSyncTask")
        self.assertIn("Family: vega-v2-panna-sync", task)
        self.assertIn("RequiresCompatibilities: [FARGATE]", task)
        self.assertIn("EphemeralStorage:", task)
        self.assertIn("EntryPoint: [python, -m, vega.panna]", task)
        self.assertIn("Command: [--mode, sync, --with-reep, --scratch, /tmp/panna-scratch]", task)
        self.assertIn("V2_DATABASE_URL", task)
        self.assertIn("CollectUrlParameter", task)
        self.assertNotIn("S3", task)

    def test_PN29_daily_eventbridge_schedule_is_parameterized_and_scoped(self):
        text = WORKER_YAML.read_text()
        self.assertIn("PannaScheduleState:", text)
        self.assertIn("AllowedValues: [DISABLED, ENABLED]", text)
        self.assertIn("Default: DISABLED", text)
        rule = _block(text, "PannaDailySchedule")
        self.assertIn("Type: AWS::Events::Rule", rule)
        self.assertIn("Name: vega-v2-panna-daily", rule)
        self.assertIn("ScheduleExpression: cron(0 22 * * ? *)", rule)
        self.assertIn("State: !Ref PannaScheduleState", rule)
        self.assertIn("TaskDefinitionArn: !Ref PannaSyncTask", rule)
        self.assertIn("LaunchType: FARGATE", rule)
        self.assertNotIn("FARGATE_SPOT", rule)
        role = _block(text, "PannaScheduleRole")
        self.assertIn("ecs:RunTask", role)
        self.assertIn("iam:PassRole", role)
        self.assertIn("events.amazonaws.com", role)

    def test_PN30_worker_image_includes_pyarrow_for_ephemeral_parquet_streaming(self):
        reqs = REQUIREMENTS.read_text()
        self.assertIn("pyarrow", reqs)
        dockerfile = DOCKERFILE.read_text()
        self.assertIn("COPY backend/vega vega", dockerfile)


class PannaSyncMetadataRetryTest(unittest.TestCase):
    def _remote_asset(self, payload: bytes, *, updated_at: str = "2026-12-07T16:00:00Z", sha256: str | None = None, size: int | None = None) -> dict:
        digest = sha256 if sha256 is not None else f"sha256:{hashlib.sha256(payload).hexdigest()}"
        return {
            "release_tag": "opta-latest",
            "name": "opta_xmetrics_bymatch.parquet",
            "url": "https://example.test/opta_xmetrics_bymatch.parquet",
            "size": len(payload) if size is None else size,
            "sha256": digest,
            "updated_at": updated_at,
        }

    def test_retries_once_when_upstream_updates_size_mid_sync(self):
        old_payload = b"PAR1-old-version"
        new_payload = b"PAR1-new-upstream-version-longer"
        stale_asset = self._remote_asset(old_payload, updated_at="2026-12-06T16:00:00Z")
        fresh_asset = self._remote_asset(new_payload, updated_at="2026-12-06T18:30:00Z")

        with tempfile.TemporaryDirectory() as td:
            sc = Path(td)
            with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResponse(new_payload), _FakeHTTPResponse(new_payload)]) as mock_open, \
                 patch.object(panna_sync, "discover_github_assets", return_value=[fresh_asset]) as mock_disc:
                resolved, mat = panna_sync._materialize_with_metadata_retry(
                    stale_asset, sc, token="tok", allow_refresh=True,
                )
            self.assertEqual(mock_disc.call_count, 1)
            self.assertEqual(mock_disc.call_args.kwargs, {"token": "tok", "releases": ("opta-latest",)})
            self.assertEqual(mock_open.call_count, 2)
            self.assertEqual(resolved, fresh_asset)
            path, should_delete, actual_sha, actual_size = mat
            self.assertTrue(should_delete)
            self.assertTrue(path.is_file())
            self.assertEqual(actual_sha, hashlib.sha256(new_payload).hexdigest())
            self.assertEqual(actual_size, len(new_payload))
            self.assertEqual([p.name for p in sc.iterdir()], [path.name])

    def test_retries_once_when_upstream_updates_same_size_sha256_mid_sync(self):
        old_payload = b"PAR1-version-aaaa"
        new_payload = b"PAR1-version-bbbb"
        self.assertEqual(len(old_payload), len(new_payload))
        stale_asset = self._remote_asset(old_payload, updated_at="2026-12-06T16:00:00Z")
        fresh_asset = self._remote_asset(new_payload, updated_at="2026-12-06T18:30:00Z")

        with tempfile.TemporaryDirectory() as td:
            sc = Path(td)
            with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResponse(new_payload), _FakeHTTPResponse(new_payload)]), \
                 patch.object(panna_sync, "discover_github_assets", return_value=[fresh_asset]) as mock_disc:
                resolved, mat = panna_sync._materialize_with_metadata_retry(
                    stale_asset, sc, allow_refresh=True,
                )
            self.assertEqual(mock_disc.call_count, 1)
            self.assertEqual(resolved, fresh_asset)
            self.assertEqual(mat[2], hashlib.sha256(new_payload).hexdigest())

    def test_fails_closed_without_retry_when_upstream_metadata_is_unchanged(self):
        expected_payload = b"PAR1-expected"
        corrupt_payload = b"PAR1-corrupt-transfer"
        asset = self._remote_asset(expected_payload)

        with tempfile.TemporaryDirectory() as td:
            sc = Path(td)
            with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(corrupt_payload)) as mock_open, \
                 patch.object(panna_sync, "discover_github_assets", return_value=[dict(asset)]) as mock_disc:
                with self.assertRaises(panna_sync.PannaIntegrityError) as ctx:
                    panna_sync._materialize_with_metadata_retry(asset, sc, allow_refresh=True)
            self.assertIn("SIZE_MISMATCH:", str(ctx.exception))
            self.assertEqual(mock_disc.call_count, 1)
            self.assertEqual(mock_open.call_count, 1)
            self.assertEqual(list(sc.iterdir()), [])

    def test_fails_closed_if_retry_download_still_mismatches(self):
        old_payload = b"PAR1-v1"
        fresh_payload = b"PAR1-v2-expected"
        wrong_payload = b"PAR1-v3-moving-target"
        stale_asset = self._remote_asset(old_payload, updated_at="2026-12-06T16:00:00Z")
        fresh_asset = self._remote_asset(fresh_payload, updated_at="2026-12-06T18:30:00Z")

        with tempfile.TemporaryDirectory() as td:
            sc = Path(td)
            with patch("urllib.request.urlopen", side_effect=[_FakeHTTPResponse(wrong_payload), _FakeHTTPResponse(wrong_payload)]) as mock_open, \
                 patch.object(panna_sync, "discover_github_assets", return_value=[fresh_asset]) as mock_disc:
                with self.assertRaises(panna_sync.PannaIntegrityError):
                    panna_sync._materialize_with_metadata_retry(stale_asset, sc, allow_refresh=True)
            self.assertEqual(mock_disc.call_count, 1)
            self.assertEqual(mock_open.call_count, 2)
            self.assertEqual(list(sc.iterdir()), [])

    def test_never_refreshes_on_malformed_sha_local_asset_or_refresh_disabled(self):
        payload = b"PAR1-payload"
        malformed = self._remote_asset(payload, sha256="sha256:not-hex")
        mismatched = self._remote_asset(payload, size=len(payload) + 5)

        with tempfile.TemporaryDirectory() as td:
            sc = Path(td)
            local_file = sc / "local.parquet"
            local_file.write_bytes(payload)
            local_asset = {
                "release_tag": "opta-latest",
                "name": "local.parquet",
                "path": str(local_file),
                "size": len(payload) + 5,
                "sha256": f"sha256:{hashlib.sha256(payload).hexdigest()}",
            }

            with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(payload)), \
                 patch.object(panna_sync, "discover_github_assets") as mock_disc:
                with self.assertRaises(panna_sync.PannaIntegrityError):
                    panna_sync._materialize_with_metadata_retry(malformed, sc, allow_refresh=True)
                with self.assertRaises(panna_sync.PannaIntegrityError):
                    panna_sync._materialize_with_metadata_retry(mismatched, sc, allow_refresh=False)
                with self.assertRaises(panna_sync.PannaIntegrityError):
                    panna_sync._materialize_with_metadata_retry(local_asset, sc, allow_refresh=True)
            mock_disc.assert_not_called()

    def test_preserves_original_integrity_error_when_github_refresh_fails(self):
        old_payload = b"PAR1-v1"
        new_payload = b"PAR1-v2-longer"
        stale_asset = self._remote_asset(old_payload)

        with tempfile.TemporaryDirectory() as td:
            sc = Path(td)
            with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(new_payload)), \
                 patch.object(panna_sync, "discover_github_assets", side_effect=OSError("github 502")):
                with self.assertRaises(panna_sync.PannaIntegrityError) as ctx:
                    panna_sync._materialize_with_metadata_retry(stale_asset, sc, allow_refresh=True)
            self.assertIn("SIZE_MISMATCH:", str(ctx.exception))
            self.assertEqual(list(sc.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
