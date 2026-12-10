"""Vague 3 Infra, FinOps, Edge Cache, BDD Tuning & CI Budgets (FAILURE_MODES_OPTIMISATIONS.md VAGUE3-1..11)."""

from pathlib import Path
import io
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
CI = (ROOT / ".github/workflows/ci.yml").read_text()
DEPLOY = (AWS / "deploy.sh").read_text()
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
    def test_VAGUE3_1_database_default_medium_and_launch_allowed_values(self):
        db = tpl("database.yaml")
        ic = re.search(r"\n  InstanceClass:\n((?:    .*\n)+)", db).group(1)
        self.assertIn("Default: db.t4g.medium", ic)
        for cls in ("db.t4g.medium", "db.t4g.large", "db.m7g.large", "db.r7g.large"):
            self.assertIn(cls, ic, f"missing AllowedValues entry {cls}")
        alloc = re.search(r"\n  AllocatedStorage:([^\n]+)", db).group(1)
        max_alloc = re.search(r"\n  MaxAllocatedStorage:([^\n]+)", db).group(1)
        self.assertEqual(int(re.search(r"Default:\s*(\d+)", alloc).group(1)), 120)
        self.assertEqual(int(re.search(r"Default:\s*(\d+)", max_alloc).group(1)), 300)
        self.assertGreaterEqual(int(re.search(r"MaxValue:\s*(\d+)", alloc).group(1)), 500)
        self.assertGreaterEqual(int(re.search(r"MaxValue:\s*(\d+)", max_alloc).group(1)), 2000)

    def test_VAGUE3_2_database_backup_and_maintenance_windows(self):
        body = resource_block(tpl("database.yaml"), "Database")
        self.assertIn("PreferredBackupWindow: '04:00-04:30'", body)
        self.assertIn("PreferredMaintenanceWindow: 'tue:05:00-tue:05:30'", body)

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

    def test_VAGUE3_4_rds_cpu_credit_and_surplus_alarms_and_dashboard(self):
        alerts = tpl("alerts.yaml")
        balance = resource_block(alerts, "DatabaseCpuCreditBalanceAlarm")
        self.assertIn("AlarmName: vega-v2-db-cpu-credits", balance)
        self.assertIn("MetricName: CPUCreditBalance", balance)
        # GH450 / VI-232: single 15-minute rolling Average (1/1 x 900s) eliminates modulo-5 sliding flaps.
        self.assertIn("Statistic: Average", balance)
        self.assertIn("Period: 900", balance)
        self.assertIn("EvaluationPeriods: 1", balance)
        self.assertIn("DatapointsToAlarm: 1", balance)
        self.assertIn("Threshold: 40", balance)
        self.assertIn("ComparisonOperator: LessThanThreshold", balance)
        self.assertIn("TreatMissingData: notBreaching", balance)
        # GH #459: burstable RDS CPU credit & surplus alarms are warning-tier (CloudWatch dashboard only; zero email).
        self.assertIn("dashboard only", balance.lower())
        self.assertNotIn("AlarmActions:", balance)
        self.assertNotIn("OKActions:", balance)

        surplus = resource_block(alerts, "DatabaseCpuSurplusCreditsAlarm")
        self.assertIn("AlarmName: vega-v2-db-cpu-surplus", surplus)
        self.assertIn("MetricName: CPUSurplusCreditsCharged", surplus)
        self.assertIn("Statistic: Sum", surplus)
        self.assertIn("Threshold: 0", surplus)
        self.assertIn("ComparisonOperator: GreaterThanThreshold", surplus)
        self.assertIn("TreatMissingData: notBreaching", surplus)
        self.assertIn("dashboard only", surplus.lower())
        self.assertNotIn("AlarmActions:", surplus)
        self.assertNotIn("OKActions:", surplus)

        dash = resource_block(alerts, "Dashboard")
        self.assertIn("CPUCreditBalance", dash)
        self.assertIn("EBSByteBalance%", dash)
        self.assertIn("EBSIOBalance%", dash)
        self.assertIn("DatabaseCpuCreditBalanceAlarm.Arn", dash)
        self.assertIn("DatabaseCpuSurplusCreditsAlarm.Arn", dash)
        self.assertIn("DatabaseEbsByteBalanceAlarm.Arn", dash)
        self.assertIn("DatabaseEbsIoBalanceAlarm.Arn", dash)

        for logical_id, alarm_name, metric in (
            ("DatabaseEbsByteBalanceAlarm", "vega-v2-db-ebs-byte-balance", "EBSByteBalance%"),
            ("DatabaseEbsIoBalanceAlarm", "vega-v2-db-ebs-io-balance", "EBSIOBalance%"),
        ):
            with self.subTest(alarm=logical_id):
                blk = resource_block(alerts, logical_id)
                self.assertIn(f"AlarmName: {alarm_name}", blk)
                self.assertIn(f"MetricName: {metric}", blk)
                self.assertIn("Statistic: Average", blk)
                self.assertIn("Period: 900", blk)
                self.assertIn("EvaluationPeriods: 1", blk)
                self.assertIn("DatapointsToAlarm: 1", blk)
                self.assertIn("Threshold: 20", blk)
                self.assertIn("ComparisonOperator: LessThanThreshold", blk)
                self.assertIn("TreatMissingData: notBreaching", blk)
                self.assertIn("AlarmActions: [!Ref Topic]", blk)
                self.assertIn("OKActions: [!Ref Topic]", blk)

    def test_VAGUE3_5_validators_isolated_to_home_favourites_only(self):
        api = tpl("api.yaml")
        dist = resource_block(api, "Distribution")
        default = dist.split("DefaultCacheBehavior:\n", 1)[1].split("CustomErrorResponses:\n", 1)[0]
        self.assertNotIn("OriginRequestPolicyId: !Ref Validators", default)

        behaviours = re.split(r"\n          - PathPattern: ", dist.split("DefaultCacheBehavior:\n", 1)[0])[1:]
        by_pattern = {b.split("\n", 1)[0].strip(): b for b in behaviours}
        self.assertIn("api/read/home-favourites", by_pattern)
        fav = by_pattern["api/read/home-favourites"]
        self.assertIn("CachePolicyId: !Ref Cache", fav)
        self.assertIn("OriginRequestPolicyId: !Ref Validators", fav)
        self.assertIn("ResponseHeadersPolicyId: !Ref ViewerHeaders", fav)
        self.assertIn("EdgeFamily.FunctionMetadata.FunctionARN", fav)
        self.assertNotIn("OriginRequestPolicyId: !Ref Validators", by_pattern["api/league-history"])

    def test_VAGUE3_6_edge_family_canonicalizes_query_under_10kb(self):
        api = tpl("api.yaml")
        fn = resource_block(api, "EdgeFamily")
        code = fn.split("FunctionCode: |\n", 1)[1]
        raw = "\n".join(line[8:] for line in code.splitlines())
        self.assertLess(len(raw.encode("utf-8")), 10240)
        self.assertIn("querystring", raw)
        self.assertIn(".sort()", raw)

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

    def test_W11_deploy_sh_quiesces_daily_tasks_before_offline_migrations(self):
        import os
        import stat
        import subprocess
        import tempfile

        # 1. Structural invariants in infra/aws/deploy.sh: quiesce_daily_tasks runs strictly after
        #    DesiredCount=0 BackfillDesiredCount=0 and strictly before set_state unsafe=true / migrate_task,
        #    and deploy.sh NEVER invokes ecs stop-task (DeployRole does not grant ecs:StopTask).
        self.assertNotIn("ecs stop-task", DEPLOY)
        stop_block_match = re.search(r'if \[ "\$STOP" = true \]; then\n(.*?)\nfi\n', DEPLOY, re.S)
        self.assertIsNotNone(stop_block_match, "offline STOP block must exist in deploy.sh")
        stop_block = stop_block_match.group(1)
        self.assertIn("panna_sched_stop=(PannaScheduleState=DISABLED)", DEPLOY)
        pos_stop = stop_block.find("DesiredCount=0 BackfillDesiredCount=0")
        pos_panna_disable = stop_block.find('${panna_sched_stop[@]+"${panna_sched_stop[@]}"}')
        pos_quiesce = stop_block.find("quiesce_daily_tasks")
        pos_quiesce_panna = stop_block.find("quiesce_panna_sync_tasks")
        pos_unsafe = stop_block.find("set_state unsafe=true")
        pos_migrate = stop_block.find("migrate_task")
        self.assertGreater(pos_stop, 0)
        self.assertGreater(pos_panna_disable, 0, "F12: STOP block must pass panna_sched_stop (PannaScheduleState=DISABLED) before draining")
        self.assertGreater(pos_quiesce, pos_stop, "quiesce_daily_tasks must run after stopping worker/backfill services")
        self.assertGreater(pos_quiesce_panna, pos_panna_disable, "F12: quiesce_panna_sync_tasks must run after disabling PannaDailySchedule")
        self.assertGreater(pos_unsafe, pos_quiesce, "quiesce_daily_tasks must finish before marking state unsafe=true")
        self.assertGreater(pos_unsafe, pos_quiesce_panna, "F12: quiesce_panna_sync_tasks must finish before marking state unsafe=true")
        self.assertGreater(pos_migrate, pos_quiesce, "quiesce_daily_tasks must finish before migrate_task runs")
        self.assertGreater(pos_migrate, pos_quiesce_panna, "F12: quiesce_panna_sync_tasks must finish before migrate_task runs")

        # Extract the real call(), wait_ecs_family_stopped(), and quiesce_daily_tasks() functions from infra/aws/deploy.sh
        # and exercise them end-to-end against a fake `aws` shim in PATH (including Astra P1-06 STOPPING & MISSING guards).
        def extract_fn(name):
            m = re.search(rf"(?m)^{name}\(\) \{{.*?\n\}}", DEPLOY, re.S)
            self.assertIsNotNone(m, f"{name}() must be defined in infra/aws/deploy.sh")
            return m.group(0)

        harness_fns = "\n\n".join(extract_fn(n) for n in ("call", "wait_ecs_family_stopped", "quiesce_daily_tasks"))

        def run_quiesce(fake_aws_py, *, wait_s=2, poll_s=1):
            with tempfile.TemporaryDirectory() as tmp:
                bin_dir = Path(tmp) / "bin"
                bin_dir.mkdir()
                aws_bin = bin_dir / "aws"
                aws_bin.write_text("#!/usr/bin/env python3\n" + fake_aws_py, encoding="utf-8")
                aws_bin.chmod(aws_bin.stat().st_mode | stat.S_IXUSR)
                log_file = Path(tmp) / "calls.log"
                state_file = Path(tmp) / "state.txt"
                script = f"""set -euo pipefail
DAILY_STOP_WAIT_SECONDS={wait_s}
DAILY_STOP_POLL_SECONDS={poll_s}
hold_state() {{ echo "HOLD_STATE" >> "{log_file}"; }}
{harness_fns}
quiesce_daily_tasks
"""
                env = dict(os.environ)
                env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
                env["FAKE_LOG"] = str(log_file)
                env["FAKE_STATE"] = str(state_file)
                proc = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=15)
                calls = log_file.read_text(encoding="utf-8").splitlines() if log_file.exists() else []
                return proc, calls

        # Case A: No active vega-v2-daily task in RUNNING or STOPPED -> exit 0, no hold_state/describe.
        proc, calls = run_quiesce(
            """import os, sys
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
print("None")
"""
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("HOLD_STATE", calls)
        self.assertTrue(any("ecs list-tasks --cluster vega-v2 --family vega-v2-daily --desired-status RUNNING" in c for c in calls))
        self.assertTrue(any("ecs list-tasks --cluster vega-v2 --family vega-v2-daily --desired-status STOPPED" in c for c in calls))

        # Case B: One running daily task transitions RUNNING -> STOPPING -> STOPPED -> refreshes lock & verifies JSON describe-tasks.
        proc, calls = run_quiesce(
            """import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(" ".join(args) + "\\n")
st = Path(os.environ["FAKE_STATE"])
n = int(st.read_text()) if st.exists() else 0
arn = "arn:aws:ecs:us-east-2:123:task/vega-v2/daily-1"
if args[:2] == ["ecs", "list-tasks"]:
    if "RUNNING" in args:
        st.write_text(str(n + 1))
        print(arn if n == 0 else "None")
    else:
        print("None" if n == 0 else arn)
elif args[:2] == ["ecs", "describe-tasks"]:
    print(json.dumps({"tasks": [{"taskArn": arn, "lastStatus": "STOPPING" if n <= 2 else "STOPPED"}], "failures": []}))
""",
            wait_s=5,
            poll_s=0,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("HOLD_STATE", calls)
        self.assertTrue(any("ecs describe-tasks" in c and "--output json" in c for c in calls))

        # Case B2 (Astra P1-06): Daily task visible ONLY in --desired-status STOPPED with lastStatus=STOPPING -> MUST abort!
        proc, _ = run_quiesce(
            """import json, os, sys
args = sys.argv[1:]
arn = "arn:aws:ecs:us-east-2:123:task/vega-v2/daily-stopping"
if args[:2] == ["ecs", "list-tasks"]:
    print("None" if "RUNNING" in args else arn)
elif args[:2] == ["ecs", "describe-tasks"]:
    print(json.dumps({"tasks": [{"taskArn": arn, "lastStatus": "STOPPING"}], "failures": []}))
""",
            wait_s=1,
            poll_s=1,
        )
        self.assertNotEqual(proc.returncode, 0, "daily task in desiredStatus=STOPPED, lastStatus=STOPPING must abort offline migration")

        # Case B3 (Astra P1-06): describe-tasks reports MISSING failure for observed daily task -> MUST abort!
        proc, _ = run_quiesce(
            """import json, os, sys
args = sys.argv[1:]
arn = "arn:aws:ecs:us-east-2:123:task/vega-v2/daily-missing"
if args[:2] == ["ecs", "list-tasks"]:
    print("None" if "RUNNING" in args else arn)
elif args[:2] == ["ecs", "describe-tasks"]:
    print(json.dumps({"tasks": [], "failures": [{"arn": arn, "reason": "MISSING"}]}))
""",
            wait_s=1,
            poll_s=1,
        )
        self.assertNotEqual(proc.returncode, 0, "describe-tasks MISSING failure must abort offline migration")

        # Case C: Running daily task never stops before deadline -> fails non-zero before migrate_task.
        proc, calls = run_quiesce(
            """import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(" ".join(args) + "\\n")
arn = "arn:aws:ecs:us-east-2:123:task/vega-v2/daily-stuck"
if args[:2] == ["ecs", "list-tasks"]:
    print(arn if "RUNNING" in args else "None")
elif args[:2] == ["ecs", "describe-tasks"]:
    print(json.dumps({"tasks": [{"taskArn": arn, "lastStatus": "RUNNING"}], "failures": []}))
""",
            wait_s=1,
            poll_s=1,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("still", proc.stderr)

        # Case D: ecs list-tasks fails with AWS error -> fails loud before migrate_task.
        proc, _ = run_quiesce(
            """import sys
print("An error occurred (ThrottlingException) when calling the ListTasks operation: Rate exceeded", file=sys.stderr)
sys.exit(254)
"""
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("could not be listed", proc.stderr)

    def test_VAGUE3_9_deploy_live_reuses_api_key_expiry_and_idle_image(self):
        self.assertIn("Parameters[?ParameterKey=='ApiKeyExpires'].ParameterValue", DEPLOY)
        self.assertIn("Parameters[?ParameterKey=='ImageTag'].ParameterValue", DEPLOY)
        self.assertIn("300 * 86400", DEPLOY)

    def test_VAGUE3_10_cost_docs_and_budget_default_updated(self):
        budget = tpl("budget.yaml")
        mb = re.search(r"\n  MonthlyBudget:\n((?:    .*\n)+)", budget).group(1)
        self.assertIn("Default: 150", mb)
        # Enforce actual CloudFormation compute/database sizing directly instead of scraping README prose.
        worker = tpl("worker.yaml")
        worker_task = resource_block(worker, "WorkerTask")
        daily_task = resource_block(worker, "DailyTask")
        panna_task = resource_block(worker, "PannaSyncTask")
        self.assertIn("Cpu: '256'", worker_task)
        self.assertIn("Memory: '1024'", worker_task)
        self.assertIn("Cpu: '1024'", daily_task)
        self.assertIn("Memory: '4096'", daily_task)
        self.assertIn("Cpu: '1024'", panna_task)
        self.assertIn("Memory: '4096'", panna_task)
        db = tpl("database.yaml")
        ic = re.search(r"\n  InstanceClass:\n((?:    .*\n)+)", db).group(1)
        self.assertIn("Default: db.t4g.medium", ic)

    def test_VAGUE3_11_ci_enforces_nextjs_bundle_budgets(self):
        self.assertIn("Next.js bundle size budgets", CI)
        self.assertIn(".next/static/chunks", CI)


if __name__ == "__main__":
    unittest.main()
