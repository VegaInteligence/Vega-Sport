"""What a Deploy does about the account, in each state of the owner's preparation (backend/account/FAILURE_MODES.md
W1 to W12, written before these tests).

The real infra/aws/deploy.sh and infra/aws/ci/secrets.sh run from the repository root, offline: `aws`, `npm`,
`python3`, `docker` and `node` are the stateful stand-ins of deploy_fakes.py on PATH (`node` runs the real probe of step
12 with the real Node.js when a test asks it: FAILURE_MODES_OPTIMISATIONS.md, GH220-s). The stand-in `aws` answers
from a JSON state (SSM parameters, stacks with their outputs, parameters and status, ECR, the Deploy's state in S3),
records every call, and keeps what a call writes. `python3` stands in for infra/aws/package_api.py (the packages are
built for real in CI, job « Read API package ») and runs the other infra scripts for real; the migrate task's exit
codes are scripted here (test_deploy_flow.py runs the real one). A run is judged on the calls it made: the stacks
deployed with their overrides, the parameters written, the uploads, the tasks, and on its log.

Evidence: one JSON file per Deploy run (the state given, the environment, the exit code, the log, every call, the
state after; the secrets in it are the run's own random ones) in VEGA_ACCOUNT_DEPLOY_EVIDENCE, or by default
<tmp>/vega-account-deploy/<run>/. Rerun: PYTHONPATH=backend:backend/tests python3 -m unittest -v test_account_deploy
"""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import deploy_fakes

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT = "361769570630"
RELEASES = f"vega-v2-releases-{ACCOUNT}-us-east-2"
# The Deploy's state lives in the roles stack's bucket (FAILURE_MODES_OPTIMISATIONS.md GH157.3).
STATE_BUCKET = f"vega-v2-deploy-state-{ACCOUNT}-us-east-2"
TAG = "0123456789abcdef0123456789abcdef01234567"
ENDPOINT = "vega-football-db-postgres.cabcdefghijk.us-east-2.rds.amazonaws.com"
FRONT_URL = "https://abcdefghijklmnopqrstuvwxyz012345.lambda-url.us-east-2.on.aws/"
NEON = {
    "/vega/v2/neon-auth-url": "https://ep-steep-boat-bekuqo4w.neonauth.c-9.us-east-2.aws.neon.tech/neondb/auth",
    "/vega/v2/neon-project-id": "sweet-queen-11955006",
    "/vega/v2/neon-branch-id": "br-mute-bonus-be23014e",
    "/vega/v2/site-origins": "https://vegasport.vercel.app",
}
SWITCH = "/vega/v2/account-deploy"
TEMPLATE = (ROOT / "infra/aws/account.yaml").read_text()
EVIDENCE = Path(os.environ.get("VEGA_ACCOUNT_DEPLOY_EVIDENCE") or Path(tempfile.gettempdir()) / "vega-account-deploy" / time.strftime("%Y%m%dT%H%M%S"))

def base_state():
    """Production as it is before the account: the secrets of the base, the stacks deploy.sh reads."""
    secure = {f"/vega/v2/password-{r}": f"pw{r}" * 6 for r in ("collect", "calc", "read")}
    secure.update({f"/vega/v2/{r}-database-url": f"postgresql://vega_v2_{r}:pw{r}@{ENDPOINT}:5432/vega_v2" for r in ("collect", "calc", "read")})
    secure.update({"/vega/v2/pitchapi-key": "pitch-key", "/vega/v2/ops-key": "o" * 64, "/vega/v2/edge-key": "e" * 64})
    stack = lambda outputs=None, parameters=None: {"status": "UPDATE_COMPLETE", "outputs": outputs or {}, "parameters": parameters or {}}  # noqa: E731
    keys = deploy_fakes.template_keys(ROOT / "infra/aws/worker.yaml")
    worker = {k: "" for k in keys}
    worker.update(ImageTag="ab" * 20, DesiredCount="1", BackfillDesiredCount="0")
    return {
        "account": ACCOUNT,
        "region": "us-east-2",
        "front_url": FRONT_URL,
        "python": sys.executable,
        "images_dir": str(Path(tempfile.gettempdir()) / "vega-account-deploy-images"),
        "params": {k: {"Type": "SecureString", "Value": v} for k, v in secure.items()},
        "ecr": {"repository": True, "images": []},
        "s3": {"buckets": {RELEASES: {}, STATE_BUCKET: {}}},
        "migrate": {"default": 0},
        # The worker stack's migrate task definition (its output MigrationTaskDefinition), by revision.
        "taskdefs": {f"arn:aws:ecs:us-east-2:{ACCOUNT}:task-definition/vega-v2-migrate:1": "ab" * 20},
        "faults": {},
        "stacks": {
            "vega-v2-deploy-roles": stack({"DeployRoleArn": f"arn:aws:iam::{ACCOUNT}:role/vega-v2-deploy", "DeployGrants": "2"}),
            "vega-v2-database": stack({"DatabaseEndpoint": ENDPOINT, "WorkerSecurityGroup": "sg-0worker", "ApiSecurityGroup": "sg-0api"},
                                      {"InstanceClass": "db.t4g.medium"}),
            "vega-v2-worker": {**stack({"MigrationTaskDefinition": f"arn:aws:ecs:us-east-2:{ACCOUNT}:task-definition/vega-v2-migrate:1"}, worker),
                               "keys": keys, "template_sha": "0" * 64},
            "vega-v2-live": stack(),
            "vega-v2-waf": stack({"WebAclArn": f"arn:aws:wafv2:us-east-1:{ACCOUNT}:global/webacl/vega-v2-api/abc"}),
            "vega-v2-api": stack({"ApiOrigin": "https://d111111abcdef8.cloudfront.net", "DistributionId": "E2NNDNWK491L8W"}),
            "vega-v2-alerts": stack(),
            "vega-v2-alerts-edge": stack(),
        },
    }


