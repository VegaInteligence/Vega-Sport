"""Someone is told when the service fails (alerts.yaml, alerts-edge.yaml).

Incident of 20 November 2026 (VI-33): the API refused every read (`read failed 53300`, a
503 DATA_UNAVAILABLE on every route) and no one was told: the three database alarms of
database.yaml notified no one, and nothing watched the function, the distribution or the
worker.

Failure modes, and what is expected:
- an alarm that notifies no one -> fail-closed severity tiering (GH #459): every critical
  alarm across alerts.yaml and alerts-edge.yaml sends ALARM and OK to the stack's own topic
  `vega-v2-alerts`, and only the explicit WARNING_DASHBOARD_ONLY_ALARMS set omits SNS
  actions (zero email) while remaining wired into the vega-v2 CloudWatch Dashboard's
  Warning widget;
- an alarm on a CloudFront or Route 53 metric outside us-east-1 (those metrics exist only
  there, and an alarm notifies only a topic of its own region) -> they live in
  alerts-edge.yaml, which deploy.sh deploys with --region us-east-1, with its own topic;
  alerts.yaml stays in the deploy's region and holds none of them;
- a threshold that no longer follows the numbers it was derived from -> the saturation
  alarm is 90 % of the copies (api.yaml ReservedConcurrency), the slow-answer alarm 80 % of
  the function's timeout, the database connections alarm the logins' limits plus the
  owner's margin (vega/migrate.py; the account's login once the account is on), below what
  the instance gives (about 400);
- a function, log group, cluster, service or instance renamed in its own template -> the
  alarms name what api.yaml, worker.yaml, live.yaml and database.yaml create;
- a filter pattern that no longer recognises the line the code writes -> the lines are
  produced by the real handler (backend/api/src/handler.mjs, a reader that fails as the
  base does), wrapped as Lambda's text format writes them, and matched with the
  documented semantics of the patterns used (a quoted term is a substring; %regex% with
  only the documented characters, no parentheses, \\xhh for the others). A statement
  timeout (57014) is not a refused connection; a 404 is not a 5xx;
- the alert address in the repository -> it is a NoEcho parameter, empty by default, read
  by deploy.sh from SSM /vega/v2/alert-email; without it the deploy goes on and says so;
- one person told, asleep or away (23 November 2026: two people run the service) -> the
  parameter may hold two addresses separated by a comma; deploy.sh gives each its own
  NoEcho parameter and each topic a subscription per address; a third address is not
  dropped in silence: the deploy says so and goes on;
- an alarm that sounds at night on three requests -> every alarm says how it treats
  missing data, the distribution's error rate counts only periods of at least 100
  requests, and the only alarms that treat missing data as breaching are the ones whose
  silence is the failure (the probe, the worker);
- a permission the CloudFormation role lacks (the live stack, 10 November 2026:
  UPDATE_ROLLBACK_FAILED) -> deploy-roles.yaml grants the topic, the subscription, the
  alarms in both regions, the metric filters, the health check and the edge stack;
- the edge template never linted for its region -> ci.yml lints it with --regions us-east-1.
"""
import json
import math
import operator
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from vega import migrate

from prerequisites import required

ROOT = Path(__file__).resolve().parents[2]
AWS = ROOT / "infra/aws"
ALERTS = AWS / "alerts.yaml"
EDGE = AWS / "alerts-edge.yaml"
API = (AWS / "api.yaml").read_text()
DEPLOY = (AWS / "deploy.sh").read_text()
ROLES = (AWS / "deploy-roles.yaml").read_text()
CI = (ROOT / ".github/workflows/ci.yml").read_text()
NODE = shutil.which("node")
# What the instance class in use gives (db.t4g.medium: LEAST(memory/9531392, 5000), about 400).
INSTANCE_CONNECTIONS = 400
# GH #459: non-critical performance/capacity/diagnostic warnings stay on the vega-v2 CloudWatch Dashboard
# with zero SNS email notifications. Every other alarm defaults to critical (ALARM + OK to vega-v2-alerts)
# so a newly added alarm can never silently notify no one (VI-33).
WARNING_DASHBOARD_ONLY_ALARMS = frozenset({
    "vega-v2-api-p95",
    "vega-v2-api-route-5xx",
    "vega-v2-api-copies",
    "vega-v2-db-high-swap",
    "vega-v2-db-cpu-credits",
    "vega-v2-db-cpu-surplus",
    "vega-v2-worker-score-lag",
    "vega-v2-worker-provider-deferrals",
    "vega-v2-live-stale-feed",
})


def text(path):
    return path.read_text() if path.exists() else ""


def one(pattern, body, what):
    found = re.findall(pattern, body, re.S | re.M)
    assert len(found) == 1, f"{what}: expected once, found {len(found)}"
    return found[0]


def resources(body):
    """Top-level resources of a template: name -> (type, its indented block)."""
    out = {}
    section = body.split("\nResources:\n", 1)[-1].split("\nOutputs:\n", 1)[0] + "\n" if "\nResources:\n" in body else ""
    for m in re.finditer(r"^  (\w+):\n((?:(?:    .*)?\n)+)", section, re.M):
        kind = re.search(r"^    Type: (\S+)", m.group(2), re.M)
        if kind:
            out[m.group(1)] = (kind.group(1), m.group(2))
    return out


def alarms(body):
    return {name: block for name, (kind, block) in resources(body).items() if kind == "AWS::CloudWatch::Alarm"}


def prop(block, key):
    m = re.search(rf"^\s+{key}: (.*)$", block, re.M)
    return m.group(1).strip().strip("'") if m else None


def alarm_named(body, name):
    found = [b for b in alarms(body).values() if prop(b, "AlarmName") == name]
    assert len(found) == 1, f"alarm {name}: expected once, found {len(found)}"
    return found[0]


def templates():
    return {p.name: p.read_text() for p in sorted(AWS.glob("*.yaml"))}


# --- CloudWatch Logs filter patterns, as documented (FilterAndPatternSyntax) ----------
REGEX_ALLOWED = re.compile(r"^[A-Za-z0-9:_#=@/;,\-^$?\[\]{}|\\*+.]*$")


def cw_matches(pattern, message):
    """The two kinds of pattern the alerts use: one %regex%, or quoted terms (all must occur)."""
    pattern = pattern.strip()
    if pattern.startswith("%") and pattern.endswith("%"):
        body = pattern[1:-1]
        assert REGEX_ALLOWED.match(body), f"character outside the documented regex set in {body!r}"
        assert "(" not in body and ")" not in body, "parentheses are not supported"
        return re.search(body, message) is not None  # \xhh is also Python's spelling
    terms = re.findall(r'"([^"]*)"|(\S+)', pattern)
    return all((quoted or bare) in message for quoted, bare in terms)


def lambda_text_line(level, message):
    """How the Node runtime writes console output with the function's default (Text) log format."""
    return f"2026-11-20T21:04:05.123Z\t6f1c9b0e-1d2a-4a51-9c33-0d6a2b7e9f10\t{level}\t{message}"


# The request lines go through infra/aws/api-index.mjs's `log` (RAW: a JSON line of its own, written to stdout without
# the runtime's text prefix, GH204); the errors through console.error (ERROR: the Text format's prefix).
REAL_LINES = r"""
import { createHandler } from "./backend/api/src/handler.mjs";
const out = [];
const capture = (level) => (...args) => out.push([level, args.map(String).join(" ")]);
console.error = capture("ERROR");
const failing = (code) => async () => { const e = new Error("refused"); e.code = code; throw e; };
for (const code of ["53300", "57P03", "ECONNREFUSED", "57014"]) {
  const handle = createHandler({ read: failing(code), log: capture("RAW") });
  await handle(new Request("https://statarena.invalid/api/health"));
}
const slow = createHandler({ read: failing("57014"), log: capture("RAW") });
await slow(new Request("https://statarena.invalid/api/read/home-favourites?season=2025/2026&leagues=all&personalPlayers=p_aaaab1"));
const ok = createHandler({ read: async () => [{ revision: "1", ready: true }], log: capture("RAW") });
await ok(new Request("https://statarena.invalid/api/health"));
await ok(new Request("https://statarena.invalid/api/nothing-here"));
const empty = createHandler({ read: async () => [], log: capture("RAW") });
await empty(new Request("https://statarena.invalid/api/matches/m_aaaaa1/summary"));
process.stdout.write(JSON.stringify(out));
"""


