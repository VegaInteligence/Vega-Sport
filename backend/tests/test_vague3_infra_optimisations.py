"""Vague 3 Infra, FinOps, Edge Cache, BDD Tuning & CI Budgets (FAILURE_MODES_OPTIMISATIONS.md VAGUE3-1..11)."""

from pathlib import Path
import os
import re
import unittest
from unittest.mock import patch

try:
    import yaml
except ImportError:  # CI python-* shards install only backend/requirements.txt (no PyYAML).
    yaml = None

if yaml is not None:
    class _CfnYaml11Loader(yaml.SafeLoader):
        """PyYAML SafeLoader (YAML 1.1, matching AWS CloudFormation) with CFN intrinsic short tags."""

    def _cfn_tag_ctor(loader, suffix, node):
        tag = f"!{suffix}"
        if isinstance(node, yaml.ScalarNode):
            return {tag: loader.construct_scalar(node)}
        if isinstance(node, yaml.SequenceNode):
            return {tag: loader.construct_sequence(node)}
        return {tag: loader.construct_mapping(node)}

    _CfnYaml11Loader.add_multi_constructor("!", _cfn_tag_ctor)


def _parse_yaml11_command(block):
    """Parse a CloudFormation ContainerDefinitions Command flow list using YAML 1.1 scalar rules."""
    m = re.search(r"^\s+Command:\s*\[([^\n\]]+)\]\s*$", block, re.M)
    assert m, f"Command flow list not found in block:\n{block}"
    items = []
    for raw in re.findall(r"'[^']*'|\"[^\"]*\"|[^,\s]+", m.group(1)):
        if (raw.startswith("'") and raw.endswith("'")) or (raw.startswith('"') and raw.endswith('"')):
            items.append(raw[1:-1])
        elif raw.lower() in ("off", "no", "false", "n"):
            items.append(False)
        elif raw.lower() in ("on", "yes", "true", "y"):
            items.append(True)
        else:
            items.append(raw)
    return items

ROOT = Path(__file__).resolve().parents[2]
AWS = ROOT / "infra/aws"
MIGRATE = (ROOT / "backend/vega/migrate.py").read_text()
API_INDEX = (AWS / "api-index.mjs").read_text()


def tpl(name):
    return (AWS / name).read_text()


def resource_block(text, name):
    body = text.split("\nResources:\n", 1)[1].split("\nOutputs:\n", 1)[0]
    lines = body.splitlines()
    start = next((i for i, line in enumerate(lines) if line == f"  {name}:"), None)
    assert start is not None, f"resource {name} not found"
    out = []
    for line in lines[start + 1 :]:
        if re.match(r"^  [A-Za-z0-9]+:$", line):
            break
        out.append(line)
    return "\n".join(out) + "\n"