def roles_updated(state):
    state["stacks"]["vega-v2-deploy-roles"]["outputs"]["AccountGrants"] = "2"
    return state


def prepared(state, switch="on"):
    """Everything the owner does by hand (DEPLOYMENT.md, section 3): the roles, the Neon values, then the switch."""
    roles_updated(state)
    for name, value in NEON.items():
        state["params"][name] = {"Type": "String", "Value": value}
    state["params"][SWITCH] = {"Type": "String", "Value": switch}
    return state


def pattern(name):
    """A parameter's AllowedPattern in account.yaml (CloudFormation matches the whole value)."""
    block = re.search(rf"\n  {name}:(.*?)(?=\n  \w+:|\nResources:)", TEMPLATE, re.S).group(0)
    found = re.search(r"AllowedPattern: '([^']*)'", block)
    return found.group(1) if found else None


class Run:
    def __init__(self, done, calls, state):
        self.code, self.out, self.err, self.calls, self.state = done.returncode, done.stdout, done.stderr, calls, state
        self.log = done.stdout + done.stderr

    def aws(self, service, op):
        return [c["argv"] for c in self.calls if c["tool"] == "aws" and c["argv"][:2] == [service, op]]

    def writes(self):
        """What changes something: a stack deployed, a parameter written, an upload, a task, a package built."""
        out = []
        for c in self.calls:
            a = c["argv"]
            if c["tool"] not in ("aws", "docker", "python3", "node", "npm"):
                continue  # the stand-ins' own records (what a task did, a status read, a wait, a state written), gh's reads
            if c["tool"] == "python3" and a[:1] in (["infra/aws/image_identity.py"], ["infra/aws/deploy_state.py"], ["infra/aws/run_lock.py"], ["infra/aws/deploy_components.py"]):
                continue  # the Deploy's own computations and its local lock: they change nothing (the state's writes are aws s3api calls)
            if c["tool"] == "docker":
                if (a[:1] == ["build"] or a[:2] == ["buildx", "build"]) and "--target" not in a:
                    out.append(("docker build", a[a.index("-t") + 1].rsplit(":", 1)[0]))
                elif a[:1] == ["push"]:
                    out.append(("docker push", a[1].rsplit(":", 1)[0]))
                continue
            if c["tool"] == "node" and a[:1] == ["infra/aws/verify-deploy.mjs"]:
                # GH202: the task definitions' revisions are the stand-in's; checked in test_GH202_e.
                out.append(("node", re.sub(r"@arn:aws:ecs:[^,\s]+", "@<task definition>", " ".join(a))))
                continue
            if c["tool"] != "aws":
                out.append((c["tool"], " ".join(a)))
            elif a[:2] == ["cloudformation", "update-stack"]:
                stack = a[a.index("--stack-name") + 1]
                keys = [pair.split(",")[0].split("=", 1)[1] for pair in a[a.index("--parameters") + 1:] if "ParameterValue=" in pair]
                out.append(("update-stack", stack, *keys))
            elif a[:2] == ["cloudformation", "deploy"]:
                stack = a[a.index("--stack-name") + 1]
                keys = []
                if "--parameter-overrides" in a:
                    for pair in a[a.index("--parameter-overrides") + 1:]:
                        if pair.startswith("--"):
                            break
                        keys.append(pair if pair.startswith("Account=") else pair.split("=", 1)[0])
                out.append(("deploy", stack, *keys))
            elif a[:2] == ["ssm", "put-parameter"]:
                out.append(("ssm put-parameter", a[a.index("--name") + 1]))
            elif a[:2] == ["s3", "cp"]:
                out.append(("s3 cp", a[-1]))
            elif a[:2] == ["ecs", "run-task"]:
                online = ["--online"] if "--overrides" in a and "--online" in a[a.index("--overrides") + 1] else []
                # By its family: the task definition is the worker stack's exact revision (GH157.3), checked in test_deploy_flow.py.
                family = a[a.index("--task-definition") + 1].rsplit("/", 1)[-1].split(":")[0]
                out.append(("ecs run-task", family, *online))
        return out

    def overrides(self, stack):
        found = [a for a in self.aws("cloudformation", "deploy") if a[a.index("--stack-name") + 1] == stack]
        assert len(found) == 1, f"{stack}: deployed {len(found)} times"
        a = found[0]
        out = {}
        for pair in a[a.index("--parameter-overrides") + 1:]:
            if pair.startswith("--"):
                break
            k, _, v = pair.partition("=")
            out[k] = v
        return out, a