@required(
    NODE is not None and (ROOT / "backend/api/node_modules/pg").is_dir(),
    "requires node and backend/api/node_modules to produce the read API's log lines",
)
class FilterPatternTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run = subprocess.run([NODE, "--input-type=module", "-e", REAL_LINES], cwd=ROOT, capture_output=True, text=True, timeout=60)
        assert run.returncode == 0, run.stderr
        cls.lines = [message if level == "RAW" else lambda_text_line(level, message) for level, message in json.loads(run.stdout)]
        filters = {name: block for name, (kind, block) in resources(text(ALERTS)).items() if kind == "AWS::Logs::MetricFilter"}
        cls.patterns = {re.search(r"MetricName: (\w+)", b).group(1): prop(b, "FilterPattern") for b in filters.values()}
        rule = [b for kind, b in resources(text(ALERTS)).values() if kind == "AWS::CloudWatch::InsightRule"]
        cls.rule = json.loads(re.search(r"RuleBody: '(.*)'", rule[0]).group(1).replace("''", "'")) if rule else None

    def lines_with(self, needle):
        found = [line for line in self.lines if needle in line]
        self.assertTrue(found, f"the handler wrote no line with {needle!r}: {self.lines}")
        return found

    def test_a_refused_connection_is_counted(self):
        pattern = self.patterns.get("DatabaseRefused")
        self.assertIsNotNone(pattern, "no DatabaseRefused metric filter")
        for code in ("53300", "57P03", "ECONNREFUSED"):
            for line in self.lines_with(f"read failed {code} "):
                self.assertTrue(cw_matches(pattern, line), f"{pattern} misses {line!r}")

    def test_a_slow_statement_and_the_request_lines_are_not_refusals(self):
        pattern = self.patterns["DatabaseRefused"]
        for line in self.lines_with("read failed 57014 ") + self.lines_with('"request":"read"'):
            self.assertFalse(cw_matches(pattern, line), f"{pattern} counts {line!r}")

    def test_a_5xx_answer_is_counted_and_nothing_else(self):
        pattern = self.patterns.get("Responses5xx")
        self.assertIsNotNone(pattern, "no Responses5xx metric filter")
        five = self.lines_with('"status":503')
        self.assertEqual(len(five), 5, "one 503 line per failed read")
        for line in five:
            self.assertTrue(cw_matches(pattern, line), f"{pattern} misses {line!r}")
        for line in self.lines_with('"status":200') + self.lines_with('"status":404') + self.lines_with("read failed"):
            self.assertFalse(cw_matches(pattern, line), f"{pattern} counts {line!r}")

    def test_GH348_live_critical_errors_filter_matches_only_critical_outcomes(self):
        pattern = self.patterns.get("LiveCriticalErrors")
        self.assertIsNotNone(pattern, "no LiveCriticalErrors metric filter")
        for line in (
            "live provider=pitchapi outcome=auth_failed code=UNAUTHORIZED",
            "live provider=pitchapi outcome=daily_quota_exceeded reset_s=1800",
            "live provider=pitchapi outcome=plan_upgrade_required scope=global",
            "live owner=live-1 outcome=lease_lost",
            "live schedule=vega-v2-live-ingestor outcome=schedule_check_failed",
            "live schedule=vega-v2-live-ingestor outcome=schedule_metadata_failed",
            "live owner=live-1 outcome=db_query_timeout error=QueryCanceled",
            "live owner=live-1 outcome=quota_embargo_unpersisted",
            "live owner=live-1 outcome=db_reconnect_exhausted error=OperationalError",
            "live match=m_123456 outcome=broadcast_oversized bytes=262144",
            "live provider=pitchapi fixture=m_123456 outcome=stream_breaker_opened code=HTTP_SERVER_ERROR",
            "live owner=live-1 outcome=lease_release_unresolved error=ClientError",
            "live owner=live-1 outcome=rollover_lease_unresolved error=ClientError",
            "live owner=live-1 outcome=rollover_wait_timeout",
            "live owner=live-1 outcome=rollover_aborted_post_lease reason=task_def_changed",
            "live owner=live-1 outcome=ddb_unavailable_exhausted code=ProvisionedThroughputExceededException",
        ):
            self.assertTrue(cw_matches(pattern, line), f"{pattern} misses {line!r}")
        for line in (
            "live provider=pitchapi fixture=m_123456 match_id=10 outcome=linked",
            "live provider=pitchapi fixture=m_123456 outcome=plan_upgrade_required scope=match",
            "live owner=live-1 outcome=stopped",
            "live provider=pitchapi match=m_123456 outcome=match_fence_deferred",
        ):
            self.assertFalse(cw_matches(pattern, line), f"{pattern} counts {line!r}")

    def test_GH348_worker_provider_deferrals_filter_matches_deferred_and_billing(self):
        pattern = self.patterns.get("WorkerProviderDeferrals")
        self.assertIsNotNone(pattern, "no WorkerProviderDeferrals metric filter")
        for line in (
            "family=summary job=42 provider_paused=true outcome=deferred release=ok error=DAILY_QUOTA_EXCEEDED retry_after=7200",
            "family=summary job=43 provider_paused=true outcome=billing_error release=ok error=SUBSCRIPTION_SUSPENDED retry_after=900",
            "family=summary job=44 provider_paused=true outcome=release_lease_lost release=lease_lost error=DAILY_QUOTA_EXCEEDED retry_after=300",
            "family=summary job=45 provider_paused=true outcome=release_failed release=failed error=SUBSCRIPTION_SUSPENDED retry_after=900",
        ):
            self.assertTrue(cw_matches(pattern, line), f"{pattern} misses {line!r}")
        for line in (
            "step=job_summary ms=12 outcome=deferred lane=score",
            "step=job_summary ms=12 outcome=billing_error lane=score",
            "family=summary job=44 outcome=ok",
            "family=summary job=45 error=HTTP_SERVER_ERROR",
        ):
            self.assertFalse(cw_matches(pattern, line), f"{pattern} counts {line!r}")


    # --- GH204-b: the request line, a JSON line of its own, with its route ------------------------------------------------

    def test_GH204_b_each_request_line_is_json_with_its_route(self):
        requests = [json.loads(line) for line in self.lines if line.startswith('{"request":"read"')]
        self.assertEqual(len(requests), 8)
        self.assertEqual({r["route"] for r in requests}, {"health", "read.home-favourites", "other", "matches.id.summary"})
        self.assertEqual([r["route"] for r in requests if r["path"] == "/api/nothing-here"], ["other"])
        index = (ROOT / "infra/aws/api-index.mjs").read_text()
        self.assertRegex(index, r"log: \(line\) => process\.stdout\.write\(line \+ \"\\n\"\)")

    def test_GH204_b_the_rule_counts_the_5xx_answers_by_route(self):
        self.assertIsNotNone(self.rule, "no Contributor Insights rule in alerts.yaml")
        self.assertEqual(self.rule["LogFormat"], "JSON")
        self.assertEqual(self.rule["LogGroupNames"], ["/aws/lambda/vega-v2-api"])
        self.assertEqual(self.rule["Contribution"]["Keys"], ["$.route"])
        filters = self.rule["Contribution"]["Filters"]
        self.assertEqual(filters, [{"Match": "$.request", "In": ["read"]}, {"Match": "$.status", "GreaterThan": 499}])
        self.assertEqual(self.rule["AggregateOn"], "Count")

        def matches(record):
            return all((record.get(f["Match"][2:]) in f["In"]) if "In" in f else (isinstance(record.get(f["Match"][2:]), (int, float))
                                                                                  and record[f["Match"][2:]] > f["GreaterThan"]) for f in filters)
        counted = [json.loads(line) for line in self.lines if line.startswith("{") and matches(json.loads(line))]
        self.assertEqual(sorted(r["route"] for r in counted), ["health"] * 4 + ["read.home-favourites"])


