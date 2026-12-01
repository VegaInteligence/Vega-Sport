"""Vague 3 Infra, FinOps, Edge Cache, BDD Tuning & CI Budgets (FAILURE_MODES_OPTIMISATIONS.md VAGUE3-1..11)."""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
AWS = ROOT / "infra/aws"
CI = (ROOT / ".github/workflows/ci.yml").read_text()
DEPLOY = (AWS / "deploy.sh").read_text()
README = (AWS / "README.md").read_text()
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
        self.assertIn("Statistic: Minimum", balance)
        self.assertIn("Threshold: 40", balance)
        self.assertIn("ComparisonOperator: LessThanThreshold", balance)
        self.assertIn("TreatMissingData: notBreaching", balance)
        self.assertIn("AlarmActions: [!Ref Topic]", balance)
        self.assertIn("OKActions: [!Ref Topic]", balance)

        surplus = resource_block(alerts, "DatabaseCpuSurplusCreditsAlarm")
        self.assertIn("AlarmName: vega-v2-db-cpu-surplus", surplus)
        self.assertIn("MetricName: CPUSurplusCreditsCharged", surplus)
        self.assertIn("Statistic: Sum", surplus)
        self.assertIn("Threshold: 0", surplus)
        self.assertIn("ComparisonOperator: GreaterThanThreshold", surplus)
        self.assertIn("TreatMissingData: notBreaching", surplus)
        self.assertIn("AlarmActions: [!Ref Topic]", surplus)
        self.assertIn("OKActions: [!Ref Topic]", surplus)

        dash = resource_block(alerts, "Dashboard")
        self.assertIn("CPUCreditBalance", dash)
        self.assertIn("DatabaseCpuCreditBalanceAlarm.Arn", dash)
        self.assertIn("DatabaseCpuSurplusCreditsAlarm.Arn", dash)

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
            ("live.yaml", ("ReadLogs", "ReadRole", "Read", "IngestorLogs", "IngestorExecutionRole", "IngestorRole", "IngestorTask", "SchedulerRole")),
            ("worker.yaml", ("Logs", "ExecutionRole", "TaskRole", "DailyTaskRole", "WorkerTask", "DailyTask", "BackfillTask", "MigrationTask", "PannaSyncTask")),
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
        self.assertIn("--side-work, once", dtask)
        self.assertIn("--calc-work, off", dtask)
        self.assertIn("--transfermarkt, off", dtask)
        self.assertIn("ReadonlyRootFilesystem: true", dtask)
        self.assertIn("StopTimeout: 60", dtask)
        self.assertIn("awslogs-stream-prefix: daily", dtask)
        self.assertIn("TaskRoleArn: !GetAtt DailyTaskRole.Arn", dtask)
        self.assertNotIn("PITCHAPI_API_KEY", dtask)
        self.assertNotIn("V2_MEDIA_BUCKET", dtask)
        self.assertNotIn("TaskImageTag", dtask)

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

        # Must not introduce FARGATE_SPOT (blocked by missing ecs:PutClusterCapacityProviders in deploy-roles.yaml).
        self.assertNotIn("FARGATE_SPOT", worker)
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
        pos_stop = stop_block.find("DesiredCount=0 BackfillDesiredCount=0")
        pos_quiesce = stop_block.find("quiesce_daily_tasks")
        pos_unsafe = stop_block.find("set_state unsafe=true")
        pos_migrate = stop_block.find("migrate_task")
        self.assertGreater(pos_stop, 0)
        self.assertGreater(pos_quiesce, pos_stop, "quiesce_daily_tasks must run after stopping worker/backfill services")
        self.assertGreater(pos_unsafe, pos_quiesce, "quiesce_daily_tasks must finish before marking state unsafe=true")
        self.assertGreater(pos_migrate, pos_quiesce, "quiesce_daily_tasks must finish before migrate_task runs")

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
        self.assertNotIn("≈ $76–81", README)
        self.assertNotIn("the worker task has 2 GB for it", README)
        self.assertIn("4 GB", README)
        self.assertIn("Fargate Spot", README)
        self.assertIn("Database Savings Plans", README)

    def test_VAGUE3_11_ci_enforces_nextjs_bundle_budgets(self):
        self.assertIn("Next.js bundle size budgets", CI)
        self.assertIn(".next/static/chunks", CI)


if __name__ == "__main__":
    unittest.main()