# What a Deploy does while the account is off, from production as it is (no Deploy state, the worker stack's template not
# known: FAILURE_MODES_OPTIMISATIONS.md GH157, GH340): the image built and pushed before anything stops; counts saved,
# then merged stop + candidate template/image at 0, migrations, services started; Wave 1 (live || api-pkg + waf),
# read API, Wave 2 (edge-logs || alerts || alerts-edge), then verification probes.
WORKER = ("ImageTag", "TaskImageTag", "DesiredCount", "BackfillDesiredCount", "ArchiveSourcesBucket", "OddsApiKeyParameter", "YoutubeApiKeyParameter", "VkApiTokenParameter", "ChinaHighlightsApiKeyParameter", "ChinaHighlightsApiBaseParameter", "SecretsRevision",
          "TemplateDigest")
LIVE_BRANCH = [
    ("python3", "infra/aws/package_api.py <tmp>/live-package live"),
    ("s3 cp", f"s3://{RELEASES}/releases/v2-live/{hashlib.sha256(b'live').hexdigest()}.zip"),
    ("deploy", "vega-v2-live", "ImageTag", "ReleaseKey", "ApiKeyExpires", "LiveProvider", "LiveExposure",
     "LivePollInterval", "LiveMaxRpm", "LiveDailyBudget", "LiveQuotaReserve", "LiveStream", "LiveRolloverAt"),
]
API_WAF_BRANCH = [
    ("npm", "ci --prefix backend/api"),
    ("python3", "infra/aws/package_api.py <tmp>/api-package"),
    ("s3 cp", f"s3://{RELEASES}/releases/v2-api/{hashlib.sha256(b'api').hexdigest()}.zip"),
    ("deploy", "vega-v2-waf", "SiteKey"),
]
API_DEPLOY = ("deploy", "vega-v2-api", "ReleaseKey", "ReadDatabaseUrl", "OpsKey", "MediaBaseUrl", "ReservedConcurrency", "WebAclArn")
WAVE2_BRANCHES = [
    [("deploy", "vega-v2-edge-logs", "DistributionId")],
    [("deploy", "vega-v2-alerts", "AlertEmail", "AlertEmail2", "WatchWorker", "WatchBackfill", "WatchLive")],
    [("deploy", "vega-v2-alerts-edge", "AlertEmail", "AlertEmail2", "DistributionId", "ApiDomain")],
]
PROBES = [
    # GH202: the deployment as served (the release /api/health names, the services), before step 12.
    ("node", f"infra/aws/verify-deploy.mjs https://d111111abcdef8.cloudfront.net --release {hashlib.sha256(b'api').hexdigest()} "
             "--services vega-v2-worker=1@<task definition>,vega-v2-backfill=0@<task definition>"),
    ("node", f"infra/aws/smoke-public-reads.mjs --release {hashlib.sha256(b'api').hexdigest()}"),
    # FAILURE_MODES_OPTIMISATIONS.md, GH220-s: the check of the home's personal read, through the distribution, last.
    ("node", "infra/aws/smoke-favourites.mjs https://d111111abcdef8.cloudfront.net"),
]
# Structured stages: sequential list of either a single write item or ("wave", [branch1, branch2, ...]).
TODAY = [
    ("deploy", "vega-v2-database"),
    ("docker build", f"{ACCOUNT}.dkr.ecr.us-east-2.amazonaws.com/vega-v2-worker"),
    ("docker push", f"{ACCOUNT}.dkr.ecr.us-east-2.amazonaws.com/vega-v2-worker"),
    ("deploy", "vega-v2-worker", *WORKER),
    ("ecs run-task", "vega-v2-migrate"),
    ("deploy", "vega-v2-worker", *WORKER),
    ("wave", [LIVE_BRANCH, API_WAF_BRANCH]),
    API_DEPLOY,
    ("wave", WAVE2_BRANCHES),
    ("wave", [[p] for p in PROBES]),
]
# A second Deploy of the same commit (GH340): Step 4 skipped (sql_sha and secrets unchanged), existing release ZIPs
# skipped via s3api head-object, no build, no stop.
TODAY_AGAIN = [
    ("deploy", "vega-v2-database"),
    ("deploy", "vega-v2-worker", *WORKER),
    ("wave", [
        [w for w in LIVE_BRANCH if w[0] != "s3 cp"],
        [w for w in API_WAF_BRANCH if w[0] != "s3 cp"],
    ]),
    API_DEPLOY,
    ("wave", WAVE2_BRANCHES),
    ("wave", [[p] for p in PROBES]),
]