class AlertsTest(unittest.TestCase):
    def setUp(self):
        self.alerts, self.edge = text(ALERTS), text(EDGE)
        self.assertTrue(self.alerts, "infra/aws/alerts.yaml is missing")
        self.assertTrue(self.edge, "infra/aws/alerts-edge.yaml is missing")

    def test_every_alarm_notifies_its_topic_of_alarm_and_ok(self):
        # GH #459 (FM-ST-1 & FM-ST-2): fail-closed severity tiering. Every alarm defaults to critical
        # (ALARM + OK to vega-v2-alerts); only the explicit WARNING_DASHBOARD_ONLY_ALARMS set omits SNS
        # actions and stays on the vega-v2 CloudWatch Dashboard.
        seen_warning = set()
        for name, body in templates().items():
            for alarm, block in alarms(body).items():
                alarm_name = prop(block, "AlarmName")
                with self.subTest(template=name, alarm=alarm, alarm_name=alarm_name):
                    self.assertIn("AWS::SNS::Topic", [kind for kind, _ in resources(body).values()])
                    if alarm_name in WARNING_DASHBOARD_ONLY_ALARMS:
                        self.assertEqual(name, ALERTS.name, f"warning alarm {alarm_name} must live in alerts.yaml (dashboard stack)")
                        self.assertIsNone(prop(block, "AlarmActions"), f"warning alarm {alarm_name} must not email on ALARM")
                        self.assertIsNone(prop(block, "OKActions"), f"warning alarm {alarm_name} must not email on OK")
                        seen_warning.add(alarm_name)
                    else:
                        self.assertEqual(prop(block, "AlarmActions"), "[!Ref Topic]")
                        self.assertEqual(prop(block, "OKActions"), "[!Ref Topic]")
        self.assertEqual(seen_warning, WARNING_DASHBOARD_ONLY_ALARMS, "stale or missing warning alarm name in allowlist")
        for body in (self.alerts, self.edge):
            topic = resources(body)["Topic"][1]
            self.assertEqual(prop(topic, "TopicName"), "vega-v2-alerts")
        self.assertRegex(self.alerts, r"Export: \{Name: vega-v2-alerts-topic\}")

    def test_alarm_names_are_ours_and_unique(self):
        names = [prop(b, "AlarmName") for body in templates().values() for b in alarms(body).values()]
        self.assertTrue(all(n and n.startswith("vega-v2-") for n in names), names)
        self.assertEqual(len(names), len(set(names)), names)

    def test_edge_metrics_live_in_us_east_1_only(self):
        for name, body in templates().items():
            if name != EDGE.name:
                self.assertNotRegex(body, r"Namespace: AWS/(CloudFront|Route53)", name)
                self.assertNotIn("AWS::Route53::HealthCheck", body, name)
        self.assertRegex(self.edge, r"Namespace: AWS/CloudFront")
        self.assertRegex(self.edge, r"Namespace: AWS/Route53")
        self.assertRegex(self.edge, r"\{Name: Region, Value: Global\}")
        one(r"^\s*stack vega-v2-alerts-edge alerts-edge\.yaml --region us-east-1 ", DEPLOY, "edge stack deployed in us-east-1")
        line = one(r"^\s*(stack vega-v2-alerts alerts\.yaml [^\n]*)$", DEPLOY, "alerts stack deployed")
        self.assertNotIn("--region", line)

    def test_the_probe_reads_the_base_through_the_distribution(self):
        check = [b for kind, b in resources(self.edge).values() if kind == "AWS::Route53::HealthCheck"]
        self.assertEqual(len(check), 1)
        self.assertEqual(prop(check[0], "ResourcePath"), "/api/health")
        self.assertRegex(check[0], r"\n        Type: HTTPS\n")
        # /api/health reads api.publication and api.editions: a base that refuses is a 503.
        system = (ROOT / "backend/api/src/routes/system.mjs").read_text()
        self.assertRegex(system, r'path === "/api/health"\) \{\n\s+validateParams\(params, \[\]\);\n\s+const \[r\] = await read\(')
        probe = alarm_named(self.edge, "vega-v2-api-unreachable")
        self.assertEqual(prop(probe, "TreatMissingData"), "breaching")

    def test_thresholds_follow_the_numbers_they_come_from(self):
        copies = int(one(r"\n  ReservedConcurrency:\n    Type: Number\n    Default: (\d+)\n", API, "ReservedConcurrency default"))
        timeout = int(one(r"^      Timeout: (\d+)$", API, "function timeout"))
        self.assertEqual(float(prop(alarm_named(self.alerts, "vega-v2-api-copies"), "Threshold")), math.ceil(0.9 * copies))
        self.assertEqual(float(prop(alarm_named(self.alerts, "vega-v2-api-slow"), "Threshold")), 0.8 * timeout * 1000)
        logins = sum(migrate.CONNECTION_LIMITS.values())
        owner_margin = int(one(r"owner's margin: (\d+)", self.alerts, "owner's margin"))
        # The account's login counts once the account is switched on (Account=true, backend/account/FAILURE_MODES.md W11),
        # the PannaData loader's once /vega/v2/panna-deploy is on (Panna=true, backend/panna/FAILURE_MODES.md GH278-ah).
        threshold = prop(alarm_named(self.alerts, "vega-v2-db-connections"), "Threshold")
        both, account, panna, neither = (float(n) for n in re.fullmatch(
            r"!If \[Account, !If \[Panna, (\d+), (\d+)\], !If \[Panna, (\d+), (\d+)\]\]", threshold).groups())
        self.assertEqual(both, logins + owner_margin)
        self.assertEqual(account, logins - migrate.CONNECTION_LIMITS["panna"] + owner_margin)
        self.assertEqual(panna, logins - migrate.CONNECTION_LIMITS["account"] + owner_margin)
        self.assertEqual(neither, logins - migrate.CONNECTION_LIMITS["account"] - migrate.CONNECTION_LIMITS["panna"] + owner_margin)
        self.assertLess(both, INSTANCE_CONNECTIONS * 0.5)

    def test_alarms_name_what_the_other_stacks_create(self):
        function = one(r"^      FunctionName: (\S+)$", API, "API function name")
        log_group = one(r"^      LogGroupName: (\S+)$", API, "API log group")
        worker = text(AWS / "worker.yaml")
        live = text(AWS / "live.yaml")
        live_log_group = one(r"^    Properties: \{LogGroupName: (/ecs/vega-v2-live),", live, "live ingestor log group")
        worker_log_group = one(r"^    Properties: \{LogGroupName: (/ecs/vega-v2-worker),", worker, "worker log group")
        database = text(AWS / "database.yaml")
        dims = re.findall(r"\{Name: (\w+), Value: ([^}]+)\}", self.alerts)
        for key, value in dims:
            expected = {
                "FunctionName": {function, one(r"^      FunctionName: (vega-v2-live-read)$", live, "live read function")},
                "ClusterName": {one(r"^      ClusterName: (\S+)$", worker, "cluster")},
                "ServiceName": {one(r"^      ServiceName: (vega-v2-worker)$", worker, "worker service"),
                                one(r"^      ServiceName: (vega-v2-backfill)$", worker, "backfill service")},
                "DBInstanceIdentifier": {one(r"^      DBInstanceIdentifier: (\S+)$", database, "instance")},
                # GH204 + GH348: the EventBridge rules of alerts.yaml itself.
                "RuleName": set(re.findall(r"^      Name: (vega-v2-[a-z-]+-stops)$", self.alerts, re.M)),
                # GH168: Worker EMF lane dimension.
                "Lane": {"score"},
                # GH348: EventBridge Scheduler group dimension.
                "ScheduleGroup": {"default"},
            }[key]
            self.assertIn(value, expected, key)
        filters = [b for kind, b in resources(self.alerts).values() if kind == "AWS::Logs::MetricFilter"]
        self.assertEqual(len(filters), 6)
        self.assertEqual({prop(block, "LogGroupName") for block in filters}, {log_group, live_log_group, worker_log_group})
        self.assertIn("{Name: FunctionName, Value: " + function + "}", self.alerts)

    def test_the_address_stays_out_of_the_repository(self):
        for body in (self.alerts, self.edge):
            self.assertNotRegex(body, r"[\w.+-]+@[\w-]+\.[\w.]+")
            for name in ("AlertEmail", "AlertEmail2"):
                param = one(rf"\n  {name}:\n((?:    .*\n)+)", body, f"{name} parameter")
                self.assertIn("NoEcho: true", param)
                self.assertIn("Default: ''", param)
        read = one(r"^(alert_emails=\$\(aws [^\n]*)$", DEPLOY, "the addresses read")
        self.assertIn("/vega/v2/alert-email", read)
        self.assertTrue(read.rstrip().endswith("|| true)"), "a missing parameter must not stop the deploy")
        self.assertRegex(DEPLOY, r"no SSM parameter /vega/v2/alert-email")
        self.assertEqual(len(re.findall(r'AlertEmail="\$alert_email" AlertEmail2="\$alert_email2"', DEPLOY)), 2)

    def test_each_address_has_its_subscription_on_each_topic(self):
        for body in (self.alerts, self.edge):
            first = one(r"\n  AlertEmail:\n((?:    .*\n)+)", body, "AlertEmail parameter")
            second = one(r"\n  AlertEmail2:\n((?:    .*\n)+)", body, "AlertEmail2 parameter")
            self.assertEqual(prop(first, "AllowedPattern"), prop(second, "AllowedPattern"))
            sub = [b for kind, b in resources(body).values() if kind == "AWS::SNS::Subscription"]
            self.assertEqual(
                sorted((prop(b, "Condition"), prop(b, "Endpoint"), prop(b, "Protocol")) for b in sub),
                [("HasEmail", "!Ref AlertEmail", "email"), ("HasEmail2", "!Ref AlertEmail2", "email")])
            self.assertIn("HasEmail2: !Not [!Equals [!Ref AlertEmail2, '']]", body)

    @required(shutil.which("bash"), "bash")
    def test_the_deploy_gives_each_address_its_parameter(self):
        fragment = one(r"(\n# --- Alerts \(alerts\.yaml.*?# --- end of alerts ---\n)", DEPLOY, "alerts step of deploy.sh")

        def run(value, actions=""):
            script = (
                "set -euo pipefail\n"
                'aws() { printf "%s\\n" "$FAKE_VALUE"; }\n'
                'stack() { echo "stack $*"; }\n'
                # Each step writes the Deploy's state again first (GH157); its own tests are test_deploy_flow's.
                "hold_state() { :; }\n"
                "output() { echo E2NNDNWK491L8W; }\n"
                "COUNT=1; BACKFILL=1; media=https://d111111abcdef8.cloudfront.net\n" + fragment)
            env = {"PATH": "/usr/bin:/bin", "FAKE_VALUE": value}
            if actions:
                env["GITHUB_ACTIONS"] = actions
            done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout

        def overrides(out):
            lines = [line for line in out.splitlines() if line.startswith("stack ")]
            self.assertEqual(len(lines), 2, out)
            return [(re.search(r'AlertEmail=(\S*)', line).group(1), re.search(r'AlertEmail2=(\S*)', line).group(1)) for line in lines]

        self.assertEqual(overrides(run("a@example.org")), [("a@example.org", "")] * 2)
        self.assertEqual(overrides(run("a@example.org,b@example.net")), [("a@example.org", "b@example.net")] * 2)
        self.assertEqual(overrides(run(" a@example.org , b@example.net ")), [("a@example.org", "b@example.net")] * 2)
        self.assertEqual(overrides(run("a@example.org,")), [("a@example.org", "")] * 2)
        out = run("None")
        self.assertEqual(overrides(out), [("", "")] * 2)
        self.assertIn("no SSM parameter /vega/v2/alert-email", out)
        out = run("a@example.org,b@example.net,c@example.com")
        self.assertEqual(overrides(out), [("a@example.org", "b@example.net")] * 2)
        self.assertRegex(out, r"alerts: /vega/v2/alert-email holds more than two addresses")
        self.assertNotIn("c@example.com", out)
        self.assertIn("::add-mask::a@example.org", run("a@example.org", actions="true"))
        masked = run("a@example.org,b@example.net", actions="true")
        self.assertIn("::add-mask::a@example.org", masked)
        self.assertIn("::add-mask::b@example.net", masked)

    def test_no_alarm_sounds_on_a_handful_of_requests(self):
        for body in (self.alerts, self.edge):
            for alarm, block in alarms(body).items():
                with self.subTest(alarm=alarm):
                    self.assertIn(prop(block, "TreatMissingData"), {"notBreaching", "breaching"})
                    if prop(block, "TreatMissingData") == "breaching":
                        self.assertIn(
                            prop(block, "AlarmName"),
                            {
                                "vega-v2-api-unreachable",
                                "vega-v2-worker-down",
                                "vega-v2-backfill-down",
                                "vega-v2-daily-missing-success",
                                "vega-v2-panna-sync-missing-success",
                            },
                        )
        rate = alarm_named(self.edge, "vega-v2-api-edge-5xx")
        self.assertRegex(rate, r"Expression: 'IF\(requests >= 200, rate, 0\)'")
        for name in ("vega-v2-api-errors", "vega-v2-api-throttles", "vega-v2-api-5xx", "vega-v2-api-db-refused"):
            self.assertGreaterEqual(float(prop(alarm_named(self.alerts, name), "Threshold")), 5, name)

    def test_the_cloudformation_role_may_create_all_of_it(self):
        block = one(r"(\n              # --- Alerts \(alerts\.yaml.*?# --- end of alerts\n)", ROLES, "alerts block of the CloudFormation role")
        for needle in ("sns:CreateTopic", "sns:Subscribe", "sns:Unsubscribe", "sns:GetSubscriptionAttributes", "sns:ListSubscriptionsByTopic",
                       ":sns:${AWS::Region}:${AWS::AccountId}:vega-v2-alerts*", ":sns:us-east-1:${AWS::AccountId}:vega-v2-alerts*",
                       "cloudwatch:PutMetricAlarm", ":cloudwatch:us-east-1:${AWS::AccountId}:alarm:vega-v2-*",
                       "route53:CreateHealthCheck", "route53:DeleteHealthCheck", "route53:ChangeTagsForResource"):
            self.assertIn(needle, block)
        self.assertIn(":cloudformation:us-east-1:${AWS::AccountId}:stack/vega-v2-alerts-edge/*", ROLES)

    def test_the_role_may_read_change_and_end_a_subscription(self):
        # 23 November 2026, first deploy of the roles: `aws iam simulate-principal-policy` denied
        # the three actions on the topic's ARN, on a subscription's ARN and on `*`. IAM knows no
        # subscription resource: a statement scoped to the topic never applies to them, and the
        # stack would stop on EmailSubscription. They are granted on `*`, and nothing else is.
        block = one(r"(\n              # --- Alerts \(alerts\.yaml.*?# --- end of alerts\n)", ROLES, "alerts block of the CloudFormation role")
        statement = one(r"(              - Sid: AlertSubscriptions\n(?:                [^\n]*\n)+)", block, "AlertSubscriptions statement")
        actions = sorted(re.findall(r"'(sns:\w+)'", statement))
        self.assertEqual(actions, ["sns:GetSubscriptionAttributes", "sns:SetSubscriptionAttributes", "sns:Unsubscribe"])
        self.assertRegex(statement, r"\n                Resource: '\*'\n")

    def test_ci_lints_the_edge_template_for_its_region(self):
        self.assertRegex(CI, r"cfn-lint --regions us-east-1 -- infra/aws/alerts-edge\.yaml")


