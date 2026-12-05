"""Infrastructure tests for native ECS Fargate PannaData sync & 24h schedule (PN-27..PN-30).

Written BEFORE changing infra/aws/worker.yaml, backend/Dockerfile, and backend/requirements.txt.
"""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKER_YAML = ROOT / "infra/aws/worker.yaml"
DOCKERFILE = ROOT / "backend/Dockerfile"
REQUIREMENTS = ROOT / "backend/requirements.txt"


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
        self.assertIn("ScheduleExpression:", rule)
        self.assertIn("State: !Ref PannaScheduleState", rule)
        self.assertIn("TaskDefinitionArn: !Ref PannaSyncTask", rule)
        role = _block(text, "PannaScheduleRole")
        self.assertIn("ecs:RunTask", role)
        self.assertIn("iam:PassRole", role)
        self.assertIn("events.amazonaws.com", role)

    def test_PN30_worker_image_includes_pyarrow_for_ephemeral_parquet_streaming(self):
        reqs = REQUIREMENTS.read_text()
        self.assertIn("pyarrow", reqs)
        dockerfile = DOCKERFILE.read_text()
        self.assertIn("COPY backend/vega vega", dockerfile)


if __name__ == "__main__":
    unittest.main()