def assert_stages(test, writes, stages, msg=None):
    """Verify `writes` matches sequential `stages`, allowing interleaving across branches inside each ('wave', [...])."""
    pos = 0
    for stage in stages:
        if isinstance(stage, tuple) and stage[0] == "wave":
            branches = stage[1]
            expected = [w for b in branches for w in b]
            chunk = writes[pos:pos + len(expected)]
            test.assertEqual(Counter(chunk), Counter(expected), msg or f"wave mismatch: {chunk!r} vs {expected!r}")
            for branch in branches:
                idx = -1
                for item in branch:
                    idx = chunk.index(item, idx + 1)
            pos += len(expected)
        else:
            test.assertLess(pos, len(writes), msg or f"missing write {stage!r}")
            test.assertEqual(writes[pos], stage, msg)
            pos += 1
    test.assertEqual(pos, len(writes), msg or f"unexpected trailing writes: {writes[pos:]!r}")

@unittest.skipUnless(shutil.which("bash") and shutil.which("openssl"), "requires bash and openssl")
class AccountDeployTest(unittest.TestCase):
    def deploy(self, state, actions=False, script=ROOT / "infra/aws/deploy.sh", extra=None):
        tmp = Path(tempfile.mkdtemp(prefix="vega-account-deploy-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        bin_dir = deploy_fakes.install(tmp / "bin")
        state = {**state, "images_dir": str(tmp / "images")}
        (tmp / "state.json").write_text(json.dumps(state))
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp), "FAKE_STATE": str(tmp / "state.json"), "FAKE_LOG": str(tmp / "calls.log"),
               "FAKE_PYTHON_REAL": sys.executable, "VEGA_V2_DEPLOY_EXPORT": "1", "IMAGE_TAG": TAG, "RUNNER_TEMP": str(tmp / "runner"),
               "CFN_ROLE": f"arn:aws:iam::{ACCOUNT}:role/vega-v2-cloudformation", "WORKER_DESIRED_COUNT": "1"}
        if actions:
            env["GITHUB_ACTIONS"] = "true"
        env.update(extra or {})
        done = subprocess.run(["bash", str(script)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        log = (tmp / "calls.log").read_text() if (tmp / "calls.log").exists() else ""
        calls = [json.loads(line) for line in log.splitlines()]
        for c in calls:
            c["argv"] = [a.replace(str(tmp / "runner"), "<tmp>") for a in c["argv"]]
        after = json.loads((tmp / "state.json").read_text())
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        runs = sorted(EVIDENCE.glob(f"{self.id()}.*.json"))
        (EVIDENCE / f"{self.id()}.{len(runs)}.json").write_text(json.dumps({
            "test": self.id(), "command": f"bash {script} (cwd {ROOT})", "env": {k: v for k, v in env.items() if k != "PATH"},
            "state_given": state, "exit_code": done.returncode, "stdout": done.stdout, "stderr": done.stderr, "calls": calls,
            "state_after": after}, indent=1))
        return Run(done, calls, after)

    def assert_today(self, run, line, today=TODAY):
        self.assertEqual(run.code, 0, run.log)
        assert_stages(self, run.writes(), today)
        self.assertTrue(run.out.rstrip().endswith("done"), run.out)
        account_lines = [entry for entry in run.out.splitlines() if entry.startswith("account")]
        self.assertEqual(account_lines, [line])
        self.assertEqual(run.aws("ssm", "put-parameter"), [])

    def assert_refused(self, run, *needles):
        """The preflight refused: nothing was written, the log names what is wrong and how to deploy without the account."""
        self.assertNotEqual(run.code, 0, run.log)
        self.assertEqual(run.writes(), [])
        for needle in needles:
            self.assertIn(needle, run.log)
        self.assertIn(f"set {SWITCH} to off", run.log)

    # --- the switch is not on: today's Deploy -------------------------------------------------------------------------

    def test_w1_nothing_prepared_deploys_as_today_and_says_so(self):
        run = self.deploy(base_state())
        self.assert_today(run, f"account: off (no SSM parameter {SWITCH}): the account API is not deployed (backend/account/DEPLOYMENT.md, section 3)")

    def test_w3_another_value_of_the_switch_is_refused(self):
        for value in ("On", "true", "on "):
            with self.subTest(value=value):
                run = self.deploy(prepared(base_state(), switch=value))
                self.assert_refused(run, SWITCH, "on or off")

    # --- the switch is on, a prerequisite is missing: refused before anything changes ---------------------------------

    def test_w4_the_roles_not_updated_are_refused(self):
        for grants in (None, "1"):  # never updated; updated on 24 Nov with the grants that lack W14's
            with self.subTest(grants=grants):
                state = prepared(base_state())
                outputs = state["stacks"]["vega-v2-deploy-roles"]["outputs"]
                if grants is None:
                    del outputs["AccountGrants"]
                else:
                    outputs["AccountGrants"] = grants
                self.assert_refused(self.deploy(state), "vega-v2-deploy-roles", "AccountGrants is not 2", "DEPLOYMENT.md")

    def test_w5_every_missing_or_malformed_value_is_named_in_one_run(self):
        state = prepared(base_state())
        for name in NEON:
            del state["params"][name]
        run = self.deploy(state)
        self.assert_refused(run, *NEON)
        bad = {"/vega/v2/neon-auth-url": "http://ep-steep-boat.neon.tech/neondb/auth", "/vega/v2/site-origins": "https://vegasport.vercel.app/",
               "/vega/v2/neon-project-id": "sweet queen", "/vega/v2/neon-branch-id": "br-" + "x" * 70}
        state = prepared(base_state())
        for name, value in bad.items():
            state["params"][name]["Value"] = value
        self.assert_refused(self.deploy(state), *bad)
        # The same values are refused by account.yaml's own patterns: the preflight checks what CloudFormation would.
        names = {"/vega/v2/neon-auth-url": "NeonAuthUrl", "/vega/v2/site-origins": "SiteOrigins",
                 "/vega/v2/neon-project-id": "NeonProjectId", "/vega/v2/neon-branch-id": "NeonBranchId"}
        for name, value in bad.items():
            self.assertIsNone(re.fullmatch(pattern(names[name]), value), name)
            self.assertIsNotNone(re.fullmatch(pattern(names[name]), NEON[name]), name)
        # A SecureString where a String is expected reads as ciphertext: refused, named.
        state = prepared(base_state())
        state["params"]["/vega/v2/site-origins"]["Type"] = "SecureString"
        self.assert_refused(self.deploy(state), "/vega/v2/site-origins")

    def test_w6_a_malformed_neon_api_key_is_refused(self):
        for value in ("napi key with spaces", "short"):
            with self.subTest(value=value):
                state = prepared(base_state())
                state["params"]["/vega/v2/neon-api-key"] = {"Type": "SecureString", "Value": value}
                run = self.deploy(state)
                self.assert_refused(run, "/vega/v2/neon-api-key")
                self.assertNotIn(value, run.log)

    def test_w7_a_malformed_generated_secret_is_refused(self):
        cases = {"/vega/v2/account-database-url": f"postgresql://vega_v2_account:pw@{ENDPOINT}:5432/vega_v2?sslmode=require",
                 "/vega/v2/pass-key/k1": "A" * 42}
        for name, value in cases.items():
            with self.subTest(name=name):
                state = prepared(base_state())
                state["params"][name] = {"Type": "SecureString", "Value": value}
                run = self.deploy(state)
                self.assert_refused(run, name)
                self.assertNotIn(value, run.log)

    def test_w8_an_account_stack_that_cannot_be_updated_is_refused(self):
        for status in ("ROLLBACK_COMPLETE", "UPDATE_ROLLBACK_FAILED", "UPDATE_IN_PROGRESS", "DELETE_FAILED"):
            with self.subTest(status=status):
                state = prepared(base_state())
                state["stacks"]["vega-v2-account"] = {"status": status, "outputs": {}, "parameters": {}}
                self.assert_refused(self.deploy(state), "vega-v2-account", status)

    # --- everything prepared ---------------------------------------------------------------------------------------------

    def test_w7_w10_w11_everything_prepared_deploys_the_account_in_order(self):
        run = self.deploy(prepared(base_state()))
        self.assertEqual(run.code, 0, run.log)
        self.assertTrue(run.out.rstrip().endswith("done"), run.out)
        writes = run.writes()
        params = run.state["params"]
        # W7: the generated secrets, created by step 2 through files (no value on a command line).
        for name in ("/vega/v2/password-account", "/vega/v2/account-database-url", "/vega/v2/pass-key/k1"):
            self.assertIn(("ssm put-parameter", name), writes)
            self.assertEqual(params[name]["Type"], "SecureString")
        for a in run.aws("ssm", "put-parameter"):
            self.assertTrue(a[a.index("--value") + 1].startswith("file://"), a)
        password = params["/vega/v2/password-account"]["Value"]
        url = params["/vega/v2/account-database-url"]["Value"]
        key = params["/vega/v2/pass-key/k1"]["Value"]
        self.assertRegex(password, r"^[0-9a-f]{48}$")
        self.assertEqual(url, f"postgresql://vega_v2_account:{password}@{ENDPOINT}:5432/vega_v2")
        self.assertRegex(key, r"^[A-Za-z0-9_-]{43}$")
        # W11: Account=true for the shared templates that carry it, on both worker passes.
        account_on = [w for w in writes if "Account=true" in w]
        self.assertEqual([w[1] for w in account_on], ["vega-v2-database", "vega-v2-worker", "vega-v2-worker", "vega-v2-alerts"])
        # W10: the order.
        order = [w[1] if w[0] == "deploy" else w[0] + " " + w[1] for w in writes]
        index = order.index
        self.assertLess(index("vega-v2-database"), index("ssm put-parameter /vega/v2/password-account"))
        self.assertLess(index("ssm put-parameter /vega/v2/account-database-url"), index("vega-v2-worker"))
        self.assertLess(index("vega-v2-worker"), index("ecs run-task vega-v2-migrate"))
        # The account is the last stack; the read-only verification probes (11b, 11c, 12) run in parallel after it.
        self.assertEqual(order[-4], "vega-v2-account")
        self.assertIn("node infra/aws/smoke-favourites.mjs https://d111111abcdef8.cloudfront.net", order[-3:])
        for wave2_stack in ("vega-v2-edge-logs", "vega-v2-alerts", "vega-v2-alerts-edge"):
            self.assertLess(index(wave2_stack), index("vega-v2-account"))
        # The packages, built after `npm ci` of backend/account and uploaded under releases/v2-account/.
        front, store = (hashlib.sha256(k.encode()).hexdigest() for k in ("account-front", "account-store"))
        wave2_end = max(index(s) for s in ("vega-v2-edge-logs", "vega-v2-alerts", "vega-v2-alerts-edge"))
        tail = writes[wave2_end + 1:]
        assert_stages(self, tail, [
            ("npm", "ci --prefix backend/account"),
            ("python3", "infra/aws/package_api.py <tmp>/account-package account-front"),
            ("python3", "infra/aws/package_api.py <tmp>/account-package account-store"),
            ("s3 cp", f"s3://{RELEASES}/releases/v2-account/{front}.zip"),
            ("s3 cp", f"s3://{RELEASES}/releases/v2-account/{store}.zip"),
            ("deploy", "vega-v2-account", "FrontReleaseKey", "StoreReleaseKey", "AccountDatabaseUrl", "NeonAuthUrl", "SiteOrigins", "PassKeys",
             "PassKeyCurrent", "NeonApiKey", "NeonProjectId", "NeonBranchId"),
            # GH202, GH257, GH220-s: read-only verification probes run in parallel after the last stack (DEP-W2-3).
            ("wave", [[p] for p in PROBES]),
        ])
        given, argv = run.overrides("vega-v2-account")
        self.assertEqual(argv[argv.index("--capabilities") + 1], "CAPABILITY_IAM")
        self.assertEqual(argv[argv.index("--template-file") + 1], "infra/aws/account.yaml")
        self.assertEqual(given, {
            "FrontReleaseKey": f"releases/v2-account/{front}.zip", "StoreReleaseKey": f"releases/v2-account/{store}.zip",
            "AccountDatabaseUrl": url, "NeonAuthUrl": NEON["/vega/v2/neon-auth-url"], "SiteOrigins": NEON["/vega/v2/site-origins"],
            "PassKeys": f"k1:{key}", "PassKeyCurrent": "k1", "NeonApiKey": "", "NeonProjectId": NEON["/vega/v2/neon-project-id"],
            "NeonBranchId": NEON["/vega/v2/neon-branch-id"]})
        # What is passed is what account.yaml accepts.
        for name, value in given.items():
            if pattern(name) and value:
                self.assertIsNotNone(re.fullmatch(pattern(name), value), name)
        # W6: no Neon key, said once; W12: no secret in the log.
        self.assertIn("account: no SSM parameter /vega/v2/neon-api-key: DELETE /account answers 503 DELETION_UNAVAILABLE", run.out)
        for secret in (password, url, key):
            self.assertNotIn(secret, run.log)
        self.assertIn(f"account API: {FRONT_URL}", run.out)
        # A second Deploy: nothing generated again, the same stack parameters.
        again = self.deploy(run.state)
        self.assertEqual(again.code, 0, again.log)
        self.assertEqual(again.aws("ssm", "put-parameter"), [])
        self.assertEqual(again.overrides("vega-v2-account")[0], given)

    def test_w12_the_workflow_masks_every_secret_before_it_is_used(self):
        state = prepared(base_state())
        neon_key = "napi_" + "k" * 60
        state["params"]["/vega/v2/neon-api-key"] = {"Type": "SecureString", "Value": neon_key}
        run = self.deploy(state, actions=True)
        self.assertEqual(run.code, 0, run.log)
        params = run.state["params"]
        secrets = [params["/vega/v2/account-database-url"]["Value"], params["/vega/v2/pass-key/k1"]["Value"], neon_key]
        lines = run.out.splitlines()
        for secret in secrets:
            masks = [i for i, line in enumerate(lines) if line == f"::add-mask::{secret}"]
            self.assertEqual(len(masks), 1, secret[:8])
            self.assertEqual([line for line in lines if secret in line], [f"::add-mask::{secret}"])
        self.assertEqual(run.overrides("vega-v2-account")[0]["NeonApiKey"], neon_key)
        self.assertNotIn("no SSM parameter /vega/v2/neon-api-key", run.out)

    # --- the check of the home's personal read after a Deploy (FAILURE_MODES_OPTIMISATIONS.md, GH220.3, GH220-s) -------

    # --- the deployment as served (FAILURE_MODES_OPTIMISATIONS.md, GH202-e) ----------------------------------------------

    def test_GH257_the_old_deploy_role_stops_before_any_change(self):
        state = base_state()
        state["stacks"]["vega-v2-deploy-roles"]["outputs"]["DeployGrants"] = "1"
        run = self.deploy(state)
        self.assertNotEqual(run.code, 0, run.log)
        self.assertEqual(run.writes(), [])
        self.assertIn("DeployGrants is not 2", run.log)

    def test_w10_a_failed_migration_stops_before_the_account_stack(self):
        state = prepared(base_state())
        state["migrate"] = {"default": 1}
        run = self.deploy(state)
        self.assertNotEqual(run.code, 0)
        self.assertNotIn("vega-v2-account", [w[1] for w in run.writes()])
        self.assertEqual(run.writes()[-1], ("ecs run-task", "vega-v2-migrate"))

    def test_w2_off_after_on_keeps_what_exists(self):
        first = self.deploy(prepared(base_state()))
        self.assertEqual(first.code, 0, first.log)
        state = first.state
        state["params"][SWITCH]["Value"] = "off"
        run = self.deploy(state)
        self.assert_today(run, f"account: off ({SWITCH} is off): the account API is not deployed (backend/account/DEPLOYMENT.md, section 3)", TODAY_AGAIN)
        # No Account override: each stack keeps its previous value (true), so nothing is removed.
        for stack in ("vega-v2-database", "vega-v2-worker", "vega-v2-alerts"):
            self.assertEqual(run.state["stacks"][stack]["parameters"].get("Account"), "true", stack)

    def test_GH340_sigterm_during_wave1_stops_subshells_before_releasing_lock(self):
        """DEP-6 / Codex P2: SIGTERM while waiting for Wave 1 must terminate and drain background subshells
        BEFORE on_exit releases the Deploy state lock so no orphaned subshell submits CFN updates afterwards."""
        import time
        tmp = Path(tempfile.mkdtemp(prefix="vega-wave-sigterm-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        bin_dir = deploy_fakes.install(tmp / "bin")
        marker = tmp / "wave1_npm_started"
        orig_npm = bin_dir / "npm"
        real_bin = tmp / "real_bin"
        real_bin.mkdir()
        real_fake_npm = real_bin / "npm"
        orig_npm.rename(real_fake_npm)
        orig_npm.write_text(
            "#!/usr/bin/env bash\n"
            f'touch "{marker}"\n'
            "sleep 1.5\n"
            f'exec "{real_fake_npm}" "$@"\n'
        )
        orig_npm.chmod(0o755)
        state = {**base_state(), "images_dir": str(tmp / "images")}
        (tmp / "state.json").write_text(json.dumps(state))
        env = {
            "PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp),
            "FAKE_STATE": str(tmp / "state.json"), "FAKE_LOG": str(tmp / "calls.log"),
            "FAKE_PYTHON_REAL": sys.executable, "VEGA_V2_DEPLOY_EXPORT": "1",
            "IMAGE_TAG": TAG, "RUNNER_TEMP": str(tmp / "runner"),
            "CFN_ROLE": f"arn:aws:iam::{ACCOUNT}:role/vega-v2-cloudformation",
            "WORKER_DESIRED_COUNT": "1",
        }
        proc = subprocess.Popen(
            ["bash", str(ROOT / "infra/aws/deploy.sh")],
            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline and not marker.exists():
                self.assertIsNone(proc.poll(), "deploy.sh exited before reaching Wave 1")
                time.sleep(0.05)
            self.assertTrue(marker.exists(), "Wave 1 npm never started")
            proc.terminate()
            out, err = proc.communicate(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        self.assertNotEqual(proc.returncode, 0)
        # Wait past the 1.5s npm sleep so any orphaned Wave 1 subshell would proceed to package/WAF deploy.
        time.sleep(2.0)
        calls = [json.loads(line) for line in (tmp / "calls.log").read_text().splitlines() if line.strip()]
        release_idx = max(
            (i for i, c in enumerate(calls) if c["tool"] == "s3-body" and json.loads(c["body"]).get("owner") is None),
            default=-1,
        )
        self.assertGreaterEqual(release_idx, 0, f"deploy state lock was never released:\n{out}\n{err}")
        post_release_writes = [
            c for c in calls[release_idx + 1:]
            if c["tool"] in ("aws", "python3", "npm")
            and not (c["tool"] == "aws" and c["argv"][:2] == ["s3api", "put-object"])
        ]
        self.assertEqual(post_release_writes, [], f"orphaned Wave 1 subshell ran after lock release: {post_release_writes}")

    def test_GH203_prebuilt_account_packages_reuse_and_partial_corrupt_fallback(self):
        """D10-1 & D10-7: Step 11 reuses verified prebuilt account-front/account-store ZIPs (skipping npm ci
        --prefix backend/account and package_api.py build) and falls back to building BOTH locally if either is tampered."""
        import zipfile
        tmp_pkg = Path(tempfile.mkdtemp(prefix="vega-account-prebuilt-"))
        self.addCleanup(shutil.rmtree, tmp_pkg, True)

        def build_bundle(root, tamper_store=False):
            pkgs = {}
            for kind, extra_files in (("api", ("rds-ca.pem",)), ("live", ()), ("account-front", ()), ("account-store", ("rds-ca.pem",))):
                folder = root / kind
                folder.mkdir(parents=True, exist_ok=True)
                zpath = folder / "tmp.zip"
                with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as z:
                    z.writestr("index.mjs", f"export async function handler() {{ return {{ statusCode: 404, ok: false, code: 'NOT_CONFIGURED' }}; }}\n// {kind}\n")
                    for f in extra_files:
                        z.writestr(f, "CERT\n")
                raw = zpath.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                final = folder / f"{digest}.zip"
                zpath.replace(final)
                pkgs[kind] = {"filename": final.name, "path": f"{kind}/{final.name}", "sha256": digest, "size": len(raw)}
            (root / "manifest.json").write_text(json.dumps({"schema": 1, "commit": TAG, "packages": pkgs}, indent=2))
            if tamper_store:
                p = root / pkgs["account-store"]["path"]
                p.write_bytes(p.read_bytes() + b"CORRUPT")
            return pkgs

        # 1. All 4 valid -> skips BOTH backend/api and backend/account npm ci + package_api builds!
        ok_dir = tmp_pkg / "ok"
        pkgs = build_bundle(ok_dir, tamper_store=False)
        run = self.deploy(prepared(base_state()), extra={"PREBUILT_PACKAGES_DIR": str(ok_dir)})
        self.assertEqual(run.code, 0, run.log)
        self.assertTrue(run.out.rstrip().endswith("done"), run.out)
        self.assertEqual([c for c in run.calls if c["tool"] == "npm"], [], "valid prebuilt bundle must skip all npm ci")
        given, _ = run.overrides("vega-v2-account")
        self.assertEqual(given["FrontReleaseKey"], f"releases/v2-account/{pkgs['account-front']['filename']}")
        self.assertEqual(given["StoreReleaseKey"], f"releases/v2-account/{pkgs['account-store']['filename']}")

        # 2. account-store tampered (D10-7) -> falls back to building BOTH account-front and account-store locally!
        bad_dir = tmp_pkg / "partial-corrupt"
        build_bundle(bad_dir, tamper_store=True)
        fb = self.deploy(prepared(base_state()), extra={"PREBUILT_PACKAGES_DIR": str(bad_dir)})
        self.assertEqual(fb.code, 0, fb.log)
        self.assertTrue(fb.out.rstrip().endswith("done"), fb.out)
        npm_calls = [c["argv"] for c in fb.calls if c["tool"] == "npm"]
        self.assertEqual(npm_calls, [["ci", "--prefix", "backend/account"]], "partial account corruption must rebuild account locally while api/live stay reused")
        front_fb, store_fb = (hashlib.sha256(k.encode()).hexdigest() for k in ("account-front", "account-store"))
        given_fb, _ = fb.overrides("vega-v2-account")
        self.assertEqual(given_fb["FrontReleaseKey"], f"releases/v2-account/{front_fb}.zip")
        self.assertEqual(given_fb["StoreReleaseKey"], f"releases/v2-account/{store_fb}.zip")


if __name__ == "__main__":
    unittest.main()