class AlarmsOfGH204Test(unittest.TestCase):
    """GH204-a, c, d (FAILURE_MODES_OPTIMISATIONS.md, written before this test)."""

    def setUp(self):
        self.alerts = text(ALERTS)
        self.deploy = DEPLOY
        self.roles = ROLES

    def test_GH204_a_the_p95_alarm(self):
        alarm = alarm_named(self.alerts, "vega-v2-api-p95")
        self.assertIn("{Name: FunctionName, Value: vega-v2-api}", alarm)
        # GH450 / VI-232: single 30-minute rolling p95 window (1/1 x 1800s) eliminates modulo-5 flapping.
        self.assertEqual((prop(alarm, "MetricName"), prop(alarm, "ExtendedStatistic"), prop(alarm, "Period"), prop(alarm, "EvaluationPeriods"),
                          prop(alarm, "DatapointsToAlarm"), prop(alarm, "Threshold"), prop(alarm, "TreatMissingData")),
                         ("Duration", "p95", "1800", "1", "1", "3000", "notBreaching"))

    def test_GH204_a_the_route_alarm_reads_the_rule(self):
        rule = [(name, b) for name, (kind, b) in resources(self.alerts).items() if kind == "AWS::CloudWatch::InsightRule"]
        self.assertEqual(len(rule), 1)
        self.assertIn("RuleName: vega-v2-api-route-5xx", rule[0][1])
        self.assertIn("RuleState: ENABLED", rule[0][1])
        alarm = alarm_named(self.alerts, "vega-v2-api-route-5xx")
        self.assertIn("Expression: \"INSIGHT_RULE_METRIC('vega-v2-api-route-5xx', 'MaxContributorValue')\"", alarm)
        # GH450 / VI-232: single 15-minute rolling window (>= 10 errors on one route) eliminates modulo-5 flapping.
        self.assertEqual((prop(alarm, "EvaluationPeriods"), prop(alarm, "DatapointsToAlarm"), prop(alarm, "Threshold"), prop(alarm, "TreatMissingData")),
                         ("1", "1", "10", "notBreaching"))
        self.assertRegex(alarm, r"Period: 900")

    def test_GH204_a_abnormal_stops_counted_per_service_while_it_is_meant_to_run(self):
        for service, condition in (("worker", "Worker"), ("backfill", "Backfill")):
            with self.subTest(service=service):
                rules = [b for kind, b in resources(self.alerts).values() if kind == "AWS::Events::Rule" and f"Name: vega-v2-{service}-stops" in b]
                self.assertEqual(len(rules), 1)
                rule = rules[0]
                self.assertEqual(prop(rule, "Condition"), condition)
                pattern = json.loads(re.search(r"EventPattern: '(.*)'", rule).group(1))
                self.assertEqual(pattern["source"], ["aws.ecs"])
                self.assertEqual(pattern["detail-type"], ["ECS Task State Change"])
                self.assertEqual(pattern["detail"]["group"], [f"service:vega-v2-{service}"])
                self.assertEqual(pattern["detail"]["lastStatus"], ["STOPPED"])
                self.assertEqual(sorted(pattern["detail"]["stopCode"]), ["EssentialContainerExited", "TaskFailedToStart"])
                self.assertNotIn("Targets", rule)
                alarm = alarm_named(self.alerts, f"vega-v2-{service}-restarts")
                self.assertEqual(prop(alarm, "Condition"), condition)
                self.assertEqual((prop(alarm, "Namespace"), prop(alarm, "MetricName"), prop(alarm, "Statistic"), prop(alarm, "Period"),
                                  prop(alarm, "Threshold"), prop(alarm, "TreatMissingData")),
                                 ("AWS/Events", "MatchedEvents", "Sum", "1800", "3", "notBreaching"))
                self.assertIn(f"{{Name: RuleName, Value: vega-v2-{service}-stops}}", alarm)

    def test_GH204_a_the_backfill_meant_to_run(self):
        alarm = alarm_named(self.alerts, "vega-v2-backfill-down")
        self.assertEqual(prop(alarm, "Condition"), "Backfill")
        self.assertIn("{Name: ServiceName, Value: vega-v2-backfill}", alarm)
        self.assertEqual(prop(alarm, "TreatMissingData"), "breaching")
        self.assertIn("WatchBackfill:", self.alerts)
        self.assertIn("Backfill: !Equals [!Ref WatchBackfill, 'true']", self.alerts)

    def test_GH204_a_the_dashboard(self):
        dashboards = [b for kind, b in resources(self.alerts).values() if kind == "AWS::CloudWatch::Dashboard"]
        self.assertEqual(len(dashboards), 1)
        body = dashboards[0]
        self.assertIn("DashboardName: vega-v2", body)
        for needle in ("AWS/Lambda", "Duration", "p95", "Vega/Api", "Responses5xx", "vega-v2-api-route-5xx", "AWS/ECS", "vega-v2-backfill",
                       "AWS/Events", "AWS/RDS", "AWS/CloudFront", "us-east-1", "alarms", "stats pct(ms, 95) by route"):
            self.assertIn(needle, body, needle)
        # GH204-f + GH348 + Track A OP-01/P1-12 + GH459: conditional worker (incl. DailyTask), backfill, PannaSync,
        # and all 7 live alarms are included in the Dashboard's Critical (email) and Warning (dashboard only) widgets.
        for needle in ("WorkerDownAlarm.Arn", "WorkerRestartsAlarm.Arn", "ScoreLagAlarm.Arn", "WorkerProviderDeferralsAlarm.Arn",
                       "DailyLaunchStopsAlarm.Arn", "DailyCrashStopsAlarm.Arn", "DailyMissingSuccessAlarm.Arn",
                       "PannaSyncLaunchStopsAlarm.Arn", "PannaSyncCrashStopsAlarm.Arn", "PannaSyncMissingSuccessAlarm.Arn",
                       "BackfillDownAlarm.Arn", "BackfillRestartsAlarm.Arn",
                       "LiveReadErrorsAlarm.Arn", "LiveIngestorLaunchStopsAlarm.Arn", "LiveIngestorCrashStopsAlarm.Arn",
                       "LiveCriticalErrorsAlarm.Arn", "LiveSchedulerErrorsAlarm.Arn", "LiveSchedulerDroppedAlarm.Arn", "LiveStaleFeedAlarm.Arn",
                       "${WorkerCriticalAlarms}", "${WorkerWarningAlarms}", "${BackfillAlarms}", "${PannaSyncAlarms}",
                       "${LiveCriticalAlarms}", "${LiveWarningAlarms}"):
            self.assertIn(needle, body, needle)
        template_str = re.search(r"DashboardBody: !Sub\n\s+- \|\n((?: {10}.*\n)+)", body)[1]
        base = {k: f"arn:aws:cloudwatch:us-east-2:361769570630:alarm:{k}" for k in
                ("Errors", "Throttles", "Copies", "Slow", "P95", "Five", "Route", "Refused", "Memory", "Swap", "Storage", "Cpu", "Connections", "CpuCredits", "CpuSurplus", "EbsByte", "EbsIo", "PannaLaunch", "PannaCrash")}
        worker_crit_sub = ',"arn:w-down","arn:w-rest","arn:d-launch","arn:d-crash","arn:d-miss"'
        worker_warn_sub = ',"arn:w-lag","arn:w-defer"'
        live_crit_sub = ',"arn:l-read","arn:l-launch","arn:l-crash","arn:l-crit","arn:l-sched","arn:l-drop"'
        live_warn_sub = ',"arn:l-stale"'
        for w_on in (False, True):
            for b_on in (False, True):
                for ps_on in (False, True):
                    for lv_on in (False, True):
                        rendered = template_str.replace("${AWS::Region}", "us-east-2")
                        subs = {
                            **base,
                            "WorkerCriticalAlarms": worker_crit_sub if w_on else "",
                            "WorkerWarningAlarms": worker_warn_sub if w_on else "",
                            "BackfillAlarms": ',"arn:b-down","arn:b-rest"' if b_on else "",
                            "PannaSyncAlarms": ',"arn:p-miss"' if ps_on else "",
                            "LiveCriticalAlarms": live_crit_sub if lv_on else "",
                            "LiveWarningAlarms": live_warn_sub if lv_on else "",
                        }
                        for k, v in subs.items():
                            rendered = rendered.replace("${" + k + "}", v)
                        doc = json.loads(rendered)
                        alarm_widgets = {wid["properties"]["title"]: wid["properties"]["alarms"] for wid in doc["widgets"] if wid["type"] == "alarm"}
                        self.assertEqual(set(alarm_widgets), {"Critical alarms (email)", "Warning alarms (dashboard only)"})
                        crit = alarm_widgets["Critical alarms (email)"]
                        warn = alarm_widgets["Warning alarms (dashboard only)"]
                        expected_crit = 13 + (5 if w_on else 0) + (2 if b_on else 0) + (1 if ps_on else 0) + (6 if lv_on else 0)
                        expected_warn = 6 + (2 if w_on else 0) + (1 if lv_on else 0)
                        self.assertEqual(len(crit), expected_crit)
                        self.assertEqual(len(warn), expected_warn)
                        self.assertFalse(set(crit) & set(warn), "dashboard critical and warning alarm widgets must be disjoint")

    def test_TrackA_standalone_daily_and_panna_sync_alarms_bypass_service_group_blind_spot(self):
        # OP-01 / P1-12: standalone ECS tasks vega-v2-daily and vega-v2-panna-sync are NOT matched by
        # group=service:vega-v2-worker; each MUST have dedicated taskDefinitionArn launch+crash EventBridge rules
        # (exitCode anything-but [0], Threshold 1) plus 24h missing-success log metric filter alarms.
        for slug, family, cond_crash, cond_miss in (
            ("daily", "vega-v2-daily", "Worker", "Worker"),
            ("panna-sync", "vega-v2-panna-sync", None, "PannaSync"),
        ):
            with self.subTest(family=family):
                launch_rules = [b for kind, b in resources(self.alerts).values() if kind == "AWS::Events::Rule" and f"Name: vega-v2-{slug}-launch-stops" in b]
                crash_rules = [b for kind, b in resources(self.alerts).values() if kind == "AWS::Events::Rule" and f"Name: vega-v2-{slug}-crash-stops" in b]
                self.assertEqual((len(launch_rules), len(crash_rules)), (1, 1), f"missing launch/crash rules for {family}")
                self.assertEqual(prop(launch_rules[0], "Condition"), cond_crash)
                self.assertEqual(prop(crash_rules[0], "Condition"), cond_crash)
                for rule_block in (launch_rules[0], crash_rules[0]):
                    self.assertNotIn("service:vega-v2-worker", rule_block, "standalone task rule MUST NOT filter on service:vega-v2-worker")
                    self.assertIn(f"task-definition/{family}:", rule_block)
                    self.assertIn("cluster/vega-v2", rule_block)
                    self.assertNotIn("Targets", rule_block)
                self.assertIn("TaskFailedToStart", launch_rules[0])
                self.assertIn("EssentialContainerExited", crash_rules[0])
                self.assertIn("anything-but", crash_rules[0])

                launch_alarm = alarm_named(self.alerts, f"vega-v2-{slug}-launch-stops")
                crash_alarm = alarm_named(self.alerts, f"vega-v2-{slug}-crash-stops")
                miss_alarm = alarm_named(self.alerts, f"vega-v2-{slug}-missing-success")
                self.assertEqual(prop(launch_alarm, "Condition"), cond_crash)
                self.assertEqual(prop(crash_alarm, "Condition"), cond_crash)
                self.assertEqual(prop(miss_alarm, "Condition"), cond_miss)
                self.assertEqual((prop(launch_alarm, "Threshold"), prop(launch_alarm, "TreatMissingData")), ("1", "notBreaching"))
                self.assertEqual((prop(crash_alarm, "Threshold"), prop(crash_alarm, "TreatMissingData")), ("1", "notBreaching"))
                # Track A #216 P2-2: 28x1h rolling window (24h cadence + 4h runtime/jitter grace) avoids daily 86400s flapping.
                self.assertEqual(
                    (
                        prop(miss_alarm, "Period"),
                        prop(miss_alarm, "EvaluationPeriods"),
                        prop(miss_alarm, "DatapointsToAlarm"),
                        prop(miss_alarm, "Threshold"),
                        prop(miss_alarm, "ComparisonOperator"),
                        prop(miss_alarm, "TreatMissingData"),
                    ),
                    ("3600", "28", "28", "1", "LessThanThreshold", "breaching"),
                )
                self.assertIn("28 hours", prop(miss_alarm, "AlarmDescription"))

        # Verify the metric filter patterns match real success lines and reject partial/error/locked runs!
        filters = {re.search(r"MetricName: (\w+)", b).group(1): prop(b, "FilterPattern")
                   for kind, b in resources(self.alerts).values() if kind == "AWS::Logs::MetricFilter"}
        daily_pat = filters.get("DailyOnceSuccess")
        panna_pat = filters.get("PannaSyncSuccess")
        self.assertIsNotNone(daily_pat, "missing DailyOnceSuccess metric filter")
        self.assertIsNotNone(panna_pat, "missing PannaSyncSuccess metric filter")
        self.assertTrue(cw_matches(daily_pat, "step=daily_once ms=4210 outcome=ok"))
        self.assertFalse(cw_matches(daily_pat, "step=daily_once ms=4210 outcome=partial_error"))
        self.assertFalse(cw_matches(daily_pat, "step=daily_once ms=0 outcome=skipped_locked"))
        self.assertFalse(cw_matches(daily_pat, "step=daily_once ms=10 outcome=stopped"))
        self.assertTrue(cw_matches(panna_pat, '{"event": "sync_complete", "at": "2026-12-02T16:12:00+00:00", "status": "ok", "errors": 0}'))
        self.assertFalse(cw_matches(panna_pat, '{"event": "sync_complete", "at": "2026-12-02T16:12:00+00:00", "status": "partial", "errors": 1}'))
        self.assertFalse(cw_matches(panna_pat, '{"event": "sync_start", "status": "ok"}'))
        # deploy.sh wires WatchPannaSync to alerts.yaml conditionally (panna_sync_on array) without perturbing default deploys.
        self.assertIn("WatchPannaSync:", self.alerts)
        self.assertIn("PannaSync: !Equals [!Ref WatchPannaSync, 'true']", self.alerts)
        self.assertIn('panna_sync_on=(WatchPannaSync="$watch_panna_sync")', self.deploy)
        alerts_call = one(r"(stack vega-v2-alerts alerts\.yaml [^\n]*\n[^\n]*)", self.deploy, "alerts stack deployed")
        self.assertIn('${panna_sync_on[@]+"${panna_sync_on[@]}"}', alerts_call)

    def test_GH348_live_ingestor_alarms_split_launch_crash_scheduler_and_freshness(self):
        # Split ECS launch vs crash rules (normal exitCode 0 excluded from crash rule!).
        launch_rule = [b for kind, b in resources(self.alerts).values() if kind == "AWS::Events::Rule" and "Name: vega-v2-live-launch-stops" in b]
        crash_rule = [b for kind, b in resources(self.alerts).values() if kind == "AWS::Events::Rule" and "Name: vega-v2-live-crash-stops" in b]
        self.assertEqual((len(launch_rule), len(crash_rule)), (1, 1))
        self.assertEqual(prop(launch_rule[0], "Condition"), "Live")
        self.assertEqual(prop(crash_rule[0], "Condition"), "Live")
        self.assertIn("TaskFailedToStart", launch_rule[0])
        self.assertIn("EssentialContainerExited", crash_rule[0])
        self.assertIn("anything-but", crash_rule[0])
        for name in (
            "vega-v2-live-launch-stops",
            "vega-v2-live-crash-stops",
            "vega-v2-live-critical-errors",
            "vega-v2-live-scheduler-errors",
            "vega-v2-live-scheduler-dropped",
            "vega-v2-live-stale-feed",
        ):
            alarm = alarm_named(self.alerts, name)
            self.assertEqual(prop(alarm, "Condition"), "Live", name)
            self.assertEqual(prop(alarm, "TreatMissingData"), "notBreaching", name)
        stale = alarm_named(self.alerts, "vega-v2-live-stale-feed")
        # GH450 / VI-232: 5 consecutive minutes > 300 s eliminates weekend matchday polling waves while catching real stalls.
        self.assertEqual(
            (prop(stale, "Namespace"), prop(stale, "MetricName"), prop(stale, "Period"),
             prop(stale, "EvaluationPeriods"), prop(stale, "DatapointsToAlarm"), prop(stale, "Threshold")),
            ("Vega/Live", "MaxFreshnessAgeSeconds", "60", "5", "5", "300"),
        )
        sched = alarm_named(self.alerts, "vega-v2-live-scheduler-errors")
        self.assertEqual((prop(sched, "Namespace"), prop(sched, "MetricName"), prop(sched, "Threshold")), ("AWS/Scheduler", "TargetErrorCount", "2"))
        self.assertNotIn("InvocationDroppedCount", sched, "avoid double-counting single failed scheduler launch")
        self.assertIn("default schedule group", prop(sched, "AlarmDescription").lower())
        dropped = alarm_named(self.alerts, "vega-v2-live-scheduler-dropped")
        self.assertEqual((prop(dropped, "Namespace"), prop(dropped, "MetricName"), prop(dropped, "Threshold")), ("AWS/Scheduler", "InvocationDroppedCount", "2"))
        self.assertIn("{Name: ScheduleGroup, Value: default}", dropped)
        w_defer = alarm_named(self.alerts, "vega-v2-worker-provider-deferrals")
        self.assertEqual((prop(w_defer, "Condition"), prop(w_defer, "Namespace"), prop(w_defer, "MetricName"), prop(w_defer, "Threshold")),
                         ("Worker", "Vega/Worker", "WorkerProviderDeferrals", "1"))

    def test_GH340_database_swap_usage_alarm_and_dashboard_metric(self):
        alarm = alarm_named(self.alerts, "vega-v2-db-high-swap")
        # GH364 / VI-195: 60-minute trailing average > 512 MiB (1 of 1) eliminates normal db.t4g.medium paging noise
        # and modulo-5 sliding phase flaps while catching sustained chronic swap storms under the same logical ID.
        self.assertEqual(
            (prop(alarm, "Namespace"), prop(alarm, "MetricName"), prop(alarm, "Statistic"),
             prop(alarm, "Period"), prop(alarm, "EvaluationPeriods"), prop(alarm, "DatapointsToAlarm"),
             prop(alarm, "Threshold"), prop(alarm, "ComparisonOperator"), prop(alarm, "TreatMissingData")),
            ("AWS/RDS", "SwapUsage", "Average", "3600", "1", "1", "536870912", "GreaterThanThreshold", "notBreaching"),
        )
        self.assertEqual(alarms(self.alerts).get("DatabaseHighSwapAlarm"), alarm)
        self.assertIn("512 MiB", prop(alarm, "AlarmDescription"))
        self.assertIn("60-minute", prop(alarm, "AlarmDescription"))
        self.assertIn("dashboard only", prop(alarm, "AlarmDescription").lower())
        self.assertIn("{Name: DBInstanceIdentifier, Value: vega-football-db-postgres}", alarm)
        # GH #459: swap pressure is a non-critical warning alarm (CloudWatch dashboard only; no SNS email).
        self.assertIsNone(prop(alarm, "AlarmActions"))
        self.assertIsNone(prop(alarm, "OKActions"))
        dash = [b for kind, b in resources(self.alerts).values() if kind == "AWS::CloudWatch::Dashboard"][0]
        self.assertIn("SwapUsage", dash)
        self.assertIn("DatabaseHighSwapAlarm.Arn", dash)

    def test_GH204_c_the_deploy_watches_the_backfill_as_it_sets_it(self):
        self.assertIn('watch_backfill=true; [ "$BACKFILL" = 0 ] && watch_backfill=false', self.deploy)
        line = one(r"^(stack vega-v2-alerts alerts\.yaml [^\n]*)$", self.deploy, "alerts stack deployed")
        self.assertIn('WatchBackfill="$watch_backfill"', line)

    def test_GH204_d_the_cloudformation_role_may_create_them(self):
        block = one(r"(\n              # --- Alerts \(alerts\.yaml.*?# --- end of alerts\n)", self.roles, "alerts block of the CloudFormation role")
        # The dashboard's own ARN, not a pattern (GH204-e).
        for needle in ("cloudwatch:PutDashboard", ":dashboard/vega-v2'", "cloudwatch:PutInsightRule", ":insight-rule/vega-v2-*",
                       "events:PutRule", ":rule/vega-v2-*"):
            self.assertIn(needle, block)
        grants = one(r"^  DeployGrants: \{Value: '(\d+)'\}$", self.roles, "the deployed grants version")
        self.assertIn(f'[ "$(output vega-v2-deploy-roles DeployGrants)" = {grants} ]', self.deploy)