class Vague3InfraOptimisationsTest(unittest.TestCase):
    def test_VAGUE3_3_database_ssd_params_and_migrate_login_work_mem(self):
        params = resource_block(tpl("database.yaml"), "Parameters")
        self.assertIn("random_page_cost: '1.1'", params)
        self.assertIn("effective_io_concurrency: '200'", params)
        self.assertIn("autovacuum_work_mem: '65536'", params)
        from vega import migrate

        self.assertEqual(
            migrate.ROLE_WORK_MEM,
            {"collect": "16MB", "calc": "32MB", "read": "4MB", "account": "4MB", "panna": "32MB"},
        )
        self.assertIn("ALTER ROLE {} SET work_mem = {}", MIGRATE)

    def test_VAGUE3_7_lambda_json_logging_system_warn_gh204_compatible(self):
        for fname, logical in (
            ("api.yaml", "Backend"),
            ("live.yaml", "Read"),
            ("live.yaml", "Webhook"),
            ("account.yaml", "Front"),
            ("account.yaml", "Store"),
        ):
            body = resource_block(tpl(fname), logical)
            self.assertIn("LoggingConfig:", body, f"{fname}:{logical}")
            self.assertIn("LogFormat: JSON", body, f"{fname}:{logical}")
            self.assertIn("ApplicationLogLevel: INFO", body, f"{fname}:{logical}")
            self.assertIn("SystemLogLevel: WARN", body, f"{fname}:{logical}")
        # GH204 safety: raw top-level JSON line written directly to stdout.
        self.assertIn('process.stdout.write(line + "\\n")', API_INDEX)
        # DatabaseRefusedFilter regex still matches JSON-wrapped console.error("read failed", "53300", "/api/read/home").
        alerts = tpl("alerts.yaml")
        flt = resource_block(alerts, "DatabaseRefusedFilter")
        pat = re.search(r"FilterPattern: '%([^%]+)%'", flt).group(1).replace(r"\x20", " ").replace(r"\x22", '"')
        json_line = '{"timestamp":"2026-11-30T08:00:00.000Z","level":"ERROR","message":"read failed 53300 /api/read/home"}'
        self.assertRegex(json_line, pat)

    def test_VAGUE3_8_cost_allocation_tags_and_untag_hygiene(self):
        tag_targets = (
            ("api.yaml", ("Logs", "RuntimeRole", "Backend", "Distribution")),
            ("waf.yaml", ("WebAcl",)),
            ("live.yaml", ("ReadLogs", "ReadRole", "Read", "WebhookTable", "WebhookLogs", "WebhookRole", "Webhook", "IngestorLogs", "IngestorExecutionRole", "IngestorRole", "IngestorTask", "SchedulerRole")),
            ("worker.yaml", ("Logs", "ExecutionRole", "TaskRole", "DailyTaskRole", "PannaTaskRole", "WorkerTask", "DailyTask", "BackfillTask", "MigrationTask", "PannaSyncTask")),
            ("account.yaml", ("FrontLogs", "StoreLogs", "StoreRole", "Store", "FrontRole", "Front")),
        )
        for fname, names in tag_targets:
            text = tpl(fname)
            for name in names:
                body = resource_block(text, name)
                self.assertIn("Key: project", body, f"{fname}:{name} missing project tag")
                self.assertIn("Value: vega-v2", body, f"{fname}:{name} missing vega-v2 tag")
        roles = tpl("deploy-roles.yaml")
        self.assertIn("'iam:UntagRole'", roles)
        self.assertIn("'ecs:UntagResource'", roles)

    def test_W11_worker_rightsized_and_ondemand_daily_task_least_privilege(self):
        worker = tpl("worker.yaml")
        wtask = resource_block(worker, "WorkerTask")
        self.assertIn("Cpu: '256'", wtask)
        self.assertIn("Memory: '1024'", wtask)
        self.assertIn("--side-work, ecs", wtask)
        for env_name in (
            "VEGA_DAILY_CLUSTER",
            "VEGA_DAILY_TASK_DEFINITION",
            "VEGA_DAILY_SUBNETS",
            "VEGA_DAILY_SECURITY_GROUPS",
        ):
            self.assertIn(f"Name: {env_name}", wtask)

        dtask = resource_block(worker, "DailyTask")
        self.assertIn("Family: vega-v2-daily", dtask)
        self.assertIn("Cpu: '1024'", dtask)
        self.assertIn("Memory: '4096'", dtask)
        self.assertIn("CpuArchitecture: ARM64", dtask)
        # OP-01: parse Command under YAML 1.1 rules (PyYAML SafeLoader + dependency-free parser) and verify
        # worker.main() accepts the exact parsed argv with string 'off' (NEVER boolean False -> 'false'!).
        daily_cmd = _parse_yaml11_command(dtask)
        btask = resource_block(worker, "BackfillTask")
        backfill_cmd = _parse_yaml11_command(btask)
        if yaml is not None:
            parsed_worker = yaml.load(worker, Loader=_CfnYaml11Loader)
            daily_cmd = parsed_worker["Resources"]["DailyTask"]["Properties"]["ContainerDefinitions"][0]["Command"]
            backfill_cmd = parsed_worker["Resources"]["BackfillTask"]["Properties"]["ContainerDefinitions"][0]["Command"]
        self.assertEqual(
            daily_cmd,
            ["--lanes", "score,details,reference", "--side-work", "once", "--calc-work", "off", "--transfermarkt", "off"],
        )
        self.assertTrue(all(type(arg) is str for arg in daily_cmd), f"YAML 1.1 coerced DailyTask Command: {daily_cmd!r}")
        self.assertEqual(backfill_cmd, ["--lanes", "backfill", "--calc-work", "off"])
        self.assertTrue(all(type(arg) is str for arg in backfill_cmd), f"YAML 1.1 coerced BackfillTask Command: {backfill_cmd!r}")

        # CloudFormation serializes YAML booleans as lowercase "false"/"true" into ECS container Command strings.
        # Feed the exact CloudFormation-rendered argv directly into worker.main() to prove OP-01 cannot recur.
        from vega import worker as worker_mod

        class _NoopConn:
            closed = False

            def execute(self, sql, params=None):
                class _Cur:
                    def fetchone(self):
                        return (False,) if "pg_try_advisory_lock" in str(sql) else (None,)

                    def fetchall(self):
                        return []

                    def __iter__(self):
                        return iter(())

                return _Cur()

            def close(self):
                self.closed = True

        daily_argv = [str(v).lower() if isinstance(v, bool) else str(v) for v in daily_cmd]
        with patch.dict(os.environ, {"V2_DATABASE_URL": "postgresql://u:p@127.0.0.1:5432/vega_v2"}, clear=True), \
             patch.object(worker_mod, "connect", return_value=_NoopConn()):
            rc_daily = worker_mod.main(daily_argv)
        self.assertEqual(rc_daily, 0, f"DailyTask argv {daily_argv!r} failed worker.main()")

        backfill_argv = [str(v).lower() if isinstance(v, bool) else str(v) for v in backfill_cmd]
        backfill_opened = []
        with patch.dict(
            os.environ,
            {
                "V2_DATABASE_URL": "postgresql://collect:p@127.0.0.1:5432/vega_v2",
                "V2_CALC_DATABASE_URL": "postgresql://calc:p@127.0.0.1:5432/vega_v2",
                "PITCHAPI_API_KEY": "pk_test_123456",
            },
            clear=True,
        ), patch.object(worker_mod, "connect", side_effect=lambda d: (backfill_opened.append(d), _NoopConn())[1]), \
             patch.object(worker_mod.Worker, "run", return_value=0):
            rc_backfill = worker_mod.main(backfill_argv)
        self.assertEqual(rc_backfill, 0, f"BackfillTask argv {backfill_argv!r} failed worker.main()")
        self.assertEqual(
            backfill_opened,
            ["postgresql://collect:p@127.0.0.1:5432/vega_v2"],
            "F11: BackfillTask with --calc-work off must NEVER open V2_CALC_DATABASE_URL",
        )
        self.assertNotIn("V2_CALC_DATABASE_URL", btask, "F11: BackfillTask template must not inject V2_CALC_DATABASE_URL")

        self.assertIn("ReadonlyRootFilesystem: true", dtask)
        self.assertIn("StopTimeout: 60", dtask)
        self.assertIn("awslogs-stream-prefix: daily", dtask)
        self.assertIn("TaskRoleArn: !GetAtt DailyTaskRole.Arn", dtask)
        self.assertNotIn("PITCHAPI_API_KEY", dtask)
        self.assertNotIn("V2_MEDIA_BUCKET", dtask)
        self.assertNotIn("TaskImageTag", dtask)

        # PannaSyncTask least-privilege role & StopTimeout: 60 (Track A P1-12/P2).
        ptask = resource_block(worker, "PannaSyncTask")
        self.assertIn("StopTimeout: 60", ptask)
        self.assertIn("TaskRoleArn: !GetAtt PannaTaskRole.Arn", ptask)
        prole = resource_block(worker, "PannaTaskRole")
        self.assertIn("ecs-tasks.amazonaws.com", prole)
        self.assertNotIn("Policies:", prole, "PannaTaskRole must hold zero IAM permissions")
        psched_role = resource_block(worker, "PannaScheduleRole")
        self.assertIn("!GetAtt PannaTaskRole.Arn", psched_role)
        self.assertNotIn("!GetAtt TaskRole.Arn", psched_role)

        drole = resource_block(worker, "DailyTaskRole")
        self.assertIn("ecs-tasks.amazonaws.com", drole)
        self.assertNotIn("Policies:", drole, "DailyTaskRole must hold zero IAM permissions")

        trole = resource_block(worker, "TaskRole")
        self.assertIn("PolicyName: DailyDispatch", trole)
        self.assertIn("Action: 'ecs:RunTask'", trole)
        self.assertIn("task-definition/vega-v2-daily:*", trole)
        self.assertIn("Action: 'ecs:ListTasks'", trole)
        self.assertIn("Action: 'iam:PassRole'", trole)
        self.assertIn("!GetAtt ExecutionRole.Arn", trole)
        self.assertIn("!GetAtt DailyTaskRole.Arn", trole)
        self.assertIn("iam:PassedToService", trole)
        self.assertNotIn("!GetAtt TaskRole.Arn", trole, "TaskRole must not self-reference (circular CFN dep)")

        # FARGATE_SPOT capacity provider enabled once deploy-roles.yaml grants ecs:PutClusterCapacityProviders.
        self.assertIn("ecs:PutClusterCapacityProviders", tpl("deploy-roles.yaml"))
        self.assertIn("CapacityProviders: [FARGATE, FARGATE_SPOT]", worker)
        self.assertIn("FARGATE_SPOT", worker)
        self.assertIn("DailyTaskDefinition:", worker.split("\nOutputs:\n", 1)[1])


if __name__ == "__main__":
    unittest.main()