MIB = 1024 ** 2
COMPARE = {"GreaterThanThreshold": operator.gt, "GreaterThanOrEqualToThreshold": operator.ge,
           "LessThanThreshold": operator.lt, "LessThanOrEqualToThreshold": operator.le}
STAT_AGG = {"Average": lambda xs: sum(xs) / len(xs), "Minimum": min, "Maximum": max, "Sum": sum}
# Synthetic 1-minute SwapUsage readings, in bytes. PEAK matches the 1,264 MiB GH #340 storm peak.
CALM_MIB = 150
CALM_120M = [CALM_MIB * MIB] * 120
PEAK = 1264 * MIB


def _percentile(xs, pct):
    ordered = sorted(xs)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return ordered[idx]


def alarm_periods(block):
    direct = prop(block, "Period")
    if direct is not None:
        return [int(direct)]
    return [int(p) for p in re.findall(r"\bPeriod:\s*(\d+)", block)]


def alarm_transitions_1m(alarm, minute_values, threshold_override=None):
    """Exact 1-minute CloudWatch sliding-window evaluator for standard-resolution alarms (Period >= 60,
    Period * EvaluationPeriods <= 86400). At every minute t, CloudWatch buckets the trailing EvaluationPeriods
    disjoint windows of width Period seconds and enters ALARM when at least DatapointsToAlarm breach Threshold.
    Supports Statistic (Average/Minimum/Maximum/Sum), ExtendedStatistic (pNN), and INSIGHT_RULE_METRIC Sum."""
    periods = alarm_periods(alarm)
    assert len(set(periods)) == 1, f"expected uniform Period, got {periods}"
    period_s = periods[0]
    assert period_s >= 60 and period_s % 60 == 0, f"expected whole-minute Period >= 60, got {period_s}"
    period_m = period_s // 60
    n = int(prop(alarm, "EvaluationPeriods"))
    m = int(prop(alarm, "DatapointsToAlarm") or n)
    assert period_s * n <= 86400, f"evaluation span {period_s * n}s exceeds 24h (switches CloudWatch off 1-min cadence)"
    cmp_fn = COMPARE[prop(alarm, "ComparisonOperator")]
    stat = prop(alarm, "Statistic")
    ext_stat = prop(alarm, "ExtendedStatistic")
    if stat:
        agg_fn = STAT_AGG[stat]
    elif ext_stat and re.fullmatch(r"p\d+(?:\.\d+)?", ext_stat):
        pct = float(ext_stat[1:])
        agg_fn = lambda xs, _p=pct: _percentile(xs, _p)
    elif "INSIGHT_RULE_METRIC(" in alarm:
        # For a single failing route (dominant contributor), MaxContributorValue over Period sums per-minute counts.
        agg_fn = sum
    else:
        raise AssertionError(f"unsupported statistic in alarm: {prop(alarm, 'AlarmName')}")
    threshold = float(threshold_override if threshold_override is not None else prop(alarm, "Threshold"))

    span = period_m * n
    assert len(minute_values) >= span, "series shorter than evaluation span"
    # Scenario opens on a calm window starting in OK.
    init_breaches = sum(
        1 for k in range(n)
        if cmp_fn(agg_fn(minute_values[span - (k + 1) * period_m:span - k * period_m]), threshold)
    )
    assert init_breaches < m, "a scenario opens on a calm baseline: the alarm must start in OK"

    state, transitions = "OK", []
    for end in range(span, len(minute_values) + 1):
        breaches = sum(
            1 for k in range(n)
            if cmp_fn(agg_fn(minute_values[end - (k + 1) * period_m:end - k * period_m]), threshold)
        )
        now = "ALARM" if breaches >= m else "OK"
        if now != state:
            transitions.append((end, now))
            state = now
    return transitions


def alarm_emails(alarm, minute_values, threshold_override=None):
    return [state for _, state in alarm_transitions_1m(alarm, minute_values, threshold_override=threshold_override)]


class HighSwapEmailsTest(unittest.TestCase):
    """GH364 / VI-195: 1-minute CloudWatch sliding-window verification against live production failure modes.
    Failure modes FM-1..FM-9 and expected emails were documented first in
    docs/audits/2026-12-02/preuves/gh364-db-high-swap-repeats/EVIDENCE.md. Each scenario opens on 120 calm minutes."""

    def setUp(self):
        self.alerts = text(ALERTS)
        self.alarm = alarm_named(self.alerts, "vega-v2-db-high-swap")
        self.exact = int(prop(self.alarm, "Threshold"))

    def check(self, *cases):
        for name, minutes, expected in cases:
            with self.subTest(name):
                self.assertEqual(alarm_emails(self.alarm, CALM_120M + minutes), expected)

    def test_GH364_a_normal_t4g_medium_baseline_oscillation_sends_nothing(self):
        # FM-1: routine 240-350 MiB Linux page-cache oscillation (as seen on Dec 4 morning & calm Nov 23-24).
        osc = [(240 + (i % 10) * 12) * MIB for i in range(120)] + CALM_120M
        self.check(("2h 240-350 MiB oscillation", osc, []))

    def test_GH364_b_modulo_five_sliding_phase_dip_around_256_mib_sends_nothing(self):
        # FM-2: Dec 2 05:45-06:15 UTC / Dec 4 pattern — 300-420 MiB with brief 5m dip to 224 MiB that caused
        # modulo-5 flapping under 3/3 and 3/4 x 5m @ 256 MiB.
        episode = (
            [320 * MIB] * 10
            + [420 * MIB] * 5
            + [224 * MIB] * 5
            + [380 * MIB] * 15
            + [250 * MIB] * 5
            + [310 * MIB] * 15
            + CALM_120M
        )
        self.check(("Dec 2/4 modulo-5 phase dip episode", episode, []))

    def test_GH364_c_transient_heavy_batch_burst_sends_nothing(self):
        # FM-3: short 30-minute heavy batch job spiking to 850 MiB then returning to normal.
        self.check(
            ("20m batch at 850 MiB", [850 * MIB] * 20 + CALM_120M, []),
            ("30m batch at 850 MiB", [850 * MIB] * 30 + CALM_120M, []),
        )

    def test_GH364_d_sustained_chronic_swap_alerts_once_despite_brief_dips(self):
        # FM-4: sustained chronic swap with a 10-minute dip to 200 MiB mid-incident sends 1 ALARM and 1 OK, no flaps.
        sustained_600 = [600 * MIB] * 65 + [200 * MIB] * 10 + [600 * MIB] * 30 + CALM_120M
        sustained_900 = [900 * MIB] * 45 + [200 * MIB] * 10 + [900 * MIB] * 45 + CALM_120M
        self.check(
            ("sustained 600 MiB with 10m dip", sustained_600, ["ALARM", "OK"]),
            ("sustained 900 MiB with 10m dip", sustained_900, ["ALARM", "OK"]),
        )

    def test_GH364_e_catastrophic_gh340_storm_alerts_within_20_minutes(self):
        # FM-5: sudden GH #340-scale 1,264 MiB storm triggers ALARM within 20 minutes and recovers once calm.
        transitions = alarm_transitions_1m(self.alarm, CALM_120M + [PEAK] * 60 + CALM_120M)
        self.assertEqual([state for _, state in transitions], ["ALARM", "OK"])
        detect_min = transitions[0][0] - len(CALM_120M)
        self.assertLessEqual(detect_min, 20, f"expected detection <= 20 min, got {detect_min} min")

    def test_GH364_f_recovery_and_second_distinct_incident_both_alert(self):
        # FM-6: two separate 45-minute 900 MiB incidents 2 hours apart both alert and recover cleanly.
        two_incidents = [900 * MIB] * 45 + CALM_120M + [900 * MIB] * 45 + CALM_120M
        self.check(("two distinct 900 MiB incidents", two_incidents, ["ALARM", "OK", "ALARM", "OK"]))

    def test_GH364_g_exact_threshold_boundary_is_strictly_greater(self):
        # FM-7: GreaterThanThreshold — exact 512 MiB does not alert; 512 MiB + 1 byte for a full window does.
        self.check(
            ("exact 512 MiB for 90m", [512 * MIB] * 90 + CALM_120M, []),
            ("512 MiB + 1 byte for 60m", [512 * MIB + 1] * 60, ["ALARM"]),
            ("512 MiB + 1 byte for 59m only", [512 * MIB + 1] * 59, []),
        )
        self.assertEqual(self.exact, 512 * MIB)

    def test_GH364_h_slow_noisy_ramp_sends_single_alarm_and_ok(self):
        # FM-8: deterministic slow ramp 100 -> 700 -> 100 MiB over 4h with +/-35 MiB 1-min jitter.
        jitter = [((i * 37) % 71 - 35) for i in range(240)]
        ramp = (
            [int((100 + 600 * (t / 120) + jitter[t]) * MIB) for t in range(120)]
            + [int((700 - 600 * (t / 120) + jitter[120 + t]) * MIB) for t in range(120)]
            + CALM_120M
        )
        self.check(("4h noisy ramp 100->700->100 MiB", ramp, ["ALARM", "OK"]))

    def test_GH364_i_the_low_memory_alarm_keeps_its_own_settings(self):
        # FM-9 (GH364) + GH450 / VI-232: DatabaseLowMemoryAlarm keeps its 300 MiB threshold and SNS actions,
        # upgraded to a single 15-minute rolling Average (1/1 x 900s) to eliminate modulo-5 flapping.
        memory = alarm_named(self.alerts, "vega-v2-db-low-memory")
        self.assertEqual(
            (prop(memory, "MetricName"), prop(memory, "Statistic"), prop(memory, "Period"), prop(memory, "EvaluationPeriods"),
             prop(memory, "DatapointsToAlarm"), prop(memory, "Threshold"), prop(memory, "ComparisonOperator"),
             prop(memory, "TreatMissingData"), prop(memory, "AlarmActions"), prop(memory, "OKActions")),
            ("FreeableMemory", "Average", "900", "1", "1", "314572800", "LessThanThreshold", "notBreaching",
             "[!Ref Topic]", "[!Ref Topic]"))


class AntiFlapAndLiveFreshnessTest(unittest.TestCase):
    """GH450 / VI-232: 1-minute CloudWatch sliding-window verification and systemic anti-flap contract.
    Failure modes FM-1..FM-10 and expected transitions were documented first in
    docs/audits/2026-12-06/preuves/gh450-alerts-anti-flap/EVIDENCE.md."""

    def setUp(self):
        self.alerts = text(ALERTS)
        self.edge = text(EDGE)

    def test_GH450_a_live_stale_feed_ignores_matchday_freshness_waves(self):
        # FM-1: Sat Dec 5 matchday pattern — repeated 4-10m waves in 190-295s plus a 3-min peak up to 383s.
        stale = alarm_named(self.alerts, "vega-v2-live-stale-feed")
        matchday = (
            [90] * 15
            + [195, 220, 245, 270, 250, 230, 210, 190, 185, 195]  # 10m wave > 180s
            + [120] * 10
            + [260, 290, 315, 383, 330, 280, 240]  # 3m peak > 300s (max 383s)
            + [130] * 10
            + [200, 240, 275, 295, 260, 210]  # 6m wave > 180s
            + [100] * 15
        )
        self.assertEqual(alarm_emails(stale, matchday), [])

    def test_GH450_b_live_stale_feed_catches_real_stall_within_six_minutes(self):
        # FM-2: Dec 4 real live stall (monotonically climbing past 300s to 900s, then recovering).
        stale = alarm_named(self.alerts, "vega-v2-live-stale-feed")
        calm = [80] * 15
        ramp = [120, 180, 240, 291]  # last minute <= 300s
        stalled = [351, 411, 471, 531, 591, 651, 711, 771, 831, 891]
        transitions = alarm_transitions_1m(stale, calm + ramp + stalled + [60] * 15)
        self.assertEqual([state for _, state in transitions], ["ALARM", "OK"])
        detect_after_300 = transitions[0][0] - (len(calm) + len(ramp))
        self.assertLessEqual(detect_after_300, 6, f"expected ALARM within 6m of >300s, got {detect_after_300}m")

    def test_GH450_c_api_p95_does_not_flap_modulo_five_during_sustained_overload(self):
        # FM-3 & FM-4: Dec 6 sustained overload with two 5-min dips to 2900 ms (previously 34 emails in 90m),
        # plus brief 3-min spike to 6000 ms amid calm traffic.
        p95 = alarm_named(self.alerts, "vega-v2-api-p95")
        calm = [400] * 60
        overload = (
            [5200] * 25
            + [2900] * 5  # single 5-min dip below 3000 ms (Dec 6 12:18 bucket)
            + [6800] * 15
            + [2980] * 5  # second 5-min dip below 3000 ms (Dec 6 12:20 bucket)
            + [5800] * 20
        )
        self.assertEqual(alarm_emails(p95, calm + overload + calm), ["ALARM", "OK"])
        # Brief 1-min spike amid calm traffic stays silent (1/30 = 3.3% < 5% stays below 30m p95).
        self.assertEqual(alarm_emails(p95, calm + [6000] + calm), [])
        # Same anti-flap property for vega-v2-api-slow (1/1 x 900s p90 >= 20000 ms).
        slow = alarm_named(self.alerts, "vega-v2-api-slow")
        self.assertEqual(alarm_emails(slow, calm + [22000] + calm), [])
        self.assertEqual(alarm_emails(slow, calm + [22000] * 15 + [18000] * 5 + [22000] * 15 + calm), ["ALARM", "OK"])

    def test_GH450_d_api_route_5xx_ignores_stray_errors_and_alerts_once_on_sustained_route_failure(self):
        # FM-5: Stray 2 errors / 5m background noise stays silent; Dec 6 sustained route failure alerts once.
        route = alarm_named(self.alerts, "vega-v2-api-route-5xx")
        calm = [0] * 30
        stray_noise = [1, 0, 1, 0, 0] * 6  # 2 per 5m = 6 per 15m (flapped under >=2 x 3/3, silent under >=10 x 1/1)
        self.assertEqual(alarm_emails(route, calm + stray_noise + calm), [])
        sustained = [2, 1, 2, 1, 1, 0, 0, 1, 0, 0, 2, 2, 2, 1, 2, 2, 1, 2, 1, 1]
        self.assertEqual(alarm_emails(route, calm + sustained + calm), ["ALARM", "OK"])

    def test_GH450_e_api_5xx_ignores_minor_blip_and_alerts_once_despite_brief_lull(self):
        # FM-6: Minor 12-error blip stays silent; sustained Dec 6 burst with brief 4-min lull alerts once.
        api_5xx = alarm_named(self.alerts, "vega-v2-api-5xx")
        calm = [0] * 30
        minor_blip = [4, 4, 4] + [0] * 30
        self.assertEqual(alarm_emails(api_5xx, calm + minor_blip), [])
        burst_with_lull = [3] * 8 + [0] * 4 + [3] * 10
        self.assertEqual(alarm_emails(api_5xx, calm + burst_with_lull + calm), ["ALARM", "OK"])

    def test_GH450_f_error_and_throttle_sum_alarms_do_not_echo_or_flap_modulo_five(self):
        # FM-7: Sum alarms alert once on sustained bursts with brief lulls (zero 2/3 x 5m ghost echoes).
        calm = [0] * 30
        for name, burst in (
            ("vega-v2-api-errors", [3, 3] + [0] * 4 + [3, 3]),
            ("vega-v2-live-read-errors", [3, 3] + [0] * 4 + [3, 3]),
            ("vega-v2-api-throttles", [12, 12] + [0] * 3 + [12, 12]),
        ):
            with self.subTest(alarm=name):
                alarm = alarm_named(self.alerts, name)
                self.assertEqual(alarm_emails(alarm, calm + burst + calm), ["ALARM", "OK"])

    def test_GH450_g_average_alarms_ignore_brief_bursts_and_alert_once_on_sustained_breach(self):
        # FM-8: Average alarms never trip on a 2-minute spike and alert exactly once on a sustained breach with a dip.
        cases = (
            ("vega-v2-db-high-cpu", 25.0, [99.0] * 2, [96.0] * 25 + [70.0] * 3 + [96.0] * 15, None),
            ("vega-v2-db-cpu-credits", 200.0, [20.0] * 2, [25.0] * 15 + [42.0] * 5 + [25.0] * 15, None),
            ("vega-v2-db-ebs-byte-balance", 90.0, [5.0] * 2, [10.0] * 15 + [22.0] * 5 + [10.0] * 15, None),
            ("vega-v2-db-ebs-io-balance", 90.0, [5.0] * 2, [10.0] * 15 + [22.0] * 5 + [10.0] * 15, None),
            ("vega-v2-db-low-memory", 1500 * MIB, [200 * MIB] * 2, [220 * MIB] * 15 + [350 * MIB] * 5 + [220 * MIB] * 15, None),
            ("vega-v2-db-connections", 15.0, [130.0] * 2, [130.0] * 15 + [90.0] * 5 + [130.0] * 15, 114.0),
            ("vega-v2-api-copies", 4.0, [32.0] * 2, [32.0] * 15 + [25.0] * 5 + [32.0] * 15, None),
        )
        for name, base, spike, sustained, thr in cases:
            with self.subTest(alarm=name):
                alarm = alarm_named(self.alerts, name)
                calm = [base] * 60
                self.assertEqual(alarm_emails(alarm, calm + spike + calm, threshold_override=thr), [])
                self.assertEqual(alarm_emails(alarm, calm + sustained + calm, threshold_override=thr), ["ALARM", "OK"])

    def test_GH450_h_worker_score_lag_does_not_modulo_five_echo_on_two_minute_spike(self):
        # FM-9: Nov 29/30 pattern — 2-minute spike straddling a 5-min boundary previously fired 4 emails (2 echoes).
        lag = alarm_named(self.alerts, "vega-v2-worker-score-lag")
        calm = [10.0] * 30
        two_min_spike = [360.0, 375.0]
        emails = alarm_emails(lag, calm + two_min_spike + calm)
        self.assertLessEqual(len(emails), 2, f"modulo-5 ghost echo detected: {emails}")

    def test_GH450_i_systemic_anti_flap_invariant_across_all_alert_templates(self):
        # FM-10: Systemic contract across alerts.yaml and alerts-edge.yaml preventing future modulo-5 regressions.
        heartbeats = {
            "vega-v2-api-unreachable",
            "vega-v2-worker-down",
            "vega-v2-backfill-down",
            "vega-v2-daily-missing-success",
            "vega-v2-panna-sync-missing-success",
        }
        for body in (self.alerts, self.edge):
            for logical_id, block in alarms(body).items():
                name = prop(block, "AlarmName")
                periods = alarm_periods(block)
                self.assertTrue(periods, f"{logical_id} ({name}) has no Period")
                max_period = max(periods)
                eval_periods = int(prop(block, "EvaluationPeriods"))
                dta = int(prop(block, "DatapointsToAlarm") or eval_periods)
                missing = prop(block, "TreatMissingData")
                with self.subTest(alarm=name):
                    if missing == "breaching":
                        self.assertIn(name, heartbeats)
                    else:
                        if max_period > 60:
                            self.assertEqual(
                                (eval_periods, dta),
                                (1, 1),
                                f"{name} has Period={max_period}s with {dta}/{eval_periods} evaluation (modulo-P flap hazard)",
                            )
                        if eval_periods == 1 and max_period >= 600:
                            stats = set(re.findall(r"\b(?:Statistic|Stat):\s*(\S+)", block))
                            self.assertFalse(
                                stats & {"Maximum", "Minimum"},
                                f"{name} uses extreme stat {stats} over single {max_period}s window (1-min burst hazard)",
                            )


class SeverityTieringTest(unittest.TestCase):
    """GH #459: Critical (email ALARM + OK) vs Warning (CloudWatch Dashboard only) severity tiering contract.
    Failure modes FM-ST-1..FM-ST-7 and expected outcomes were documented first in
    docs/audits/2026-12-06/preuves/gh459-alerts-severity-tiering/EVIDENCE.md."""

    def setUp(self):
        self.alerts = text(ALERTS)
        self.edge = text(EDGE)
        self.readme = text(AWS / "README.md")

    def test_GH459_a_warning_alarms_omit_sns_actions_and_note_dashboard_only(self):
        # FM-ST-1 & FM-ST-5: warning alarms send zero SNS email, omit actions cleanly (never ActionsEnabled: false
        # or empty [] lists), preserve TreatMissingData: notBreaching, and clearly say "dashboard only".
        for name in sorted(WARNING_DASHBOARD_ONLY_ALARMS):
            with self.subTest(alarm=name):
                block = alarm_named(self.alerts, name)
                self.assertIsNone(prop(block, "AlarmActions"))
                self.assertIsNone(prop(block, "OKActions"))
                self.assertNotIn("AlarmActions:", block)
                self.assertNotIn("OKActions:", block)
                self.assertNotIn("ActionsEnabled:", block)
                self.assertEqual(prop(block, "TreatMissingData"), "notBreaching")
                self.assertIn("dashboard only", prop(block, "AlarmDescription").lower())

    def test_GH459_b_critical_alarms_keep_alarm_and_ok_email_actions_fail_closed(self):
        # FM-ST-2: all 29 critical alarms (27 in alerts.yaml incl. EBS byte/IO balance + 2 in alerts-edge.yaml) send ALARM + OK to Topic.
        critical_main = [
            prop(block, "AlarmName")
            for block in alarms(self.alerts).values()
            if prop(block, "AlarmName") not in WARNING_DASHBOARD_ONLY_ALARMS
        ]
        critical_edge = [prop(block, "AlarmName") for block in alarms(self.edge).values()]
        self.assertEqual(len(WARNING_DASHBOARD_ONLY_ALARMS), 9)
        self.assertEqual(len(critical_main), 27)
        self.assertEqual(len(critical_edge), 2)
        for body, names in ((self.alerts, critical_main), (self.edge, critical_edge)):
            for name in names:
                with self.subTest(alarm=name):
                    block = alarm_named(body, name)
                    self.assertEqual(prop(block, "AlarmActions"), "[!Ref Topic]")
                    self.assertEqual(prop(block, "OKActions"), "[!Ref Topic]")

    def test_GH459_c_heartbeats_and_edge_alarms_are_never_warning_only(self):
        # FM-ST-3: all breaching heartbeat alarms and all us-east-1 edge alarms must remain critical.
        edge_names = {prop(b, "AlarmName") for b in alarms(self.edge).values()}
        self.assertFalse(edge_names & WARNING_DASHBOARD_ONLY_ALARMS)
        for body in (self.alerts, self.edge):
            for block in alarms(body).values():
                if prop(block, "TreatMissingData") == "breaching":
                    name = prop(block, "AlarmName")
                    self.assertNotIn(name, WARNING_DASHBOARD_ONLY_ALARMS, f"heartbeat {name} must stay critical")
                    self.assertEqual(prop(block, "AlarmActions"), "[!Ref Topic]")
                    self.assertEqual(prop(block, "OKActions"), "[!Ref Topic]")

    def test_GH459_d_dashboard_partitions_all_alerts_yaml_alarms_by_severity(self):
        # FM-ST-4: prove by mapping Dashboard !Sub bindings to actual logical IDs that EVERY critical alarm
        # of alerts.yaml appears ONLY in "Critical alarms (email)" and EVERY warning alarm appears ONLY in
        # "Warning alarms (dashboard only)".
        dash = [b for kind, b in resources(self.alerts).values() if kind == "AWS::CloudWatch::Dashboard"][0]
        template_str = re.search(r"DashboardBody: !Sub\n\s+- \|\n((?: {10}.*\n)+)", dash)[1]
        bindings_section = dash.split("\n          ]}\n", 1)[1]
        bindings = dict(re.findall(r"^        (?:- |  )(\w+):\s*(.+)$", bindings_section, re.M))

        def logical_ids_for(var_name):
            expr = bindings[var_name]
            return re.findall(r"(\w+)\.Arn", expr)

        rendered = template_str.replace("${AWS::Region}", "us-east-2")
        for var_name in bindings:
            ids = logical_ids_for(var_name)
            if var_name.endswith("Alarms"):
                replacement = "".join(f',"{lid}"' for lid in ids)
            else:
                self.assertEqual(len(ids), 1, f"{var_name} expected 1 alarm ARN, got {ids}")
                replacement = ids[0]
            rendered = rendered.replace("${" + var_name + "}", replacement)

        doc = json.loads(rendered)
        widgets = {w["properties"]["title"]: set(w["properties"]["alarms"]) for w in doc["widgets"] if w["type"] == "alarm"}
        self.assertEqual(set(widgets), {"Critical alarms (email)", "Warning alarms (dashboard only)"})

        all_alarms = alarms(self.alerts)
        expected_warn_ids = {lid for lid, blk in all_alarms.items() if prop(blk, "AlarmName") in WARNING_DASHBOARD_ONLY_ALARMS}
        expected_crit_ids = set(all_alarms) - expected_warn_ids
        self.assertEqual(widgets["Critical alarms (email)"], expected_crit_ids)
        self.assertEqual(widgets["Warning alarms (dashboard only)"], expected_warn_ids)

    def test_GH459_e_readme_documents_critical_and_warning_tiers(self):
        # FM-ST-7: infra/aws/README.md clearly documents the Critical (email) vs Warning (dashboard only) policy
        # and mentions every warning alarm.
        alerts_doc = self.readme.split("## Alerts\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn("Critical", alerts_doc)
        self.assertIn("Warning", alerts_doc)
        self.assertIn("dashboard only", alerts_doc.lower())
        for name in sorted(WARNING_DASHBOARD_ONLY_ALARMS):
            self.assertIn(f"`{name}`", alerts_doc, f"README missing warning alarm {name}")


if __name__ == "__main__":
    unittest.main()
