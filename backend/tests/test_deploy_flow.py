"""A Deploy end to end: the image before anything stops, migrations while collecting, the image named by its inputs,
the Deploy's own state (FAILURE_MODES_OPTIMISATIONS.md GH157/158, written before these tests).

The real infra/aws/deploy.sh, entered as the Deploy workflow enters it (no export variable: it exports the commit with
`git archive` and runs itself there), on a temporary git repository holding this tree; the real image_identity.py
(BuildKit's context, real Docker) and deploy_state.py; stateful stand-ins of aws and docker (deploy_fakes.py: stacks,
services, ECR, ECS tasks, SSM versions, S3 conditional writes); the migrate task runs the real `python -m vega.migrate`
of the image's own tree on a disposable PostgreSQL 18 (VEGA_V2_DEPLOY_FLOW_TEST_DSN), cloned for each test from a base
migrated with production's tree (e4014803). Evidence: one JSON per Deploy run (the state before and after, the
environment without PATH, the log, every call) in VEGA_DEPLOY_FLOW_EVIDENCE, else <tmp>/vega-deploy-flow/<time>/.
Rerun: PYTHONPATH=backend:backend/tests python3 -m unittest -v test_deploy_flow (DOCKER_CONTEXT=colima on the Mac).
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import urlsplit, urlunsplit

import deploy_fakes
from deploy_repo import ROOT, SOURCE, Repo, git, machine_host
from prerequisites import required

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None

ACCOUNT = "361769570630"
RELEASES = f"vega-v2-releases-{ACCOUNT}-us-east-2"
PRODUCTION = "e4014803"
ENDPOINT = "vega-football-db-postgres.cabcdefghijk.us-east-2.rds.amazonaws.com"
DSN = os.environ.get("VEGA_V2_DEPLOY_FLOW_TEST_DSN")
DOCKER = shutil.which("docker")
EVIDENCE = Path(os.environ.get("VEGA_DEPLOY_FLOW_EVIDENCE") or Path(tempfile.gettempdir()) / "vega-deploy-flow" / time.strftime("%Y%m%dT%H%M%S"))
# The Deploy's state: one object in the roles stack's bucket, before any other creation (GH157.3).
STATE_BUCKET = f"vega-v2-deploy-state-{ACCOUNT}-us-east-2"
STATE_KEY = "state.json"
# This machine in a workstation run's name, and its short host name alone (another machine's, when this one has an
# identity of its own).
SHORT, HOST = machine_host()


def local(dsn):
    target = urlsplit(dsn or "")
    return target.hostname in ("127.0.0.1", "localhost", "::1") and (
        target.path == "/vega_v2_deploy_flow_test"
        or target.path.startswith("/vega_v2_ta_")
        or target.path.startswith("/vega_v2_td_")
    )


def db_prefix():
    name = urlsplit(DSN or "").path.lstrip("/")
    return "vega_v2_deploy_flow" if name == "vega_v2_deploy_flow_test" else name


def sibling(name):
    return urlunsplit(urlsplit(DSN)._replace(path="/" + name))


def redacted(value):
    """What the evidence keeps of a run: the local base's password is never written (a DSN keeps its other parts)."""
    password = urlsplit(DSN or "").password
    text = json.dumps(value, indent=1, default=str)
    return text.replace(password, "<redacted>") if password else text


def docker_ready():
    return bool(DOCKER) and subprocess.run([DOCKER, "info"], capture_output=True, timeout=60).returncode == 0


READY = psycopg is not None and local(DSN) and docker_ready()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Run:
    def __init__(self, done, calls, state):
        self.code, self.out, self.err, self.calls, self.state = done.returncode, done.stdout, done.stderr, calls, state
        self.log = done.stdout + done.stderr

    def aws(self, service, op):
        return [c["argv"] for c in self.calls if c["tool"] == "aws" and c["argv"][:2] == [service, op]]

    def tasks(self):
        """The migrate tasks the run started: (command, exit)."""
        return [(c["argv"][2:], c.get("exit")) for c in self.calls if c["tool"] == "ecs-task" and c["argv"][0] == "vega-v2-migrate"]

    def index(self, predicate):
        for i, c in enumerate(self.calls):
            if predicate(c):
                return i
        return None

    def worker_changes(self):
        """Every call that changed the worker stack: (index, kind, the parameters it gave)."""
        out = []
        for i, c in enumerate(self.calls):
            a = c["argv"]
            if c["tool"] != "aws" or "--stack-name" not in a or a[a.index("--stack-name") + 1] != "vega-v2-worker":
                continue
            if a[:2] == ["cloudformation", "deploy"]:
                given = {}
                for pair in a[a.index("--parameter-overrides") + 1:]:
                    if pair.startswith("--"):
                        break
                    k, _, v = pair.partition("=")
                    given[k] = v
                out.append((i, "deploy", given))
            elif a[:2] == ["cloudformation", "update-stack"]:
                given = {}
                for pair in a[a.index("--parameters") + 1:]:
                    if pair.startswith("--"):
                        break
                    fields = dict(item.split("=", 1) for item in pair.split(","))
                    if "ParameterValue" in fields:
                        given[fields["ParameterKey"]] = fields["ParameterValue"]
                out.append((i, "update-stack", given))
        return out

    def docker(self, sub):
        return [c for c in self.calls if c["tool"] == "docker" and c["argv"][:1] == [sub]]

    def built(self):
        return [c for c in self.docker("build") if "--target" not in c["argv"]]

    def identity(self):
        m = re.search(r"worker image ([a-f0-9]{64})", self.out)
        return m.group(1) if m else None

    def deploy_state(self):
        obj = self.state["s3"]["buckets"].get(STATE_BUCKET, {}).get(STATE_KEY)
        return json.loads(obj["body"]) if obj else None


@required(READY, "docker with a running daemon, psycopg and VEGA_V2_DEPLOY_FLOW_TEST_DSN (a local vega_v2_deploy_flow_test base)")
class DeployFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="vega-deploy-flow-"))
        cls.bin = deploy_fakes.install(cls.tmp / "bin")
        with psycopg.connect(DSN, autocommit=True) as c:
            cls.logins_before = {r for (r,) in c.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE 'vega\\_v2\\_%'").fetchall()}
        # Production's tree (the image in service) and its base: every migration of e4014803 applied.
        cls.production = cls.tmp / "production"
        cls.production.mkdir()
        archive = subprocess.run(["git", "archive", "--format=tar", PRODUCTION, "backend", "infra", "dashboard"], cwd=ROOT, capture_output=True, check=True).stdout
        subprocess.run(["tar", "-xf", "-", "-C", str(cls.production)], input=archive, check=True)
        cls.production_tag = subprocess.run(["git", "rev-parse", PRODUCTION], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        cls.passwords = {f"/vega/v2/password-{r}": f"{r}PW" + "x" * 30 for r in ("collect", "calc", "read")}
        cls.prefix = db_prefix()
        cls.prod_db = f"{cls.prefix}_prod"
        cls.recreate(cls.prod_db)
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(cls.production / "backend"), "V2_MIGRATION_DATABASE_URL": sibling(cls.prod_db),
               **{f"V2_{k.rsplit('-', 1)[1].upper()}_PASSWORD": v for k, v in cls.passwords.items()}}
        done = subprocess.run([sys.executable, "-m", "vega.migrate"], cwd=cls.production / "backend", env=env, capture_output=True, text=True, timeout=600)
        assert done.returncode == 0, done.stderr
        cls.scenarios = 0

    @classmethod
    def tearDownClass(cls):
        esc = cls.prefix.replace("_", "\\_")
        with psycopg.connect(sibling("postgres"), autocommit=True) as c:
            for (name,) in c.execute(
                "SELECT datname FROM pg_database WHERE datname LIKE %s OR datname = %s",
                (f"{esc}\\_s%", cls.prod_db),
            ).fetchall():
                c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            for login in sorted({"vega_v2_collect", "vega_v2_calc", "vega_v2_read"} - cls.logins_before):
                c.execute(f'DROP ROLE IF EXISTS "{login}"')
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def recreate(name, template=None):
        with psycopg.connect(sibling("postgres"), autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            c.execute(f'CREATE DATABASE "{name}"' + (f' TEMPLATE "{template}"' if template else ""))

    # --- the world before a Deploy --------------------------------------------------------------------------------

    def setUp(self):
        type(self).scenarios += 1
        self.db_name = f"{type(self).prefix}_s{self.scenarios:02d}"
        self.recreate(self.db_name, type(self).prod_db)
        self.repo = Repo(self.tmp / f"repo-{self.scenarios:02d}")

    def db(self):
        return psycopg.connect(sibling(self.db_name), autocommit=True)

    def applied(self):
        with self.db() as c:
            return {v for (v,) in c.execute("SELECT version FROM ops.schema_migrations").fetchall()}

    def production_state(self):
        """Production as it is before this change: the stacks deploy.sh reads, the worker on the image of e4014803, the
        template of e4014803 (no TemplateDigest), both services running, no Deploy state yet."""
        params = {k: {"Type": "SecureString", "Value": v, "Version": 1} for k, v in self.passwords.items()}
        for role in ("collect", "calc", "read"):
            params[f"/vega/v2/{role}-database-url"] = {"Type": "SecureString", "Version": 1,
                                                       "Value": f"postgresql://vega_v2_{role}:{self.passwords[f'/vega/v2/password-{role}']}@{ENDPOINT}:5432/vega_v2"}
        for name, value in (("/vega/v2/pitchapi-key", "pitch-key"), ("/vega/v2/ops-key", "o" * 64), ("/vega/v2/edge-key", "e" * 64)):
            params[name] = {"Type": "SecureString", "Value": value, "Version": 1}
        old_template = self.production / "infra/aws/worker.yaml"
        keys = deploy_fakes.template_keys(old_template)
        worker_params = {k: "" for k in keys}
        worker_params.update(ImageTag=self.production_tag, DesiredCount="1", BackfillDesiredCount="1", ArchiveSourcesBucket=RELEASES,
                             CollectUrlParameter="/vega/v2/collect-database-url", CalcUrlParameter="/vega/v2/calc-database-url",
                             PitchApiKeyParameter="/vega/v2/pitchapi-key", OddsApiKeyParameter="", Account="false")
        stack = lambda outputs=None, parameters=None: {"status": "UPDATE_COMPLETE", "outputs": outputs or {}, "parameters": parameters or {}}  # noqa: E731
        state = {
            "account": ACCOUNT, "region": "us-east-2", "python": sys.executable, "images_dir": str(self.tmp / f"images-{self.scenarios:02d}"),
            "params": params,
            "stacks": {
                # WorkloadBoundary: the permissions boundary the stacks' roles name, which a run that deploys roles requires.
                "vega-v2-deploy-roles": stack({"DeployRoleArn": f"arn:aws:iam::{ACCOUNT}:role/vega-v2-deploy", "DeployGrants": "2",
                                               "WorkloadBoundary": f"arn:aws:iam::{ACCOUNT}:policy/vega-v2-workload-boundary"}),
                "vega-v2-database": stack({"DatabaseEndpoint": ENDPOINT, "WorkerSecurityGroup": "sg-0worker", "ApiSecurityGroup": "sg-0api"}),
                "vega-v2-worker": {**stack({"RepositoryUri": f"{ACCOUNT}.dkr.ecr.us-east-2.amazonaws.com/vega-v2-worker",
                                            "MigrationTaskDefinition": f"arn:aws:ecs:us-east-2:{ACCOUNT}:task-definition/vega-v2-migrate:1"}, worker_params),
                                   "keys": keys, "template_sha": sha(old_template)},
                "vega-v2-live": stack(),
                "vega-v2-waf": stack({"WebAclArn": f"arn:aws:wafv2:us-east-1:{ACCOUNT}:global/webacl/vega-v2-api/abc"}),
                "vega-v2-api": stack({"ApiOrigin": "https://d111111abcdef8.cloudfront.net", "DistributionId": "E2NNDNWK491L8W"}),
                "vega-v2-alerts": stack(), "vega-v2-alerts-edge": stack(),
            },
            "ecr": {"repository": True, "images": [self.production_tag]},
            "images": {self.production_tag: str(self.production)},
            "s3": {"buckets": {RELEASES: {}, STATE_BUCKET: {}}},
            # Production's migrate task definition: its revision runs production's image.
            "taskdefs": {f"arn:aws:ecs:us-east-2:{ACCOUNT}:task-definition/vega-v2-migrate:1": self.production_tag},
            "migrate": {"dsn": sibling(self.db_name)},
            "faults": {},
        }
        fingerprint = lambda extra: [self.production_tag, ""] + extra + [sha(old_template)]  # noqa: E731
        state["services"] = {
            "worker": {"desired": 1, "revision": 40, "starts": 0, "stops": 0, "replacements": 0, "image": self.production_tag, "timeline": [], "fingerprint": fingerprint([""])},
            "backfill": {"desired": 1, "revision": 30, "starts": 0, "stops": 0, "replacements": 0, "image": self.production_tag, "timeline": [], "fingerprint": fingerprint([])},
        }
        return state

    def deploy(self, state, extra=None, background=False, world=None):
        """One Deploy run. `world`: a state file two runs share (GH157.3), else the run's own copy of `state`."""
        tmp = Path(tempfile.mkdtemp(prefix="run-", dir=self.tmp))
        if world is None:
            (tmp / "state.json").write_text(json.dumps(state))
        env = {"PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(tmp), "FAKE_STATE": str(world or tmp / "state.json"),
               "FAKE_LOG": str(tmp / "calls.log"), "FAKE_DOCKER_REAL": DOCKER, "FAKE_PYTHON_REAL": sys.executable, "RUNNER_TEMP": str(tmp / "runner"),
               # As the Deploy workflow sets them (deploy.yml): its worker count's default is keep (GH157-y).
               # VEGA_DEPLOY_FLOW_WORKER_COUNT: the workflow's default before the review (1), to show a test red for its own
               # reason against the product files before it (an older deploy.sh refuses keep).
               "IMAGE_TAG": self.repo.head, "WORKER_DESIRED_COUNT": os.environ.get("VEGA_DEPLOY_FLOW_WORKER_COUNT", "keep"),
               "CFN_ROLE": f"arn:aws:iam::{ACCOUNT}:role/vega-v2-cloudformation",
               "GITHUB_RUN_ID": f"7{self.scenarios:02d}{len(list(self.tmp.glob('run-*'))):03d}", "GITHUB_REPOSITORY": "VegaInteligence/Vega-Sport",
               # Simulated waits are immediate (a stack in progress, a replayed RunTask).
               "CLOSE_PAUSE": "0", "MIGRATE_REPLAY_PAUSE": "0"}
        for key in ("DOCKER_CONTEXT", "DOCKER_HOST"):
            if os.environ.get(key):
                env[key] = os.environ[key]
        # HOME is the run's own: the real Docker keeps its configuration (contexts, the buildx plugin).
        env["DOCKER_CONFIG"] = os.environ.get("DOCKER_CONFIG") or str(Path(os.environ.get("HOME", "/")) / ".docker")
        env.update(extra or {})
        # None removes a variable (a workstation's run has no GITHUB_RUN_ID); FAKE_RUN names the run to the stand-ins.
        env = {k: v for k, v in env.items() if v is not None}
        env.setdefault("FAKE_RUN", env.get("GITHUB_RUN_ID") or f"local-{len(list(self.tmp.glob('run-*')))}")
        command = ["bash", "infra/aws/deploy.sh"]
        if background:
            process = subprocess.Popen(command, cwd=self.repo.path, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
            return process, tmp
        done = subprocess.run(command, cwd=self.repo.path, env=env, capture_output=True, text=True, timeout=900)
        return self.finish(done, tmp, state, env)

    def finish(self, done, tmp, state, env):
        log = (tmp / "calls.log").read_text() if (tmp / "calls.log").exists() else ""
        calls = [json.loads(line) for line in log.splitlines()]
        after = json.loads(Path(env["FAKE_STATE"]).read_text())
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        runs = sorted(EVIDENCE.glob(f"{self.id()}.*.json"))
        (EVIDENCE / f"{self.id()}.{len(runs)}.json").write_text(redacted({
            "test": self.id(), "command": "bash infra/aws/deploy.sh (cwd: a temporary git repository of this tree, commit IMAGE_TAG)",
            "env": {k: v for k, v in env.items() if k != "PATH"}, "state_given": state, "exit_code": done.returncode, "stdout": done.stdout,
            "stderr": done.stderr, "calls": calls, "state_after": after}))
        return Run(done, calls, after)

    def resumed(self, process, tmp, world):
        """A run suspended by `faults.pause`, woken up and waited for (its Run); always called, so that no run is left
        suspended behind a failed assertion."""
        Path(str(world) + ".resume").write_text("")
        out, err = process.communicate(timeout=900)
        return self.finish(subprocess.CompletedProcess(process.args, process.returncode, out, err), tmp, None, {"FAKE_STATE": str(world)})

    @staticmethod
    def change_world(world, change):
        """Changes the shared world as one call of the stand-ins would (under its lock)."""
        with open(str(world) + ".lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            state = json.loads(Path(world).read_text())
            change(state)
            Path(world).write_text(json.dumps(state, indent=1))

    @staticmethod
    def wait_for(log, marker, seconds=300):
        for _ in range(seconds * 10):
            if log.exists() and marker in log.read_text():
                return
            time.sleep(0.1)
        raise AssertionError(f"{marker} never appeared in {log}")

    def deployed(self, state=None, extra=None):
        """A first Deploy of this tree from production (GH157-a's first run): the base state of the other tests."""
        run = self.deploy(state or self.production_state(), extra)
        self.assertEqual(run.code, 0, run.log)
        return run

    def assert_done(self, run):
        self.assertEqual(run.code, 0, run.log)
        self.assertEqual(run.out.rstrip().splitlines()[-1], "done", run.out[-2000:])

    def assert_released(self, run, phase="idle"):
        state = run.deploy_state()
        self.assertIsNotNone(state, "no Deploy state")
        self.assertIsNone(state["owner"], state)
        self.assertEqual(state["phase"], phase, state)

    # --- GH157-a, GH158-f: production, then the same commit ---------------------------------------------------------

    def test_GH157_a_production_then_the_same_commit_again(self):
        run = self.deploy(self.production_state())
        self.assert_done(run)
        image = run.identity()
        self.assertRegex(image or "", r"^[a-f0-9]{64}$", run.out)
        self.assertNotEqual(image, self.repo.head)
        # The image built and pushed before any count of the services changed.
        push = run.index(lambda c: c["tool"] == "docker" and c["argv"][:1] == ["push"])
        changes = run.worker_changes()
        first_stop = next(i for i, kind, given in changes if given.get("DesiredCount") == "0")
        self.assertIsNotNone(push)
        self.assertLess(push, first_stop)
        self.assertEqual(len(run.built()), 1)
        # The template unknown (no TemplateDigest): stopped, the full migrate, one start; 179 applied.
        self.assertEqual(run.tasks(), [([], 0)])
        self.assertIn("179_statement_statistics.sql", self.applied())
        for name in ("worker", "backfill"):
            s = run.state["services"][name]
            self.assertEqual((s["stops"], s["starts"], s["replacements"], s["desired"], s["image"]), (1, 1, 0, 1, image), name)
        worker = run.state["stacks"]["vega-v2-worker"]["parameters"]
        self.assertEqual((worker["ImageTag"], worker["TaskImageTag"], worker["TemplateDigest"], worker["BackfillDesiredCount"]),
                         (image, image, sha(self.repo.path / "infra/aws/worker.yaml"), "1"))
        self.assertRegex(worker["SecretsRevision"], r"^[a-f0-9]{64}$")
        # GH158-f: the live ingestor runs the worker's image, not the commit.
        self.assertEqual(run.state["stacks"]["vega-v2-live"]["parameters"]["ImageTag"], image)
        self.assert_released(run)
        self.assertEqual(run.state.get("resets", []), [], "update-stack reset a parameter it was not given")
        # The same commit again: nothing built, nothing stopped, nothing replaced; Step 4 skipped (sql_sha & secrets unchanged).
        again = self.deploy(run.state)
        self.assert_done(again)
        self.assertEqual(again.identity(), image)
        self.assertEqual(again.built(), [])
        self.assertEqual(again.docker("push"), [])
        self.assertEqual(again.tasks(), [])
        self.assertIn("migrations and logins skipped", again.out)
        for name in ("worker", "backfill"):
            s = again.state["services"][name]
            self.assertEqual((s["stops"], s["starts"], s["replacements"]), (1, 1, 0), name)
            self.assertTrue(all(desired == 1 for _, desired, _ in s["timeline"][len(run.state["services"][name]["timeline"]):]), name)
        self.assert_released(again)

    # --- GH157-b: a first install ---------------------------------------------------------------------------------

    def first_install_state(self):
        """Nothing yet: no stack but the roles', no repository, no bucket, no parameter; an empty base."""
        self.recreate(self.db_name)
        state = self.production_state()
        for name in ("vega-v2-database", "vega-v2-worker", "vega-v2-live", "vega-v2-waf", "vega-v2-api", "vega-v2-alerts", "vega-v2-alerts-edge"):
            del state["stacks"][name]
        state["params"] = {}
        state.update(ecr={"repository": False, "images": []}, images={}, s3={"buckets": {STATE_BUCKET: {}}}, services={}, taskdefs={})
        state["created_outputs"] = {
            "vega-v2-database": {"DatabaseEndpoint": ENDPOINT, "WorkerSecurityGroup": "sg-0worker", "ApiSecurityGroup": "sg-0api"},
            "vega-v2-waf": {"WebAclArn": f"arn:aws:wafv2:us-east-1:{ACCOUNT}:global/webacl/vega-v2-api/abc"},
            "vega-v2-api": {"ApiOrigin": "https://d111111abcdef8.cloudfront.net", "DistributionId": "E2NNDNWK491L8W"}}
        return state

    def test_GH157_b_first_install(self):
        state = self.first_install_state()
        run = self.deploy(state, {"PITCHAPI_API_KEY": "pitch-key"})
        self.assert_done(run)
        probe = next(c["argv"] for c in run.calls if c["tool"] == "node" and c["argv"][0] == "infra/aws/smoke-public-reads.mjs")
        self.assertEqual(probe[-1], "--allow-empty")
        changes = run.worker_changes()
        self.assertEqual(changes[0][1], "deploy")
        self.assertEqual((changes[0][2]["DesiredCount"], changes[0][2]["BackfillDesiredCount"]), ("0", "0"))
        push = run.index(lambda c: c["tool"] == "docker" and c["argv"][:1] == ["push"])
        self.assertLess(changes[0][0], push, "the repository exists before the push")
        self.assertEqual(run.tasks(), [([], 0)])
        self.assertIn("179_statement_statistics.sql", self.applied())
        worker = run.state["stacks"]["vega-v2-worker"]["parameters"]
        self.assertEqual((worker["DesiredCount"], worker["BackfillDesiredCount"], worker["ImageTag"]), ("1", "0", run.identity()))
        self.assert_released(run)
        self.assertNotIn("/vega/v2/deploy-bootstrap", run.state["params"], "the first install's lock deleted once the state exists")

    # --- GH157-c, d: refusals before anything stops -----------------------------------------------------------------

    def test_GH157_c_refusals_and_expired_sessions_stop_before_anything_stops(self):
        cases = {"DescribeRepositories": {"denied": ["ecr:DescribeRepositories"]}, "DescribeImages": {"denied": ["ecr:DescribeImages"]},
                 "registry token": {"faults": {"login": True}}, "docker login": {"faults": {"docker_login": True}}}
        for name, change in cases.items():
            with self.subTest(name):
                state = self.production_state()
                state.setdefault("denied", []).extend(change.get("denied", []))
                state["faults"].update(change.get("faults", {}))
                run = self.deploy(state)
                self.assertNotEqual(run.code, 0, run.log)
                self.assertNotIn("done", run.out.splitlines())
                self.assertEqual(run.worker_changes(), [], "the worker stack changed")
                self.assertEqual(run.built() if name in ("DescribeRepositories", "DescribeImages") else [], [])
                self.assertEqual(run.docker("push"), [])
                self.assertEqual(run.state["services"]["worker"]["desired"], 1)
                self.assert_released(run)

    def test_GH157_d_the_repository_missing_while_the_stack_exists(self):
        state = self.production_state()
        state["ecr"]["repository"] = False
        run = self.deploy(state)
        self.assertNotEqual(run.code, 0)
        self.assertIn("repository vega-v2-worker", run.log)
        self.assertEqual(run.worker_changes(), [])
        self.assertEqual(run.built(), [])

    # --- GH157-e, f, g: migrations while collecting, or not -----------------------------------------------------------

    def test_GH157_e_a_marked_migration_applies_while_the_worker_runs(self):
        first = self.deployed()
        self.repo.write("backend/sql/180_online_probe.sql", "-- A probe of GH157-e.\n-- vega:online\nCREATE TABLE ops.online_probe (id integer);\n")
        self.repo.commit("a marked migration")
        run = self.deploy(first.state)
        self.assert_done(run)
        self.assertNotEqual(run.identity(), first.identity())
        self.assertEqual(run.tasks(), [(["--online"], 0)])
        self.assertIn("180_online_probe.sql", self.applied())
        # The tasks' image first (the previous template, the services untouched), then one final update.
        kinds = [(kind, given) for _, kind, given in run.worker_changes()]
        self.assertEqual(kinds[0][0], "update-stack")
        self.assertEqual(kinds[0][1], {"TaskImageTag": run.identity()})
        worker = run.state["services"]["worker"]
        before = first.state["services"]["worker"]
        self.assertEqual((worker["stops"], worker["starts"], worker["replacements"]), (before["stops"], before["starts"], before["replacements"] + 1))
        self.assertTrue(all(desired == 1 for _, desired, _ in worker["timeline"][len(before["timeline"]):]))
        self.assertEqual(run.state.get("resets", []), [])

    def test_GH157_f_an_unmarked_migration_stops_the_services_once(self):
        first = self.deployed()
        self.repo.write("backend/sql/180_offline_probe.sql", "-- A probe of GH157-f (not marked).\nCREATE TABLE ops.offline_probe (id integer);\n")
        self.repo.commit("an unmarked migration")
        run = self.deploy(first.state)
        self.assert_done(run)
        # Static migrate-plan detects unmarked migration without running a wasted --online Fargate task.
        self.assertEqual(run.tasks(), [([], 0)])
        self.assertIn("180_offline_probe.sql", self.applied())
        # The counts saved before the merged stop+candidate CFN deploy; the backfill restored.
        saved = run.index(lambda c: c["tool"] == "s3-body" and json.loads(c["body"])["phase"] == "stopped")
        stop = next(i for i, kind, given in run.worker_changes() if given.get("DesiredCount") == "0")
        self.assertEqual(next(kind for i, kind, given in run.worker_changes() if i == stop), "deploy")
        self.assertIn("deploy: the counts saved (worker 1, backfill 1)", run.out)
        self.assertIsNotNone(saved, "the counts were never saved")
        self.assertLess(saved, stop)
        worker = run.state["stacks"]["vega-v2-worker"]["parameters"]
        self.assertEqual((worker["DesiredCount"], worker["BackfillDesiredCount"]), ("1", "1"))
        for name in ("worker", "backfill"):
            s, b = run.state["services"][name], first.state["services"][name]
            self.assertEqual((s["stops"], s["starts"]), (b["stops"] + 1, b["starts"] + 1), name)
        self.assert_released(run)

    def test_GH157_g_an_older_image_never_runs_on_a_newer_base(self):
        first = self.deployed()
        older = self.repo.head
        self.repo.write("backend/sql/180_online_probe.sql", "-- vega:online\nCREATE TABLE ops.online_probe (id integer);\n")
        self.repo.commit("a marked migration")
        newer = self.deploy(first.state)
        self.assert_done(newer)
        self.repo.checkout(older)
        run = self.deploy(newer.state)
        self.assertNotEqual(run.code, 0)
        self.assertEqual(run.tasks(), [(["--online"], 4)])
        # The task names what the base holds (its log, in CloudWatch); the Deploy says why it stops.
        task = next(c for c in run.calls if c["tool"] == "ecs-task")
        self.assertIn("MIGRATIONS_UNKNOWN", task["output"])
        self.assertIn("180_online_probe.sql", task["output"])
        self.assertIn("the base holds a migration this image does not know", run.log)
        self.assertEqual(run.state["services"]["worker"]["stops"], newer.state["services"]["worker"]["stops"])
        self.assertEqual(run.state["stacks"]["vega-v2-worker"]["parameters"]["ImageTag"], newer.identity())
        self.assert_released(run)

    # --- GH157-h, i: the full migrate fails, then a retry -------------------------------------------------------------

    def test_GH157_h_i_a_failed_full_migrate_keeps_the_services_stopped_until_a_retry_succeeds(self):
        first = self.deployed()
        self.repo.write("backend/sql/180_offline_probe.sql", "CREATE TABLE ops.offline_probe (id integer);\n")
        self.repo.write("backend/sql/181_breaks.sql", "CREATE TABLE ops.half_done (id integer);\nSELECT 1 / 0;\n")
        self.repo.commit("a migration that fails")
        failed = self.deploy(first.state)
        self.assertNotEqual(failed.code, 0)
        self.assertEqual([exit for _, exit in failed.tasks()], [1])
        self.assertIn("180_offline_probe.sql", self.applied())
        self.assertNotIn("181_breaks.sql", self.applied())
        worker = failed.state["services"]["worker"]
        self.assertEqual(worker["desired"], 0, "the services stay stopped")
        self.assertEqual(worker["starts"], first.state["services"]["worker"]["starts"], "no restart of the old image")
        state = failed.deploy_state()
        self.assertEqual((state["owner"], state["phase"], state["unsafe"], state["before"]["worker"], state["before"]["backfill"]),
                         (None, "stopped", True, 1, 1))
        self.assertIn("stay stopped", failed.log)
        # The stack's backfill is 0 now; the retry restores the saved 1 once its migrations succeed.
        self.assertEqual(failed.state["stacks"]["vega-v2-worker"]["parameters"]["BackfillDesiredCount"], "0")
        self.repo.write("backend/sql/181_breaks.sql", "CREATE TABLE ops.half_done (id integer);\n")
        self.repo.commit("the migration corrected")
        retry = self.deploy(failed.state)
        self.assert_done(retry)
        self.assertEqual(retry.tasks(), [([], 0)])
        self.assertIn("181_breaks.sql", self.applied())
        params = retry.state["stacks"]["vega-v2-worker"]["parameters"]
        self.assertEqual((params["DesiredCount"], params["BackfillDesiredCount"], params["ImageTag"]), ("1", "1", retry.identity()))
        self.assert_released(retry)

    def test_GH157_h_a_timed_out_or_silent_full_migrate_is_unsafe(self):
        for fault in ("still running after the waiter's rounds", "no exit code"):
            with self.subTest(fault):
                self.recreate(self.db_name, type(self).prod_db)
                first = self.deployed()
                self.repo.write("backend/sql/180_offline_probe.sql", "CREATE TABLE ops.offline_probe (id integer);\n")
                self.repo.commit(f"unmarked ({fault})")
                state = first.state
                extra = {}
                if fault == "no exit code":
                    state["migrate"]["script"] = [None]
                else:
                    state["faults"]["migrate_running"] = {"full": 99}
                    extra = {"MIGRATE_WAIT_ROUNDS": "2"}
                run = self.deploy(state, extra)
                self.assertNotEqual(run.code, 0)
                self.assertEqual(run.state["services"]["worker"]["desired"], 0)
                self.assertTrue(run.deploy_state()["unsafe"])
                if extra:
                    self.assertEqual(run.deploy_state()["migrate"]["phase"], "running", "the task kept for the next Deploy")
                self.repo.remove("backend/sql/180_offline_probe.sql")
                self.repo.commit("back")

    # --- GH157-j: known compatible, restored at once ------------------------------------------------------------------

    def test_GH157_j_a_failure_before_the_template_or_image_changed_restores_the_services(self):
        first = self.deployed()
        self.repo.write("backend/sql/180_offline_probe.sql", "CREATE TABLE ops.offline_probe (id integer);\n")
        self.repo.commit("unmarked")
        state = first.state
        state["faults"]["deploy"] = {"vega-v2-worker": "fail"}
        run = self.deploy(state)
        self.assertNotEqual(run.code, 0)
        self.assertNotIn("180_offline_probe.sql", self.applied())
        worker = run.state["services"]["worker"]
        self.assertEqual((worker["desired"], worker["image"]), (1, first.identity()))
        # Merged stop+candidate rolls back cleanly without stopping the services when CloudFormation rejects the change set.
        self.assertEqual((worker["stops"], worker["starts"]), (first.state["services"]["worker"]["stops"], first.state["services"]["worker"]["starts"]))
        self.assertEqual(run.state["stacks"]["vega-v2-worker"]["parameters"]["BackfillDesiredCount"], "1")
        self.assertIn("restoring them", run.log)
        self.assert_released(run)

    # --- GH157-k: the backfill's count ----------------------------------------------------------------------------

    def test_GH157_k_a_backfill_stopped_on_purpose_stays_stopped(self):
        first = self.deployed(extra={"BACKFILL_DESIRED_COUNT": "0"})
        self.assertEqual(first.state["stacks"]["vega-v2-worker"]["parameters"]["BackfillDesiredCount"], "0")
        again = self.deploy(first.state)
        self.assert_done(again)
        self.assertEqual(again.state["stacks"]["vega-v2-worker"]["parameters"]["BackfillDesiredCount"], "0")
        state = self.production_state()
        state["denied"] = ["cloudformation:DescribeStacks:vega-v2-worker"]
        refused = self.deploy(state)
        self.assertNotEqual(refused.code, 0)
        self.assertEqual(refused.worker_changes(), [])
        self.assertIn("vega-v2-worker", refused.log)

    # --- GH157-l, m: the Deploy's state ----------------------------------------------------------------------------

    def held(self, state, owner, age, **fields):
        doc = {"version": 1, "owner": owner, "beat": int(time.time()) - age, "phase": "running", "before": None, "changed": False, "unsafe": False, **fields}
        state["s3"]["buckets"][STATE_BUCKET][STATE_KEY] = {"body": json.dumps(doc), "etag": '"held"'}
        return state

    def test_GH157_l_another_run_holds_the_state(self):
        run = self.deploy(self.held(self.production_state(), "gh-555-1", 300))
        self.assertNotEqual(run.code, 0)
        self.assertIn("another Deploy", run.log)
        self.assertIn("gh-555-1", run.log)
        changed = [c for c in run.calls if c["tool"] == "aws" and c["argv"][:2] in (["cloudformation", "deploy"], ["cloudformation", "update-stack"], ["ssm", "put-parameter"])]
        self.assertEqual(changed, [], "nothing changed")
        self.assertEqual(run.deploy_state()["owner"], "gh-555-1", "the other run's state is kept")

    def test_GH157_l_m_a_killed_run_is_taken_over_and_its_counts_restored(self):
        first = self.deployed()
        state = first.state
        # What a Deploy killed after stopping the services left: the services at 0, the stack at 0, the saved counts.
        for name in ("worker", "backfill"):
            state["services"][name]["desired"] = 0
        state["stacks"]["vega-v2-worker"]["parameters"].update(DesiredCount="0", BackfillDesiredCount="0")
        self.held(state, "gh-666-1", 7200, phase="stopped", before={"worker": 1, "backfill": 1, "image": first.identity()})
        state["github"] = {"666-1": "completed"}
        run = self.deploy(state)
        self.assert_done(run)
        self.assertIn("taking over gh-666-1", run.log)
        params = run.state["stacks"]["vega-v2-worker"]["parameters"]
        self.assertEqual((params["DesiredCount"], params["BackfillDesiredCount"]), ("1", "1"))
        self.assert_released(run)

    def test_GH157_l_a_write_that_finds_the_state_changed_stops(self):
        state = self.production_state()
        state["faults"]["s3_race"] = 1
        run = self.deploy(state)
        self.assertNotEqual(run.code, 0)
        self.assertIn("changed since", run.log)
        self.assertEqual(run.worker_changes(), [])

    def test_GH157_m_sigkill_after_the_stop_then_a_new_deploy(self):
        first = self.deployed()
        self.repo.write("backend/sql/180_offline_probe.sql", "CREATE TABLE ops.offline_probe (id integer);\n")
        self.repo.commit("unmarked")
        state = first.state
        state["faults"]["hang_after_stop"] = 60
        process, tmp = self.deploy(state, background=True)
        log = tmp / "calls.log"
        for _ in range(600):
            if log.exists() and '"hang"' in log.read_text():
                break
            time.sleep(0.2)
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(30)
        process.stdout.close()
        process.stderr.close()
        killed = json.loads((tmp / "state.json").read_text())
        doc = json.loads(killed["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"])
        self.assertEqual((doc["phase"], doc["before"]["worker"], doc["before"]["backfill"]), ("stopped", 1, 1))
        self.assertIsNotNone(doc["owner"])
        self.assertEqual(killed["services"]["worker"]["desired"], 0)
        # Two hours later: the run's state is taken over, its counts restored once the migrations succeed.
        doc["beat"] -= 7200
        killed["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"] = json.dumps(doc)
        killed["faults"].pop("hang_after_stop")
        # Its GitHub run ended with it (GH157.3: a run is taken over once known finished, never for its age).
        killed["github"] = {doc["owner"][3:]: "completed"}
        run = self.deploy(killed)
        self.assert_done(run)
        self.assertIn("taking over", run.log)
        params = run.state["stacks"]["vega-v2-worker"]["parameters"]
        self.assertEqual((params["DesiredCount"], params["BackfillDesiredCount"]), ("1", "1"))
        self.assertIn("180_offline_probe.sql", self.applied())

    # --- GH157-n: a failure on the online path --------------------------------------------------------------------

    def test_GH157_n_a_failure_on_the_online_path_never_stops_the_services(self):
        first = self.deployed()
        self.repo.write("backend/sql/180_online_breaks.sql", "-- vega:online\nCREATE TABLE ops.online_half (id integer);\nSELECT 1 / 0;\n")
        self.repo.commit("a marked migration that fails")
        run = self.deploy(first.state)
        self.assertNotEqual(run.code, 0)
        self.assertEqual(run.tasks(), [(["--online"], 1)])
        worker = run.state["services"]["worker"]
        self.assertEqual((worker["stops"], worker["desired"]), (first.state["services"]["worker"]["stops"], 1))
        self.assertFalse(run.deploy_state()["unsafe"])
        self.assert_released(run)

    # --- GH157-o, GH157-p: the state taken over while this run is busy --------------------------------------------------

    CHANGES = (["cloudformation", "deploy"], ["cloudformation", "update-stack"], ["ecs", "run-task"], ["ssm", "put-parameter"],
               ["s3", "cp"], ["s3api", "put-object"])

    def changes_after(self, run, index):
        return [c["argv"][:2] for c in run.calls[index + 1:] if c["tool"] == "aws" and c["argv"][:2] in self.CHANGES]

    def test_GH157_o_taken_over_during_the_push_the_run_stops_at_its_next_change(self):
        first = self.deployed()
        self.repo.write("dashboard/frontend/src/services/format.js", (self.repo.path / "dashboard/frontend/src/services/format.js").read_text() + "\n// edit o\n")
        self.repo.commit("a new image")
        state = first.state
        state["faults"]["steal_on_push"] = "gh-999-1"
        run = self.deploy(state)
        self.assertNotEqual(run.code, 0, run.log)
        stolen = run.index(lambda c: c["tool"] == "steal")
        self.assertIsNotNone(stolen, "the state was taken over during the push")
        self.assertEqual(self.changes_after(run, stolen), [], "nothing changed after the takeover")
        self.assertIn("gh-999-1", run.log)
        doc = run.deploy_state()
        self.assertEqual((doc["owner"], doc["phase"]), ("gh-999-1", "running"), "the other run's state, not released")
        self.assertEqual(run.state["services"]["worker"]["desired"], 1)

    def test_GH157_p_taken_over_after_the_stop_then_a_third_deploy_restores(self):
        first = self.deployed()
        self.repo.write("backend/sql/181_offline_probe_p.sql", "CREATE TABLE ops.offline_probe_p (id integer);\n")
        self.repo.commit("unmarked")
        state = first.state
        state["faults"]["steal_after_stop"] = "gh-999-1"
        run = self.deploy(state)
        self.assertNotEqual(run.code, 0, run.log)
        stolen = run.index(lambda c: c["tool"] == "steal")
        self.assertIsNotNone(stolen, "the state was taken over after the stop")
        self.assertEqual(self.changes_after(run, stolen), [], "no candidate template, no migrate, no restore")
        doc = run.deploy_state()
        self.assertEqual((doc["owner"], doc["phase"], doc["before"]["worker"], doc["before"]["backfill"]), ("gh-999-1", "stopped", 1, 1))
        self.assertTrue(doc["changed"] and not doc["unsafe"])
        self.assertEqual((run.state["services"]["worker"]["desired"], run.state["services"]["backfill"]["desired"]), (0, 0))
        self.assertNotIn("181_offline_probe_p.sql", self.applied())
        # The second run known dead (its GitHub run completed): a third Deploy takes the state over and restores the counts.
        state = run.state
        state["github"] = {"999-1": "completed"}
        third = self.deploy(state)
        self.assert_done(third)
        self.assertIn("taking over gh-999-1", third.log)
        params = third.state["stacks"]["vega-v2-worker"]["parameters"]
        self.assertEqual((params["DesiredCount"], params["BackfillDesiredCount"]), ("1", "1"))
        self.assertIn("181_offline_probe_p.sql", self.applied())
        self.assert_released(third)

    # --- GH157.3 (reviews of 26 Nov 2026): one authority, takeovers of dead runs only, durable intents, counts ---------

    def changed(self, run):
        """The calls of a run that could change something (a refused one included: it was tried)."""
        return [c["argv"][:2] for c in run.calls if c["tool"] == "aws" and c["argv"][:2] in self.CHANGES + (["ssm", "delete-parameter"],)]

    def state_writes(self, run):
        """The run's writes of the Deploy's state (conditional puts of the state's object)."""
        return [c for c in run.calls if c["tool"] == "aws" and c["argv"][:2] == ["s3api", "put-object"] and STATE_BUCKET in c["argv"]]

    @staticmethod
    def live_deploy(seconds=120, lock_dir="/tmp"):
        """A process holding a workstation run's lock (<lock_dir>/vega-deploy-<token>.lock, as deploy.sh and every command it
        starts do): a run that lives on this machine. The process and the run's token."""
        token = secrets.token_hex(16)
        process = subprocess.Popen([sys.executable, "-c", "import fcntl, sys, time\n"
                                    "f = open(sys.argv[1], 'a')\nfcntl.flock(f, fcntl.LOCK_EX)\nprint('held', flush=True)\n"
                                    "time.sleep(float(sys.argv[2]))\n", f"{lock_dir}/vega-deploy-{token}.lock", str(seconds)],
                                   stdout=subprocess.PIPE, text=True)
        assert process.stdout.readline().strip() == "held"
        return process, token

    def attest(self, world, holder, lock_dir):
        """The owner's `deploy_state.py abandon` of `holder`, from the machine whose lock directory is `lock_dir`."""
        tmp = Path(tempfile.mkdtemp(prefix="attest-", dir=self.tmp))
        env = {"PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(tmp), "FAKE_STATE": str(world), "FAKE_LOG": str(tmp / "calls.log"),
               "FAKE_PYTHON_REAL": sys.executable, "DEPLOY_LOCK_DIR": str(lock_dir), "FAKE_RUN": "owner"}
        return subprocess.run([sys.executable, "infra/aws/deploy_state.py", "abandon", "--bucket", STATE_BUCKET, "--holder", holder,
                               "--reason", "test: that machine checked"], cwd=self.repo.path, env=env, capture_output=True, text=True, timeout=60)

    def test_GH157_s_a_missing_bucket_beside_the_worker_is_not_a_first_install(self):
        for case in ("the worker stack exists", "the repository alone exists"):
            with self.subTest(case):
                state = self.production_state()
                del state["s3"]["buckets"][RELEASES]
                if case == "the repository alone exists":
                    del state["stacks"]["vega-v2-worker"]
                run = self.deploy(state)
                self.assertNotEqual(run.code, 0, run.log)
                self.assertIn(f"release bucket {RELEASES} does not exist", run.log)
                self.assertIn("the repository vega-v2-worker" if "repository" in case else "the stack vega-v2-worker", run.log)
                self.assertEqual([c for c in self.changed(run) if c != ["s3api", "put-object"]], [], "nothing changed but the state")

    def test_GH157_t_one_first_install_at_a_time_even_once_its_bucket_exists(self):
        world = self.tmp / f"world-{self.scenarios:02d}.json"
        state = self.first_install_state()
        # A is suspended at its first state write once its worker stack exists (the release bucket with it).
        state["faults"]["pause"] = {"run": "8100", "call": ["s3api", "put-object"], "when_stack": "vega-v2-worker"}
        world.write_text(json.dumps(state))
        a, a_tmp = self.deploy(None, {"PITCHAPI_API_KEY": "pitch-key", "GITHUB_RUN_ID": "8100"}, background=True, world=world)
        try:
            self.wait_for(a_tmp / "calls.log", '"paused"')
            self.assertIn(RELEASES, json.loads(world.read_text())["s3"]["buckets"], "the release bucket exists already")
            b = self.deploy(None, {"PITCHAPI_API_KEY": "pitch-key", "GITHUB_RUN_ID": "8200"}, world=world)
        finally:
            a_run = self.resumed(a, a_tmp, world)
        self.assertNotEqual(b.code, 0, b.log)
        self.assertIn("another Deploy (gh-8100-1) holds the Deploy state", b.log)
        self.assertEqual([c for c in self.changed(b) if c != ["s3api", "put-object"]], [], "B changed nothing")
        self.assert_done(a_run)
        self.assert_released(a_run)

    def test_GH157_u_another_run_is_taken_over_only_once_known_dead(self):
        alive, alive_token = self.live_deploy()
        # A run that ended on this machine: its lock stays, free. A run whose lock is not here: another machine's (of any
        # name and identity), or this one's before a restart or a cleaning of /tmp.
        gone_token, absent_token = secrets.token_hex(16), secrets.token_hex(16)
        gone_lock = Path(f"/tmp/vega-deploy-{gone_token}.lock")
        gone_lock.touch()
        try:
            cases = [("gh-555-1", {"github": {"555-1": "in_progress"}}, False), ("gh-556-1", {"github": {"556-1": "completed"}}, True),
                     ("gh-557-1", {}, False), (f"host:elsewhere:4242:{absent_token}", {}, False),
                     (f"host:{HOST}:{alive.pid}:{alive_token}", {}, False), (f"host:{HOST}:4243:{gone_token}", {}, True),
                     (f"host:{HOST}:4244:{absent_token}", {}, False),
                     # An earlier Deploy's name, without a run token: nothing here can tell whether it lives.
                     (f"host:{HOST}:4245:1764100000", {}, False),
                     ("host:elsewhere:4246:1764100000", {"abandoned": True}, True)]
            if SHORT != HOST:
                # A workstation of this short name that is another machine: its lock is not here.
                cases.append((f"host:{SHORT}:4247:{absent_token}", {}, False))
            for holder, extra, taken in cases:
                with self.subTest(holder=holder, extra=extra):
                    fields = {"abandoned": {"holder": holder, "at": int(time.time()), "reason": "test: its laptop is off", "by": "owner"}} if extra.get("abandoned") else {}
                    state = self.held(self.production_state(), holder, 7200, **fields)
                    state["github"] = extra.get("github", {})
                    run = self.deploy(state)
                    if taken:
                        self.assert_done(run)
                        self.assertIn(f"taking over {holder}", run.log)
                        self.assert_released(run)
                    else:
                        self.assertNotEqual(run.code, 0, run.log)
                        self.assertIn(f"another Deploy ({holder}) holds the Deploy state", run.log)
                        # Only the state's conditional creation was tried (S3 refuses it: the object exists).
                        self.assertEqual([c for c in self.changed(run) if c != ["s3api", "put-object"]], [], "nothing changed")
                        self.assertEqual(run.state["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["etag"], '"held"', "the state not written")
                        self.assertEqual(run.deploy_state()["owner"], holder)
        finally:
            alive.kill()
            alive.wait()
            alive.stdout.close()
            gone_lock.unlink(missing_ok=True)

    def test_GH157_v_a_live_run_is_never_taken_over_a_dead_one_s_operations_are_awaited(self):
        first = self.deployed()
        world = self.tmp / f"world-{self.scenarios:02d}.json"
        state = first.state
        state["faults"]["pause"] = {"run": "laptop-a", "call": ["cloudformation", "deploy"], "stack": "vega-v2-live"}
        world.write_text(json.dumps(state))
        local = {"GITHUB_RUN_ID": None}
        # A, a workstation's run, suspended inside its live stack call; B on the same host.
        a, a_tmp = self.deploy(None, {**local, "FAKE_RUN": "laptop-a"}, background=True, world=world)
        try:
            self.wait_for(a_tmp / "calls.log", '"paused"')
            b = self.deploy(None, {**local, "FAKE_RUN": "laptop-b"}, world=world)
        finally:
            a_run = self.resumed(a, a_tmp, world)
        self.assertNotEqual(b.code, 0, b.log)
        self.assertRegex(b.log, rf"another Deploy \(host:{re.escape(HOST)}:\d+:[0-9a-f]{{32}}\) holds the Deploy state")
        self.assertIn("is alive", b.log)
        # B only tried the state's conditional creation, which S3 refused (the object is A's).
        self.assertEqual([c for c in self.changed(b) if c != ["s3api", "put-object"]], [], "B changed nothing")
        self.assertTrue(all("--if-none-match" in c["argv"] for c in self.state_writes(b)), "no write of B's but that refused creation")
        self.assert_done(a_run)
        # A2 killed while the live stack's update it submitted runs on; a dead first install's creating change set on
        # the account stack (REVIEW_IN_PROGRESS); a manual change set on the read API's stack.
        def dead_run(w):
            w["faults"]["pause"] = {"run": "laptop-a2", "call": ["cloudformation", "deploy"], "stack": "vega-v2-live"}
        self.change_world(world, dead_run)
        Path(str(world) + ".resume").unlink()
        a2, a2_tmp = self.deploy(None, {**local, "FAKE_RUN": "laptop-a2"}, background=True, world=world)
        self.wait_for(a2_tmp / "calls.log", '"paused"')
        os.killpg(a2.pid, signal.SIGKILL)
        a2.wait(30)
        a2.stdout.close()
        a2.stderr.close()
        def left(w):
            w["faults"].pop("pause")
            w["faults"]["in_progress"] = {"vega-v2-live": 2}
            w["stacks"]["vega-v2-account"] = {"status": "REVIEW_IN_PROGRESS", "outputs": {}, "parameters": {}, "region": "us-east-2"}
            w.setdefault("change_sets", {})["us-east-2:vega-v2-api"] = [{"name": "owner-manual-change", "by": "the owner"}]
        self.change_world(world, left)
        b2 = self.deploy(None, {**local, "FAKE_RUN": "laptop-b2"}, world=world)
        self.assert_done(b2)
        self.assertRegex(b2.log, r"taking over host:.*no process of its run lives \(its lock /tmp/vega-deploy-[0-9a-f]{32}\.lock is here and free\)")
        statuses = [c for c in b2.calls if c["tool"] == "cfn-status" and c["argv"] == ["vega-v2-live"]]
        self.assertEqual([c["status"] for c in statuses[:3]], ["UPDATE_IN_PROGRESS", "UPDATE_IN_PROGRESS", "UPDATE_COMPLETE"], "awaited to its end")
        first_change = b2.index(lambda c: c["tool"] == "aws" and c["argv"][:2] in (["cloudformation", "deploy"], ["cloudformation", "update-stack"]))
        self.assertLess(b2.calls.index(statuses[2]), first_change, "before B's first change")
        self.assertEqual(len([c for c in b2.calls if c["tool"] == "cfn-status" and c["argv"] == ["vega-v2-account"]]), 2,
                         "REVIEW_IN_PROGRESS read, not awaited, read again")
        self.assertEqual(b2.state["change_sets"]["us-east-2:vega-v2-api"], [{"name": "owner-manual-change", "by": "the owner"}], "kept")

    def test_GH157_w_a_migrate_task_still_running_is_waited_for_by_the_next_deploy(self):
        first = self.deployed()
        self.repo.write("backend/sql/180_offline_probe.sql", "CREATE TABLE ops.offline_probe (id integer);\n")
        self.repo.commit("unmarked")
        state = first.state
        state["faults"]["migrate_running"] = {"full": 3}
        run = self.deploy(state, {"MIGRATE_WAIT_ROUNDS": "1"})
        self.assertNotEqual(run.code, 0, run.log)
        self.assertIn("still runs after 1 rounds", run.log)
        doc = run.deploy_state()
        self.assertRegex(doc["migrate"]["token"], r"^vm-[0-9]+-[0-9]+$")
        self.assertLessEqual(len(doc["migrate"]["token"]), 36, "ECS's startedBy")
        self.assertTrue(doc["migrate"]["arn"].startswith("arn:aws:ecs:"))
        self.assertRegex(doc["migrate"]["taskdef"], r"task-definition/vega-v2-migrate:\d+$", "the exact revision")
        self.assertEqual((doc["migrate"]["phase"], doc["unsafe"], doc["phase"]), ("running", True, "stopped"))
        self.assertEqual(run.state["services"]["worker"]["desired"], 0)
        first_task = doc["migrate"]["arn"]
        state = run.state
        state["faults"].pop("migrate_running")
        retry = self.deploy(state)
        self.assert_done(retry)
        self.assertIn(f"the migrate task {doc['migrate']['token']} an earlier run asked for", retry.log)
        self.assertIn("it stopped (exit 0)", retry.log)
        self.assertEqual(retry.state.get("overlaps", []), [], "never two migrate tasks at once")
        stopped = retry.index(lambda c: c["tool"] == "ecs-wait" and first_task in c["argv"] and c.get("result") == "stopped")
        own = retry.index(lambda c: c["tool"] == "ecs-task" and c["argv"][0] == "vega-v2-migrate")
        start = retry.index(lambda c: c["tool"] == "aws" and c["argv"][:2] == ["cloudformation", "deploy"] and "DesiredCount=1" in c["argv"])
        self.assertIsNotNone(stopped)
        self.assertLess(stopped, own, "its own migrate after the earlier one stopped")
        self.assertLess(own, start, "the services after the migrations")
        self.assertIsNone(retry.deploy_state()["migrate"])

    def migrate_tasks(self, run):
        return [c for c in run.calls if c["tool"] == "ecs-task" and c["argv"][0] == "vega-v2-migrate"]

    def test_GH157_x_runtask_refused_lost_unknown_missing_and_past_its_window(self):
        first = self.deployed()
        self.repo.write("backend/sql/180_offline_probe.sql", "CREATE TABLE ops.offline_probe (id integer);\n")
        self.repo.commit("unmarked")
        with self.subTest("refused: no task, the intent cleared, the next run migrates"):
            state = json.loads(json.dumps(first.state))
            state["faults"]["runtask"] = ["refused"]
            refused = self.deploy(state)
            self.assertNotEqual(refused.code, 0)
            self.assertIn("RunTask refused the migrate task (RESOURCE:MEMORY)", refused.log)
            self.assertIsNone(refused.deploy_state()["migrate"])
            self.assertEqual(refused.state["services"]["worker"]["desired"], 0)
            again = self.deploy(refused.state)
            self.assert_done(again)
            self.assertIn("180_offline_probe.sql", self.applied())
        self.recreate(self.db_name, type(self).prod_db)
        with self.subTest("answer lost after ECS created it, then an empty first list: the same task, once"):
            first2 = self.deployed()
            # A new unmarked migration, so that the full migrate is asked for (the one first2 applied is done).
            self.repo.write("backend/sql/181_offline_probe_x.sql", "CREATE TABLE ops.offline_probe_x (id integer);\n")
            self.repo.commit("another unmarked migration")
            state = first2.state
            state["faults"]["runtask"] = ["lost", "lost", "lost"]
            lost = self.deploy(state)
            self.assertNotEqual(lost.code, 0)
            doc = lost.deploy_state()
            self.assertEqual((doc["migrate"]["phase"], doc["migrate"].get("arn")), ("asked", None), lost.log)
            asked = doc["migrate"]["token"]
            self.assertEqual(len([t for t in self.migrate_tasks(lost) if t.get("startedBy") == asked]), 1, "one task created, its answer lost thrice")
            state = lost.state
            state["faults"]["list_lag"] = 1
            state["faults"].pop("runtask", None)
            resumed = self.deploy(state)
            self.assert_done(resumed)
            self.assertIn(f"replayed with the same token ({asked})", resumed.log)
            self.assertEqual([c["arn"] for c in resumed.calls if c["tool"] == "ecs-task-again"], [doc_arn for doc_arn in
                             [a for a, t in lost.state["tasks"].items() if t.get("startedBy") == asked]], "ECS answered the task it had")
            tokens = [t for t in resumed.state["tasks"].values() if t.get("startedBy") == asked]
            self.assertEqual(len(tokens), 1, "never a second task for that token")
            self.assertEqual(resumed.state.get("overlaps", []), [])
            starts = [i for i, c in enumerate(resumed.calls) if c["tool"] == "aws" and c["argv"][:2] == ["cloudformation", "deploy"] and "DesiredCount=1" in c["argv"]]
            again = resumed.index(lambda c: c["tool"] == "ecs-task-again")
            self.assertTrue(starts and again < starts[0], "no service started before the task was resolved")
        self.recreate(self.db_name, type(self).prod_db)
        with self.subTest("an ARN that ECS answers MISSING, no task running: outcome unknown, own migrations first"):
            first3 = self.deployed()
            state = first3.state
            arn = f"arn:aws:ecs:us-east-2:{ACCOUNT}:task/vega-v2/0999"
            state.setdefault("tasks", {})[arn] = {"family": "vega-v2-migrate", "image": first3.identity(), "command": [], "exit": None,
                                                 "stopCode": "EssentialContainerExited", "startedBy": "vm-1764000000-1", "clientToken": "vm-1764000000-1",
                                                 "rounds": 0, "lastStatus": "STOPPED", "missing": True}
            doc = {"version": 1, "owner": None, "beat": int(time.time()) - 86400, "phase": "stopped", "unsafe": True, "changed": True,
                   "before": {"worker": 1, "backfill": 1, "image": first3.identity(), "digest": ""},
                   "migrate": {"token": "vm-1764000000-1", "phase": "running", "arn": arn, "taskdef": "x", "command": "full", "asked": int(time.time()) - 86400}}
            for name in ("worker", "backfill"):
                state["services"][name]["desired"] = 0
            state["stacks"]["vega-v2-worker"]["parameters"].update(DesiredCount="0", BackfillDesiredCount="0")
            state["s3"]["buckets"][STATE_BUCKET][STATE_KEY] = {"body": json.dumps(doc), "etag": '"a-day-old"'}
            missing = self.deploy(state)
            self.assert_done(missing)
            self.assertIn("ECS no longer knows it (MISSING", missing.log)
            own = missing.index(lambda c: c["tool"] == "ecs-task" and c["argv"][0] == "vega-v2-migrate")
            start = missing.index(lambda c: c["tool"] == "aws" and c["argv"][:2] == ["cloudformation", "deploy"] and "DesiredCount=1" in c["argv"])
            self.assertLess(own, start, "its own migrations before the services")
        with self.subTest("past the replay window and not found: suspended, then resolved by the owner"):
            state = json.loads(json.dumps(missing.state))
            doc = {"version": 1, "owner": None, "beat": int(time.time()) - 86400, "phase": "running", "unsafe": False, "changed": False, "before": None,
                   "migrate": {"token": "vm-1764000000-2", "phase": "asked", "taskdef": f"arn:aws:ecs:us-east-2:{ACCOUNT}:task-definition/vega-v2-migrate:1",
                               "command": "--online", "asked": int(time.time()) - 7200}}
            state["s3"]["buckets"][STATE_BUCKET][STATE_KEY] = {"body": json.dumps(doc), "etag": '"old-intent"'}
            suspended = self.deploy(state)
            self.assertNotEqual(suspended.code, 0)
            self.assertRegex(suspended.log, r"resolve-migrate --bucket \S+ --token vm-1764000000-2")
            self.assertEqual([c for c in self.changed(suspended) if c != ["s3api", "put-object"]], [], "nothing changed")
            self.assertEqual([t for t in suspended.state.get("tasks", {}).values() if t.get("startedBy") == "vm-1764000000-2"], [], "no replay past the window")
            # The owner checked ECS (no task under that token) and says so.
            bucket = suspended.state["s3"]["buckets"][STATE_BUCKET][STATE_KEY]
            held = json.loads(bucket["body"])
            held["migrate"] = None
            held["resolved"] = {"token": "vm-1764000000-2", "at": int(time.time()), "reason": "test: none under that token", "arn": None}
            bucket["body"] = json.dumps(held)
            resolved = self.deploy(suspended.state)
            self.assert_done(resolved)

    def test_GH157_y_the_counts_a_deploy_saved_or_was_given(self):
        first = self.deployed()
        image = first.identity()
        digest = first.state["stacks"]["vega-v2-worker"]["parameters"]["TemplateDigest"]
        def stopped(worker, backfill):
            state = json.loads(json.dumps(first.state))
            for name in ("worker", "backfill"):
                state["services"][name]["desired"] = 0
            state["stacks"]["vega-v2-worker"]["parameters"].update(DesiredCount="0", BackfillDesiredCount="0")
            doc = {"version": 1, "owner": None, "beat": int(time.time()) - 600, "phase": "stopped",
                   "before": {"worker": worker, "backfill": backfill, "image": image, "digest": digest}, "changed": False, "unsafe": False, "migrate": None}
            state["s3"]["buckets"][STATE_BUCKET][STATE_KEY] = {"body": json.dumps(doc), "etag": '"saved"'}
            return state
        cases = [("saved 0 / 1, kept", stopped(0, 1), {}, ("0", "1")), ("saved 1 / 0, kept", stopped(1, 0), {}, ("1", "0")),
                 ("saved 1 / 1, the worker given 0", stopped(1, 1), {"WORKER_DESIRED_COUNT": "0"}, ("0", "1")),
                 ("saved 0 / 0, the worker given 1", stopped(0, 0), {"WORKER_DESIRED_COUNT": "1"}, ("1", "0"))]
        at_zero = json.loads(json.dumps(first.state))
        at_zero["stacks"]["vega-v2-worker"]["parameters"]["DesiredCount"] = "0"
        at_zero["services"]["worker"]["desired"] = 0
        cases.append(("an existing install's 0, kept", at_zero, {}, ("0", "1")))
        for name, state, extra, expected in cases:
            with self.subTest(name):
                run = self.deploy(state, extra)
                self.assert_done(run)
                params = run.state["stacks"]["vega-v2-worker"]["parameters"]
                self.assertEqual((params["DesiredCount"], params["BackfillDesiredCount"]), expected)
        bad = self.deploy(first.state, {"WORKER_DESIRED_COUNT": "2"})
        self.assertNotEqual(bad.code, 0)
        self.assertIn("WORKER_DESIRED_COUNT is 0, 1 or keep", bad.log)

    def test_GH157_y_u_the_workflow_keeps_by_default_and_may_ask_github(self):
        workflow = (SOURCE / ".github/workflows/deploy.yml").read_text()
        block = re.search(r"\n      worker_desired_count:\n((?:        .*\n)+)", workflow)[1]
        self.assertIn("options: ['keep', '1', '0']", block)
        self.assertIn("default: 'keep'", block)
        self.assertIn("WORKER_DESIRED_COUNT: ${{ inputs.worker_desired_count }}", workflow, "passed as chosen: 0 stays 0")
        self.assertRegex(workflow, r"\npermissions:\n(?:  .*\n)*  actions: read\n", "the run may ask GitHub whether another run ended")
        self.assertIn("GH_TOKEN: ${{ github.token }}", workflow)
        self.assertNotIn("DEPLOY_TAKEOVER", workflow)

    def test_GH157_z_a_first_install_failing_at_its_image_keeps_its_target(self):
        state = self.first_install_state()
        state["faults"]["build_fail"] = True
        failed = self.deploy(state, {"PITCHAPI_API_KEY": "pitch-key"})
        self.assertNotEqual(failed.code, 0, failed.log)
        doc = failed.deploy_state()
        self.assertEqual((doc["phase"], doc["before"]["worker"], doc["before"]["backfill"]), ("stopped", 1, 0), "the target saved")
        target = failed.index(lambda c: c["tool"] == "s3-body" and c["argv"] == [STATE_BUCKET, STATE_KEY]
                              and (json.loads(c["body"]).get("before") or {}).get("worker") == 1)
        created = failed.index(lambda c: c["tool"] == "aws" and c["argv"][:2] == ["cloudformation", "deploy"] and "vega-v2-worker" in c["argv"])
        self.assertIsNotNone(target, "the target written in the state")
        self.assertLess(target, created, "saved before the worker stack is created")
        self.assertEqual(failed.state["stacks"]["vega-v2-worker"]["parameters"]["DesiredCount"], "0")
        state = failed.state
        state["faults"].pop("build_fail")
        retry = self.deploy(state, {"PITCHAPI_API_KEY": "pitch-key"})
        self.assert_done(retry)
        params = retry.state["stacks"]["vega-v2-worker"]["parameters"]
        self.assertEqual((params["DesiredCount"], params["BackfillDesiredCount"]), ("1", "0"))

    def test_GH157_aa_a_candidate_applied_with_its_answer_lost_keeps_the_services_stopped(self):
        first = self.deployed()
        self.repo.write("backend/vega/__init__.py", (self.repo.path / "backend/vega/__init__.py").read_text() + "\n# aa\n")
        self.repo.write("backend/sql/180_offline_probe.sql", "CREATE TABLE ops.offline_probe (id integer);\n")
        self.repo.commit("a new image and an unmarked migration")
        state = first.state
        state["faults"]["deploy"] = {"vega-v2-worker": "applied-lost"}
        lost = self.deploy(state)
        self.assertNotEqual(lost.code, 0, lost.log)
        self.assertIn("applied-lost", [c["tool"] for c in lost.calls])
        worker = lost.state["services"]["worker"]
        self.assertEqual(worker["desired"], 0, "not started on the candidate before its migrations")
        self.assertEqual(lost.state["stacks"]["vega-v2-worker"]["parameters"]["ImageTag"], lost.identity(), "the candidate applied")
        self.assertNotIn("restoring them", lost.log)
        self.assertEqual(self.migrate_tasks(lost), [], "no migrate task ran")
        doc = lost.deploy_state()
        self.assertEqual((doc["phase"], doc["changed"], doc["before"]["worker"]), ("stopped", True, 1))
        state = lost.state
        retry = self.deploy(state)
        self.assert_done(retry)
        self.assertIn("180_offline_probe.sql", self.applied())
        own = retry.index(lambda c: c["tool"] == "ecs-task" and c["argv"][0] == "vega-v2-migrate" and c["argv"][2:] == [])
        start = retry.index(lambda c: c["tool"] == "aws" and c["argv"][:2] == ["cloudformation", "deploy"] and "DesiredCount=1" in c["argv"])
        self.assertLess(own, start)

    @staticmethod
    def lock_free(path, seconds=60):
        """Whether a run's lock (its file, held by any process of that run) is free within `seconds`."""
        import fcntl
        for _ in range(seconds * 10):
            if not Path(path).exists():
                return True
            with open(path, "a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(f, fcntl.LOCK_UN)
                    return True
                except OSError:
                    pass
            time.sleep(0.1)
        return False

    def test_GH157_ad_a_shell_killed_alone_leaves_its_command_holding_the_run(self):
        first = self.deployed()
        world = self.tmp / f"world-{self.scenarios:02d}.json"
        state = first.state
        state["faults"]["pause"] = {"run": "laptop-c", "call": ["cloudformation", "deploy"], "stack": "vega-v2-live"}
        world.write_text(json.dumps(state))
        local = {"GITHUB_RUN_ID": None}
        a, a_tmp = self.deploy(None, {**local, "FAKE_RUN": "laptop-c"}, background=True, world=world)
        try:
            self.wait_for(a_tmp / "calls.log", '"paused"')
            holder = json.loads(json.loads(world.read_text())["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"])["owner"]
            _, _, pid, token = holder.split(":")
            # The run's shell alone: its aws cloudformation deploy (the stand-in, suspended in its call) lives on.
            os.kill(int(pid), signal.SIGKILL)
            time.sleep(0.5)
            b = self.deploy(None, {**local, "FAKE_RUN": "laptop-d"}, world=world)
        finally:
            a_run = self.resumed(a, a_tmp, world)
        self.assertNotEqual(b.code, 0, b.log)
        self.assertIn(f"another Deploy ({holder}) holds the Deploy state", b.log)
        self.assertIn("is alive on this machine", b.log)
        self.assertEqual([c for c in self.changed(b) if c != ["s3api", "put-object"]], [], "B changed nothing")
        # Once the command has ended, the run is dead: taken over.
        self.assertTrue(self.lock_free(f"/tmp/vega-deploy-{token}.lock"), "the command ended")
        c = self.deploy(None, {**local, "FAKE_RUN": "laptop-e"}, world=world)
        self.assert_done(c)
        self.assertIn(f"taking over {holder}", c.log)
        self.assertIn("no process of its run lives (its lock", c.log)
        del a_run

    def test_GH157_ae_a_replay_s_refusal_or_a_recent_missing_settles_nothing(self):
        first = self.deployed()
        self.repo.write("backend/sql/180_offline_probe.sql", "CREATE TABLE ops.offline_probe (id integer);\n")
        self.repo.commit("unmarked")
        with self.subTest("the first answer lost, the replays refused by IAM, the list empty"):
            state = first.state
            state["faults"]["runtask"] = ["lost", "denied", "denied"]
            denied = self.deploy(state)
            self.assertNotEqual(denied.code, 0, denied.log)
            doc = denied.deploy_state()
            self.assertIsNotNone(doc["migrate"], "the intent stays: a replay's refusal proves nothing of the first request")
            token = doc["migrate"]["token"]
            self.assertEqual(doc["migrate"]["phase"], "asked")
            self.assertEqual(denied.state["services"]["worker"]["desired"], 0)
            # RunTask sent once per invocation of the CLI (counter-review of 06 h 28): its own retries would hide the
            # first request's lost answer behind the refusal of the next; only that call is so bounded.
            calls = [c for c in denied.calls if c["tool"] == "aws"]
            runs = [c for c in calls if c["argv"][:2] == ["ecs", "run-task"]]
            self.assertTrue(runs and all(c.get("max_attempts") == "1" for c in runs), runs)
            self.assertEqual([c["argv"][:2] for c in calls if "max_attempts" in c and c["argv"][:2] != ["ecs", "run-task"]], [])
            self.assertEqual([c for c in denied.calls if c["tool"] == "ecs-cli-retry"], [])
            state = denied.state
            state["faults"]["list_lag"] = 1
            state["faults"]["runtask"] = ["denied"]
            again = self.deploy(state)
            self.assertNotEqual(again.code, 0, again.log)
            self.assertEqual(again.deploy_state()["migrate"]["token"], token, "the same intent, still unknown")
            self.assertEqual(again.state["services"]["worker"]["desired"], 0, "the services stay stopped")
            state = again.state
            state["faults"].pop("runtask", None)
            rights = self.deploy(state)
            self.assert_done(rights)
            self.assertEqual(len([t for t in rights.state["tasks"].values() if t.get("startedBy") == token]), 1, "one task for that intent")
            self.assertEqual(rights.state.get("overlaps", []), [])
            settled = rights.index(lambda c: c["tool"] == "ecs-wait" and c.get("result") == "stopped")
            start = rights.index(lambda c: c["tool"] == "aws" and c["argv"][:2] == ["cloudformation", "deploy"] and "DesiredCount=1" in c["argv"])
            self.assertLess(settled, start)
        self.recreate(self.db_name, type(self).prod_db)
        with self.subTest("an ARN DescribeTasks answers MISSING for a while after its asking"):
            fresh = self.deployed()
            self.repo.write("backend/sql/181_offline_probe_ae.sql", "CREATE TABLE ops.offline_probe_ae (id integer);\n")
            self.repo.commit("another unmarked migration")
            state = fresh.state
            state["faults"]["fresh_missing"] = 2
            late = self.deploy(state)
            self.assert_done(late)
            self.assertEqual(len([c for c in late.calls if c["tool"] == "ecs-missing-fresh"]) >= 2, True, "MISSING read, then the task")
            self.assertEqual(late.state.get("overlaps", []), [])
            self.assertIn("181_offline_probe_ae.sql", self.applied())

    def test_GH157_af_a_workstation_without_identity_never_names_a_host(self):
        local = {"GITHUB_RUN_ID": None, "FAKE_RUN": "laptop-f"}
        with self.subTest("a workstation's Deploy on a machine with no identity of its own"):
            state = self.production_state()
            state["faults"]["no_machine_identity"] = True
            run = self.deploy(state, local)
            self.assertNotEqual(run.code, 0, run.log)
            self.assertIn("this machine has no identity of its own", run.log)
            self.assertIn("deploy from GitHub Actions", run.log)
            self.assertEqual(self.changed(run), [], "nothing tried, the state's creation included")
            self.assertNotIn(STATE_KEY, run.state["s3"]["buckets"][STATE_BUCKET])
        gone = subprocess.Popen(["sleep", "0"])
        gone.wait()
        with self.subTest("a GitHub run there, a workstation's run in the state under this machine's short name"):
            state = self.held(self.production_state(), f"host:{SHORT}:{gone.pid}:1764100000", 7200)
            state["faults"]["no_machine_identity"] = True
            run = self.deploy(state)
            self.assertNotEqual(run.code, 0, run.log)
            self.assertIn("which this run cannot check", run.log)
            self.assertEqual([c for c in self.changed(run) if c != ["s3api", "put-object"]], [], "nothing changed")
        with self.subTest("a GitHub run there, the state free"):
            state = self.production_state()
            state["faults"]["no_machine_identity"] = True
            run = self.deploy(state)
            self.assert_done(run)
            self.assert_released(run)

    def test_GH157_ag_two_file_spaces_one_machine_identity(self):
        """Two machines of one name and one identity (a clone), each its own lock directory (DEPLOY_LOCK_DIR): a run's
        lock found here and free proves it dead; held, it lives; absent (on the other machine, or here before a restart),
        nothing is proved: only the owner's attestation lets the next Deploy take over, never above a lock still held."""
        first = self.deployed()
        world = self.tmp / f"world-{self.scenarios:02d}.json"
        one, two = (Path(tempfile.mkdtemp(prefix=f"space-{n}-", dir=self.tmp)) for n in ("one", "two"))
        state = first.state
        state["faults"]["pause"] = {"run": "clone-a", "call": ["cloudformation", "deploy"], "stack": "vega-v2-live"}
        world.write_text(json.dumps(state))
        local = {"GITHUB_RUN_ID": None}
        a, a_tmp = self.deploy(None, {**local, "FAKE_RUN": "clone-a", "DEPLOY_LOCK_DIR": str(one)}, background=True, world=world)
        try:
            self.wait_for(a_tmp / "calls.log", '"paused"')
            holder = json.loads(json.loads(world.read_text())["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"])["owner"]
            self.assertRegex(holder, rf"^host:{re.escape(HOST)}:\d+:[0-9a-f]{{32}}$")
            lock = one / f"vega-deploy-{holder.rsplit(':', 1)[1]}.lock"
            self.assertTrue(lock.exists(), "its lock in machine one's directory")
            elsewhere = self.deploy(None, {**local, "FAKE_RUN": "clone-b", "DEPLOY_LOCK_DIR": str(two)}, world=world)
            here = self.deploy(None, {**local, "FAKE_RUN": "clone-c", "DEPLOY_LOCK_DIR": str(one)}, world=world)
            over_held = self.attest(world, holder, one)
        finally:
            os.killpg(a.pid, signal.SIGKILL)  # the whole run on machine one: its shell and its aws
            a.wait(30)
            a.stdout.close()
            a.stderr.close()
        for run in (elsewhere, here):
            self.assertNotEqual(run.code, 0, run.log)
            self.assertEqual([c for c in self.changed(run) if c != ["s3api", "put-object"]], [], "nothing changed")
        self.assertIn(f"another Deploy ({holder}) holds the Deploy state", elsewhere.log)
        self.assertIn("is not in this machine's lock directory", elsewhere.log)
        self.assertIn("nothing here proves it dead", elsewhere.log)
        self.assertIn("is alive on this machine", here.log)
        self.assertNotEqual(over_held.returncode, 0, over_held.stderr)
        self.assertIn(f"its lock {lock} is held", over_held.stderr)
        self.assertNotIn("abandoned", json.loads(json.loads(world.read_text())["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"]))
        # A dead: from machine two still nothing proves it; from machine one its lock is free: taken over.
        still = self.deploy(None, {**local, "FAKE_RUN": "clone-b2", "DEPLOY_LOCK_DIR": str(two)}, world=world)
        self.assertNotEqual(still.code, 0, still.log)
        self.assertIn("nothing here proves it dead", still.log)
        taken = self.deploy(None, {**local, "FAKE_RUN": "clone-c2", "DEPLOY_LOCK_DIR": str(one)}, world=world)
        self.assert_done(taken)
        self.assertIn(f"taking over {holder} (no process of its run lives (its lock {lock} is here and free)", taken.log)
        # A run of this machine before a restart (its lock gone with /tmp): the owner's attestation, then taken over.
        restarted = f"host:{HOST}:4248:{secrets.token_hex(16)}"
        self.change_world(world, lambda w: w["s3"]["buckets"][STATE_BUCKET].update({STATE_KEY: {"body": json.dumps(
            {"version": 1, "owner": restarted, "beat": int(time.time()) - 600, "phase": "running", "before": None, "changed": False,
             "unsafe": False, "migrate": None}), "etag": '"held"'}}))
        refused = self.deploy(None, {**local, "FAKE_RUN": "clone-c3", "DEPLOY_LOCK_DIR": str(one)}, world=world)
        self.assertNotEqual(refused.code, 0, refused.log)
        self.assertIn("nothing here proves it dead", refused.log)
        attested = self.attest(world, restarted, one)
        self.assertEqual(attested.returncode, 0, attested.stderr)
        after = self.deploy(None, {**local, "FAKE_RUN": "clone-c4", "DEPLOY_LOCK_DIR": str(one)}, world=world)
        self.assert_done(after)
        self.assertIn(f"taking over {restarted} (the owner attested it dead", after.log)
        # The owner's attestation from machine two over a run that lives on machine one: written (nothing on machine two
        # shows that lock), but it never stands over a lock still held: machine one's Deploy refuses; A2 dead, taken over.
        self.change_world(world, lambda w: w["faults"].update(pause={"run": "clone-a2", "call": ["cloudformation", "deploy"], "stack": "vega-v2-live"}))
        a2, a2_tmp = self.deploy(None, {**local, "FAKE_RUN": "clone-a2", "DEPLOY_LOCK_DIR": str(one)}, background=True, world=world)
        try:
            self.wait_for(a2_tmp / "calls.log", '"paused"')
            holder2 = json.loads(json.loads(world.read_text())["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"])["owner"]
            lock2 = one / f"vega-deploy-{holder2.rsplit(':', 1)[1]}.lock"
            attested_elsewhere = self.attest(world, holder2, two)
            over_lock = self.deploy(None, {**local, "FAKE_RUN": "clone-c5", "DEPLOY_LOCK_DIR": str(one)}, world=world)
        finally:
            os.killpg(a2.pid, signal.SIGKILL)
            a2.wait(30)
            a2.stdout.close()
            a2.stderr.close()
        self.assertEqual(attested_elsewhere.returncode, 0, attested_elsewhere.stderr)
        self.assertNotEqual(over_lock.code, 0, over_lock.log)
        self.assertIn(f"its lock {lock2} is held", over_lock.log)
        self.assertIn("the owner's attestation does not stand over it", over_lock.log)
        self.assertEqual([c for c in self.changed(over_lock) if c != ["s3api", "put-object"]], [], "nothing changed")
        self.change_world(world, lambda w: w["faults"].pop("pause"))
        last = self.deploy(None, {**local, "FAKE_RUN": "clone-c6", "DEPLOY_LOCK_DIR": str(one)}, world=world)
        self.assert_done(last)
        self.assertIn(f"taking over {holder2} (no process of its run lives (its lock {lock2} is here and free)", last.log)

    # --- GH158: the image named by its inputs --------------------------------------------------------------------------

    def test_GH158_a_b_a_site_edit_rebuilds_only_when_the_image_copies_the_file(self):
        first = self.deployed()
        self.repo.write("dashboard/frontend/src/components/_ci_ignored_probe.jsx", "export default function Probe() { return null; }\n// edit\n")
        self.repo.commit("a component the image does not copy")
        same = self.deploy(first.state)
        self.assert_done(same)
        self.assertEqual(same.identity(), first.identity())
        self.assertEqual((same.built(), same.docker("push")), ([], []))
        self.assertEqual(same.state["services"]["worker"]["replacements"], first.state["services"]["worker"]["replacements"])
        self.repo.write("dashboard/frontend/src/services/format.js", (self.repo.path / "dashboard/frontend/src/services/format.js").read_text() + "\n// edit\n")
        self.repo.commit("a service the image copies")
        changed = self.deploy(same.state)
        self.assert_done(changed)
        self.assertNotEqual(changed.identity(), first.identity())
        self.assertEqual(len(changed.built()), 1)
        self.assertEqual(len(changed.docker("push")), 1)
        self.assertEqual(changed.state["services"]["worker"]["replacements"], first.state["services"]["worker"]["replacements"] + 1)
        self.assertEqual(changed.state["services"]["worker"]["stops"], first.state["services"]["worker"]["stops"])

    def test_GH158_d_same_image_reconciles_counts_and_a_rotated_password(self):
        first = self.deployed()
        stopped = self.deploy(first.state, {"WORKER_DESIRED_COUNT": "0"})
        self.assert_done(stopped)
        w = stopped.state["services"]["worker"]
        self.assertEqual((w["desired"], w["replacements"]), (0, first.state["services"]["worker"]["replacements"]))
        # The workflow's default (keep, GH157-y): the zero asked for stays, nothing started or replaced.
        kept = self.deploy(stopped.state)
        self.assert_done(kept)
        w = kept.state["services"]["worker"]
        self.assertEqual((w["desired"], w["replacements"], w["starts"]), (0, first.state["services"]["worker"]["replacements"], first.state["services"]["worker"]["starts"]))
        # A restart asked for (WORKER_DESIRED_COUNT=1): started once, not replaced.
        started = self.deploy(kept.state, {"WORKER_DESIRED_COUNT": "1"})
        self.assert_done(started)
        w = started.state["services"]["worker"]
        self.assertEqual((w["desired"], w["replacements"], w["starts"]), (1, first.state["services"]["worker"]["replacements"], first.state["services"]["worker"]["starts"] + 1))
        # The collection login's password rotated by the owner: the logins set again, the tasks replaced once.
        state = started.state
        new = "collectROTATED" + "y" * 26
        state["params"]["/vega/v2/password-collect"].update(Value=new, Version=2)
        url = state["params"]["/vega/v2/collect-database-url"]
        url.update(Value=url["Value"].replace(self.passwords["/vega/v2/password-collect"], new), Version=2)
        rotated = self.deploy(state)
        self.assert_done(rotated)
        self.assertEqual(rotated.tasks(), [(["--online"], 0)])
        self.assertEqual(rotated.built(), [])
        self.assertEqual(rotated.state["services"]["worker"]["replacements"], started.state["services"]["worker"]["replacements"] + 1)
        target = urlsplit(sibling(self.db_name))
        with psycopg.connect(urlunsplit(target._replace(netloc=f"vega_v2_collect:{new}@{target.hostname}:{target.port}")), autocommit=True) as c:
            self.assertEqual(c.execute("SELECT current_user").fetchone()[0], "vega_v2_collect")

    def test_GH158_e_a_retry_after_the_push_does_not_build_again(self):
        first = self.deployed()
        self.repo.write("dashboard/frontend/src/services/format.js", (self.repo.path / "dashboard/frontend/src/services/format.js").read_text() + "\n// edit\n")
        self.repo.commit("a new image")
        state = first.state
        state["faults"]["deploy"] = {"vega-v2-api": "fail"}
        failed = self.deploy(state)
        self.assertNotEqual(failed.code, 0)
        self.assertEqual(len(failed.docker("push")), 1)
        failed.state["faults"]["deploy"] = {}
        retry = self.deploy(failed.state)
        self.assert_done(retry)
        self.assertEqual((retry.built(), retry.docker("push")), ([], []))
        self.assertEqual(retry.identity(), failed.identity())


    # --- GH202-e: the checks of step 11b, run for real -------------------------------------------------------------

    def test_GH202_e_the_real_checks_after_a_deploy(self):
        """deploy.sh's steps 11b and 12 run for real (infra/aws/verify-deploy.mjs, then infra/aws/smoke-favourites.mjs, with
        the real Node.js) against one local origin: the release the stand-in package names, the services as the stand-in
        ECS runs them, then the probe on a home that names a player of the week and ten leaders. Step 11b asks
        /api/health alone; every read of /api/read/home-favourites is one the probe printed (three, or four with PR
        #240's visitor's list): never a second favourites read of the Deploy's (FAILURE_MODES_OPTIMISATIONS.md GH202-e)."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node")
        import http.server
        import threading
        import urllib.parse
        release = hashlib.sha256(b"api").hexdigest()
        leaders = [{"playerId": f"p_lead{i:02d}", "teamId": f"t_club{i % 5:02d}"} for i in range(10)]
        club = {row["playerId"]: row["teamId"] for row in leaders}
        week = {"matchId": "m_week01", "date": "2026-11-24"}
        seen = []
        seen_lock = threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                with seen_lock:
                    seen.append(url.path)
                query = urllib.parse.parse_qs(url.query)
                headers = {}
                if url.path == "/api/health":
                    body = {"source": "AWS", "status": "ok", "revision": "7", "release": release}
                elif url.path == "/api/dashboard/manifest":
                    body = {"seasons": [{"id": "2026/2027", "chunks": []}], "defaultSeason": "2026/2027"}
                elif url.path == "/api/read/home":
                    potw = {"playerId": "p_lead00", "teamId": "t_club00", **week}
                    body = {"data": {"potw": potw, "leaders": {"goals": leaders[:6], "assists": leaders[6:]}}, "meta": {"generation": "7"}}
                elif url.path == "/api/read/home-favourites":
                    # As the handler answers: each club followed with strength 1, each other player's club his; each player
                    # in « Vos joueurs » with the week's match.
                    teams = [t for t in query.get("personalTeams", [""])[0].split(",") if t]
                    players = [p for p in query.get("personalPlayers", [""])[0].split(",") if p]
                    favourites = [{"teamId": t, "strength": 1, "reason": "club", "players": [p for p in players if club[p] == t]} for t in teams]
                    favourites += [{"teamId": t, "strength": 2, "reason": "player_club", "players": [p for p in players if club[p] == t]}
                                   for t in sorted({club[p] for p in players} - set(teams))]
                    mine = [{"playerId": p, "teamId": club[p], "next": None, "matches": [week]} for p in players]
                    body = {"data": {"favourites": favourites, "upcoming": [], "yourPlayers": mine, "rules": None,
                                     "period": {"start": "2026-11-23", "end": "2026-11-29", "latest": False}}, "meta": {"generation": "7"}}
                    headers = {"Cache-Control": "private, max-age=0, must-revalidate"}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_address[1]}"
        state = self.production_state()
        state["stacks"]["vega-v2-api"]["outputs"]["ApiOrigin"] = origin
        run = self.deploy(state, {"FAKE_NODE_VERIFY_REAL": node, "FAKE_NODE_REAL": node})
        self.assert_done(run)
        lines = run.out.splitlines()
        step = lines.index(next(l for l in lines if l.startswith("== 11b.")))
        self.assertRegex(lines[step + 1], r"^release: 200 ok, [a-f0-9]{12} served \(try 1 of 24\)$")
        self.assertRegex(lines[step + 2], r"^services: vega-v2-worker 1/1 on vega-v2-worker:\d+, vega-v2-backfill 1/1 on vega-v2-backfill:\d+ \(try 1 of 30\)$")
        self.assertTrue(lines[step + 3].startswith("== 11c."), lines[step + 3])
        self.assertEqual(lines[step + 4], "== 12. The home's personal read (a club, a player, both)")
        printed = [l for l in lines[step + 5:] if re.match(r"^favourites (club|player|both|many) 200 ", l)]
        self.assertGreaterEqual(len(printed), 3, run.out)
        self.assertTrue(all(" checked: " in l for l in printed), printed)
        # Steps 11b (/api/health) and 12 (/api/dashboard/manifest -> /api/read/home -> home-favourites) run in parallel (DEP-W2-3).
        self.assertEqual(seen.count("/api/health"), 1, seen)
        self.assertEqual(
            [p for p in seen if p != "/api/health"],
            ["/api/dashboard/manifest", "/api/read/home", *["/api/read/home-favourites"] * len(printed)],
        )
        self.assertEqual(lines[-1], "done")

    # --- VI-135: the worker alone (DEPLOY_COMPONENTS=worker; failure modes W1-W32 written before these tests) ----------

    WORKER = {"DEPLOY_COMPONENTS": "worker"}

    @staticmethod
    def granted3(state):
        """A copy of `state` whose roles stack holds the worker-only Deploy's grants (DeployGrants 3: the images' pull)."""
        state = json.loads(json.dumps(state))
        state["stacks"]["vega-v2-deploy-roles"]["outputs"]["DeployGrants"] = "3"
        return state

    def worker_only(self, state, extra=None):
        return self.deploy(self.granted3(state), {**self.WORKER, **(extra or {})})

    def worker_edit(self, note):
        """A change of the worker's code alone (a new image, no migration)."""
        path = "backend/vega/__init__.py"
        self.repo.write(path, (self.repo.path / path).read_text() + f"\n# {note}\n")
        return self.repo.commit(note)

    def assert_only_the_worker(self, run, worker, backfill):
        """A worker-only run's footprint (W30): the Deploy state, the image, one update-stack of vega-v2-worker with its
        deployed template and the CloudFormation role; no other stack, no SSM, no task, no package; one check, the
        services' (no origin, no release), on the task definitions the stack names."""
        aws = [c["argv"] for c in run.calls if c["tool"] == "aws"]
        self.assertEqual([a for a in aws if a[:2] == ["cloudformation", "deploy"]], [], "no stack deployed")
        updates = [a for a in aws if a[:2] == ["cloudformation", "update-stack"]]
        self.assertEqual(len(updates), 1, updates)
        self.assertEqual(updates[0][updates[0].index("--stack-name") + 1], "vega-v2-worker")
        self.assertIn("--use-previous-template", updates[0])
        self.assertEqual(updates[0][updates[0].index("--role-arn") + 1], f"arn:aws:iam::{ACCOUNT}:role/vega-v2-cloudformation")
        # The secrets' versions alone (their revision, W33): no value read, nothing written or rotated.
        ssm = [a for a in aws if a[0] == "ssm"]
        self.assertTrue(ssm and all(a[:2] == ["ssm", "get-parameter"] and "--with-decryption" not in a
                                    and a[a.index("--query") + 1] in ("[Parameter.Version,Parameter.LastModifiedDate]", "Parameter.Name") for a in ssm), ssm)
        self.assertEqual([a[:2] for a in aws if a[:2] in (["ecs", "run-task"], ["ecs", "list-tasks"], ["s3", "cp"])], [], "no task, no package")
        self.assertTrue(all(STATE_BUCKET in a for a in aws if a[:2] in (["s3api", "put-object"], ["s3api", "get-object"])), "the Deploy state alone")
        described = {a[a.index("--stack-name") + 1] for a in aws if a[:2] == ["cloudformation", "describe-stacks"]}
        self.assertEqual(described, {"vega-v2-deploy-roles", "vega-v2-worker"})
        self.assertEqual(run.tasks(), [])
        self.assertEqual([c for c in run.calls if c["tool"] == "npm"], [])
        outputs = run.state["stacks"]["vega-v2-worker"]["outputs"]
        expected = f"vega-v2-worker={worker}@{outputs['WorkerTaskDefinition']},vega-v2-backfill={backfill}@{outputs['BackfillTaskDefinition']}"
        self.assertEqual([c["argv"] for c in run.calls if c["tool"] == "node"], [["infra/aws/verify-deploy.mjs", "--services", expected]])
        for name in ("worker", "backfill"):
            self.assertTrue(outputs[f"{name.title()}TaskDefinition"].endswith(f"/vega-v2-{name}:{run.state['services'][name]['revision']}"), name)

    def test_VI135_a_the_workflow_offers_the_worker_alone(self):
        workflow = (SOURCE / ".github/workflows/deploy.yml").read_text()
        block = re.search(r"\n      components:\n((?:        .*\n)+)", workflow)[1]
        self.assertIn("type: choice", block)
        self.assertIn("options: ['all', 'api', 'worker', 'alerts', 'auto']", block)
        self.assertIn("default: 'auto'", block)
        self.assertIn("DEPLOY_COMPONENTS: ${{ inputs.components }}", workflow)
        # The same production environment and the same queue as every Deploy.
        self.assertRegex(workflow, r"\nconcurrency:\n  group: vega-v2-deploy\n  cancel-in-progress: false\n")
        self.assertIn("\n    environment: v2-production\n", workflow)
        self.assertIn("WORKER_DESIRED_COUNT: ${{ inputs.worker_desired_count }}", workflow)
        # Full history fetched unconditionally so latest-green main ancestor resolution and git archive work in every component mode.
        self.assertIn("fetch-depth: 0", workflow)
        # BuildKit GHA layer cache wired into deploy workflow.
        self.assertIn("docker/setup-buildx-action@v3", workflow)
        self.assertIn("DEPLOY_BUILDX_CACHE: type=gha,scope=worker", workflow)

    def test_VI135_b_the_worker_alone_its_image_a_no_op_and_its_counts(self):
        """a full Deploy named so (all), the worker alone on the same commit (nothing built, read
        or updated, checked), then on a new image (one update, ImageTag alone given, every other parameter kept, both
        services replaced once, the tasks' image and the base untouched), again (nothing to update, checked), then the
        count changes in full Deploy and a backfill at 0 kept."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node")
        real = {"FAKE_NODE_VERIFY_REAL": node}
        first = self.deployed(self.granted3(self.production_state()), {"DEPLOY_COMPONENTS": "all"})
        self.assert_done(first)
        self.assertTrue({"vega-v2-live", "vega-v2-api", "vega-v2-alerts"} <= {a[a.index("--stack-name") + 1] for a in first.aws("cloudformation", "deploy")})
        image, applied = first.identity(), self.applied()
        with self.subTest("the same commit: the same image everywhere"):
            same = self.worker_only(first.state, real)
            self.assert_done(same)
            self.assertEqual(same.identity(), image)
            self.assertEqual((same.built(), same.docker("push"), same.docker("pull"), same.docker("create")), ([], [], [], []))
            self.assertIn("nothing to update", same.out)
            self.assertEqual(same.state["services"], first.state["services"])
            self.assert_only_the_worker(same, 1, 1)
            self.assertRegex(same.out, r"(?m)^services: vega-v2-worker 1/1 on vega-v2-worker:\d+, vega-v2-backfill 1/1 on vega-v2-backfill:\d+ \(try 1 of 30\)$")
            self.assert_released(same)
        self.worker_edit("VI-135: a worker change")
        run = self.worker_only(same.state, real)
        self.assert_done(run)
        candidate = run.identity()
        self.assertNotIn(candidate, (None, image))
        self.assertEqual((len(run.built()), len(run.docker("push"))), (1, 1))
        # Both images read once each, never started: pulled, created, copied, removed.
        self.assertEqual(sorted(c["argv"][-1].rsplit(":", 1)[1] for c in run.docker("pull")), sorted([candidate, image]))
        self.assertEqual((len(run.docker("create")), len(run.docker("cp")), len(run.docker("rm"))), (2, 2, 2))
        self.assertEqual([c for c in run.calls if c["tool"] == "docker" and c["argv"][:1] in (["run"], ["start"])], [])
        self.assertIn(f"ImageTag and TaskImageTag {image[:12]}: the same files", run.out)
        # One update of the worker stack: ImageTag alone given, every other parameter kept (TaskImageTag pinned).
        self.assertEqual([(kind, given) for _, kind, given in run.worker_changes()], [("update-stack", {"ImageTag": candidate})])
        before = same.state["stacks"]["vega-v2-worker"]
        self.assertEqual(run.state["stacks"]["vega-v2-worker"]["parameters"], {**before["parameters"], "ImageTag": candidate})
        self.assertEqual(run.state["stacks"]["vega-v2-worker"]["template_sha"], before["template_sha"])
        self.assertEqual(run.state.get("resets", []), [])
        for name in ("worker", "backfill"):
            s, b = run.state["services"][name], same.state["services"][name]
            self.assertEqual((s["image"], s["desired"], s["revision"], s["replacements"], s["stops"], s["starts"]),
                             (candidate, b["desired"], b["revision"] + 1, b["replacements"] + 1, b["stops"], b["starts"]), name)
        self.assertEqual(run.state["stacks"]["vega-v2-worker"]["outputs"]["MigrationTaskDefinition"], before["outputs"]["MigrationTaskDefinition"])
        self.assertEqual(run.state["taskdefs"], same.state["taskdefs"], "no migrate task definition for the candidate")
        self.assert_only_the_worker(run, 1, 1)
        self.assertRegex(run.out, r"(?m)^services: vega-v2-worker 1/1 on vega-v2-worker:\d+, vega-v2-backfill 1/1 on vega-v2-backfill:\d+ \(try 1 of 30\)$")
        self.assertEqual(self.applied(), applied, "no migration")
        self.assert_released(run)
        with self.subTest("the same commit again: nothing to update, checked"):
            again = self.worker_only(run.state, real)
            self.assert_done(again)
            self.assertEqual((again.built(), again.docker("push")), ([], []))
            self.assertIn("nothing to update", again.out)
            self.assertEqual(again.state["services"], run.state["services"])
            self.assert_only_the_worker(again, 1, 1)
        denied_stop = self.worker_only(run.state, {**real, "WORKER_DESIRED_COUNT": "0"})
        self.assertNotEqual(denied_stop.code, 0, denied_stop.log)
        self.assertIn("full Deploy to change the worker count", denied_stop.log)
        self.assertEqual(denied_stop.worker_changes(), [])
        self.assert_released(denied_stop)
        stopped = self.deploy(run.state, {"WORKER_DESIRED_COUNT": "0"})
        self.assert_done(stopped)
        self.assertEqual(stopped.state["stacks"]["vega-v2-alerts"]["parameters"]["WatchWorker"], "false")
        kept = self.worker_only(stopped.state, {**real, "WORKER_DESIRED_COUNT": "0"})
        self.assert_done(kept)
        self.assertEqual(kept.state["services"], stopped.state["services"])
        self.assert_only_the_worker(kept, 0, 1)
        denied_start = self.worker_only(kept.state, {**real, "WORKER_DESIRED_COUNT": "1"})
        self.assertNotEqual(denied_start.code, 0, denied_start.log)
        self.assertEqual(denied_start.worker_changes(), [])
        self.assert_released(denied_start)
        started = self.deploy(kept.state, {"WORKER_DESIRED_COUNT": "1"})
        self.assert_done(started)
        self.assertEqual(started.state["stacks"]["vega-v2-alerts"]["parameters"]["WatchWorker"], "true")
        # A backfill at 0 (history collected) stays at 0: never given, checked at 0.
        state = json.loads(json.dumps(started.state))
        state["stacks"]["vega-v2-worker"]["parameters"]["BackfillDesiredCount"] = "0"
        state["services"]["backfill"]["desired"] = 0
        self.worker_edit("VI-135: another worker change")
        quiet = self.worker_only(state, real)
        self.assert_done(quiet)
        self.assertEqual(quiet.state["stacks"]["vega-v2-worker"]["parameters"]["BackfillDesiredCount"], "0")
        self.assertEqual((quiet.state["services"]["backfill"]["desired"], quiet.state["services"]["backfill"]["starts"]), (0, state["services"]["backfill"]["starts"]))
        self.assert_only_the_worker(quiet, 1, 0)

    def test_VI135_c_what_the_worker_alone_refuses_before_any_change(self):
        """each refused before anything changes; the Deploy state as it was found (released, or
        never written); what a full Deploy left (services it stopped, a migrate task not settled) stays for the next full
        Deploy, which then restores the saved counts."""
        first = self.deployed()
        image = first.identity()
        base = self.granted3(first.state)
        digest = base["stacks"]["vega-v2-worker"]["parameters"]["TemplateDigest"]

        def left(state, **fields):
            state = json.loads(json.dumps(state))
            doc = {"version": 1, "owner": None, "beat": int(time.time()) - 600, "phase": "idle", "before": None, "changed": False,
                   "unsafe": False, "migrate": None, **fields}
            state["s3"]["buckets"][STATE_BUCKET][STATE_KEY] = {"body": json.dumps(doc), "etag": '"left"'}
            return state

        def changed(state, change):
            state = json.loads(json.dumps(state))
            change(state)
            return state

        def stopped_by_a_full_deploy(state):
            for name in ("worker", "backfill"):
                state["services"][name]["desired"] = 0
            state["stacks"]["vega-v2-worker"]["parameters"].update(DesiredCount="0", BackfillDesiredCount="0")

        def no_stack(state):
            del state["stacks"]["vega-v2-worker"]
            state["ecr"]["repository"] = False

        migrate = {"token": "vm-1764000000-9", "phase": "asked", "taskdef": f"arn:aws:ecs:us-east-2:{ACCOUNT}:task-definition/vega-v2-migrate:1",
                   "command": "full", "sg": "sg-0worker", "asked": int(time.time()) - 60}
        held = self.held(json.loads(json.dumps(base)), "gh-555-1", 300)
        held["github"] = {"555-1": "in_progress"}
        cases = [
            # (name, world, environment, what the log says, what the refusal precedes: inputs, grants, state)
            ("an unknown mode", base, {"DEPLOY_COMPONENTS": "bogus"}, "DEPLOY_COMPONENTS is all, api, worker, alerts or auto", "inputs"),
            ("the archive import asked", base, {"IMPORT_ARCHIVES": "true"}, "IMPORT_ARCHIVES=true", "inputs"),
            ("a backfill count given", base, {"BACKFILL_DESIRED_COUNT": "1"}, "BACKFILL_DESIRED_COUNT", "inputs"),
            ("the roles stack before VI-135", changed(base, lambda s: s["stacks"]["vega-v2-deploy-roles"]["outputs"].update(DeployGrants="2")), {},
             "DeployGrants is not 3", "grants"),
            ("the roles stack before the workload boundary", changed(base, lambda s: s["stacks"]["vega-v2-deploy-roles"]["outputs"].pop("WorkloadBoundary")), {},
             "its output WorkloadBoundary is not the policy vega-v2-workload-boundary", "grants"),
            ("another run holds the state", held, {}, "another Deploy (gh-555-1) holds the Deploy state", "held"),
            ("no worker stack (a first install)", changed(base, no_stack), {}, "the stack vega-v2-worker does not exist (a first install)", "state"),
            ("a stack CloudFormation cannot update", changed(base, lambda s: s["stacks"]["vega-v2-worker"].update(status="UPDATE_ROLLBACK_FAILED")), {},
             "the stack vega-v2-worker is UPDATE_ROLLBACK_FAILED", "state"),
            ("a template the stack does not record", changed(base, lambda s: s["stacks"]["vega-v2-worker"]["parameters"].update(TemplateDigest="")), {},
             "names no TemplateDigest", "state"),
            ("another template", changed(base, lambda s: s["stacks"]["vega-v2-worker"]["parameters"].update(TemplateDigest="0" * 64)), {},
             "is not the candidate's infra/aws/worker.yaml", "state"),
            ("no pinned task image", changed(base, lambda s: s["stacks"]["vega-v2-worker"]["parameters"].update(TaskImageTag="")), {},
             "TaskImageTag is empty", "state"),
            # the owner rotated a password in SSM; only a full Deploy's migrate task sets the login to it.
            ("a secret rotated since the last full Deploy", changed(base, lambda s: s["params"]["/vega/v2/collect-database-url"].update(Version=2)), {},
             "SecretsRevision", "state"),
            ("services a full Deploy stopped", left(changed(base, stopped_by_a_full_deploy), phase="stopped",
                                                    before={"worker": 1, "backfill": 1, "image": image, "digest": digest}), {},
             "stopped by a full Deploy (saved: worker 1, backfill 1)", "state"),
            ("a migrate task not settled", left(base, phase="running", migrate=migrate), {}, "the migrate task vm-1764000000-9", "state"),
        ]
        results = {}
        for name, world, extra, says, before in cases:
            with self.subTest(name):
                # The state the full Deploy released (idle), or the one the case left.
                given = json.loads(world["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"])
                run = self.deploy(world, {**self.WORKER, **extra})
                results[name] = run
                self.assertNotEqual(run.code, 0, run.log)
                self.assertNotIn("done", run.out.splitlines())
                self.assertIn(says, run.log)
                if name != "an unknown mode":  # an input's own check, as WORKER_DESIRED_COUNT's
                    self.assertIn("nothing is changed", run.log.lower())
                self.assertEqual([c for c in self.changed(run) if c != ["s3api", "put-object"]], [], "nothing changed but the state")
                self.assertEqual((run.docker("build"), run.docker("pull")), ([], []), "refused before the image")
                self.assertEqual(run.state["stacks"].get("vega-v2-worker"), world["stacks"].get("vega-v2-worker"))
                self.assertEqual(run.state["services"], world["services"])
                if before == "inputs":
                    self.assertEqual([c for c in run.calls if c["tool"] == "aws"], [], "no AWS call")
                elif before == "grants":
                    self.assertEqual(self.state_writes(run), [], "the state never written")
                elif before == "held":
                    self.assertTrue(all("--if-none-match" in c["argv"] for c in self.state_writes(run)), "only the refused creation")
                    self.assertEqual(run.deploy_state()["owner"], "gh-555-1")
                else:
                    # Taken, then released as it was found: never restored, never reset (W31).
                    doc = run.deploy_state()
                    self.assertIsNone(doc["owner"], doc)
                    fields = ("phase", "before", "changed", "unsafe", "migrate")
                    self.assertEqual({k: doc.get(k) for k in fields}, {k: given.get(k) for k in fields}, "kept as it was")
        self.assertEqual(results["a migrate task not settled"].aws("ecs", "list-tasks"), [], "settled by a full Deploy, never here")
        self.assertNotIn("restoring them", results["services a full Deploy stopped"].log)
        # What the full Deploy left is the next full Deploy's: it restores the saved counts once its migrations succeed.
        full = self.deploy(results["services a full Deploy stopped"].state)
        self.assert_done(full)
        params = full.state["stacks"]["vega-v2-worker"]["parameters"]
        self.assertEqual((params["DesiredCount"], params["BackfillDesiredCount"]), ("1", "1"))
        self.assert_released(full)

    def test_VI135_d_the_candidate_s_migration_files_are_those_of_both_deployed_images(self):
        """the candidate's migration files (core, account, Panna) against the services' image (ImageTag) and the
        tasks' (TaskImageTag), read from the images: a Panna file dropped, an account file changed, an image the role
        cannot pull, then a TaskImageTag an interrupted full Deploy advanced alone (its online migration applied, its
        final update failed): either reference alone would let one of the two candidates through."""
        first = self.deployed()
        image = first.identity()
        start = self.repo.head

        def refused(run, says, against):
            self.assertNotEqual(run.code, 0, run.log)
            self.assertNotIn("done", run.out.splitlines())
            self.assertIn(says, run.log)
            self.assertIn(against, run.log)
            self.assertEqual(run.worker_changes(), [], "the worker stack unchanged")
            self.assertEqual(run.aws("cloudformation", "update-stack"), [])
            self.assertEqual(run.tasks(), [])
            self.assertEqual([c for c in run.calls if c["tool"] == "node"], [], "nothing checked as deployed")
            self.assert_released(run)

        with self.subTest("a Panna migration dropped"):
            self.repo.remove("backend/panna/sql/004_panna_canonical.sql")
            self.repo.commit("a Panna migration dropped")
            run = self.worker_only(first.state)
            refused(run, "removes panna/004_panna_canonical.sql", f"ImageTag and TaskImageTag {image[:12]}: not the candidate's")
            self.assertEqual(len(run.docker("push")), 1, "pushed, then compared")
            self.assertIn("the candidate's migration files are not those of the deployed images", run.log)
            self.repo.checkout(start)
        with self.subTest("an account migration changed"):
            path = "backend/account/sql/003_granted_levels.sql"
            self.repo.write(path, (self.repo.path / path).read_text() + "\n-- VI-135: one more line\n")
            self.repo.commit("an account migration changed")
            refused(self.worker_only(first.state), "changes account/003_granted_levels.sql", f"ImageTag and TaskImageTag {image[:12]}")
            self.repo.checkout(start)
        with self.subTest("the migrate entry point changed"):
            path = "backend/vega/migrate.py"
            self.repo.write(path, (self.repo.path / path).read_text() + "\n# A changed migrate entry point\n")
            self.repo.commit("a changed migrate entry point")
            run = self.worker_only(first.state)
            refused(run, "changes runtime/vega/migrate.py", f"ImageTag and TaskImageTag {image[:12]}")
            self.repo.checkout(start)
        with self.subTest("an image the role cannot pull"):
            self.worker_edit("VI-135: pull refused")
            state = self.granted3(first.state)
            state["denied"] = ["ecr:GetDownloadUrlForLayer"]
            run = self.worker_only(state)
            refused(run, "could not be read", "ecr:GetDownloadUrlForLayer")
            self.assertNotIn("the same files", run.log)
            self.repo.checkout(start)
        self.repo.write("backend/sql/180_online_probe.sql", "-- A probe of VI-135.\n-- vega:online\nCREATE TABLE ops.online_probe (id integer);\n")
        with_probe = self.repo.commit("a marked migration")
        state = json.loads(json.dumps(first.state))
        state["faults"]["deploy"] = {"vega-v2-worker": "fail"}
        interrupted = self.deploy(state)
        self.assertNotEqual(interrupted.code, 0, interrupted.log)
        self.assertEqual(interrupted.tasks(), [(["--online"], 0)])
        self.assertIn("180_online_probe.sql", self.applied())
        pinned = interrupted.identity()
        params = interrupted.state["stacks"]["vega-v2-worker"]["parameters"]
        self.assertEqual((params["ImageTag"], params["TaskImageTag"]), (image, pinned), "TaskImageTag advanced alone")
        advanced = interrupted.state
        advanced["faults"].pop("deploy")
        with self.subTest("the services' migration files, not the tasks'"):
            self.repo.checkout(start)
            self.worker_edit("VI-135: on the services' files")
            run = self.worker_only(advanced)
            refused(run, "removes core/180_online_probe.sql", f"TaskImageTag {pinned[:12]}: not the candidate's")
            self.assertIn(f"ImageTag {image[:12]}: the same files", run.log)
        with self.subTest("the tasks' migration files, not the services'"):
            self.repo.checkout(with_probe)
            self.worker_edit("VI-135: on the tasks' files")
            run = self.worker_only(advanced)
            refused(run, "adds core/180_online_probe.sql", f"ImageTag {image[:12]}: not the candidate's")
            self.assertIn(f"TaskImageTag {pinned[:12]}: the same files", run.log)

    def test_VI135_e_no_done_without_the_checks_and_no_second_update_on_a_retry(self):
        """the update's answer lost after CloudFormation applied it: no check claimed, no done, the state
        released; the retry finds nothing to update, checks, done: one replacement in all. A failed check after an
        update: no done, the stack keeps the candidate; the retry updates nothing and checks again."""
        first = self.deployed()
        self.worker_edit("VI-135: lost answer")
        state = self.granted3(first.state)
        state["faults"]["update-stack"] = {"vega-v2-worker": "applied-lost"}
        lost = self.worker_only(state)
        self.assertNotEqual(lost.code, 0, lost.log)
        self.assertIn("applied-lost", [c["tool"] for c in lost.calls])
        self.assertNotIn("done", lost.out.splitlines())
        self.assertIn("its outcome is CloudFormation's", lost.log)
        self.assertEqual([c for c in lost.calls if c["tool"] == "node"], [], "no check after an outcome not known")
        candidate = lost.identity()
        self.assertEqual(lost.state["stacks"]["vega-v2-worker"]["parameters"]["ImageTag"], candidate, "applied")
        self.assert_released(lost)
        retry = self.worker_only(lost.state)
        self.assert_done(retry)
        self.assertEqual((retry.built(), retry.docker("push")), ([], []))
        self.assertIn("nothing to update", retry.out)
        for name in ("worker", "backfill"):
            s, b = retry.state["services"][name], first.state["services"][name]
            self.assertEqual((s["image"], s["revision"], s["replacements"]), (candidate, b["revision"] + 1, b["replacements"] + 1), name)
        self.assert_only_the_worker(retry, 1, 1)
        self.worker_edit("VI-135: a check that fails")
        failed = self.worker_only(retry.state, {"FAKE_NODE_FAIL": "infra/aws/verify-deploy.mjs"})
        self.assertNotEqual(failed.code, 0, failed.log)
        self.assertNotIn("done", failed.out.splitlines())
        self.assertIn("FAILED the checks", failed.log)
        newer = failed.identity()
        self.assertEqual(failed.state["stacks"]["vega-v2-worker"]["parameters"]["ImageTag"], newer, "the stack keeps the candidate")
        self.assert_released(failed)
        checked = self.worker_only(failed.state)
        self.assert_done(checked)
        self.assertEqual(checked.state["services"], failed.state["services"], "nothing replaced twice")
        self.assertIn("nothing to update", checked.out)

    def test_VI135_f_one_deploy_at_a_time_whatever_its_components(self):
        """a worker-only run holds the Deploy state as a full Deploy does: a full Deploy started meanwhile stops
        before any change; a worker-only run whose state another run takes over during its push stops before its update."""
        first = self.deployed()
        self.worker_edit("VI-135: held")
        world = self.tmp / f"world-{self.scenarios:02d}.json"
        state = self.granted3(first.state)
        state["faults"]["pause"] = {"run": "8300", "call": ["cloudformation", "update-stack"], "stack": "vega-v2-worker"}
        world.write_text(json.dumps(state))
        a, a_tmp = self.deploy(None, {**self.WORKER, "GITHUB_RUN_ID": "8300"}, background=True, world=world)
        try:
            self.wait_for(a_tmp / "calls.log", '"paused"')
            b = self.deploy(None, {"GITHUB_RUN_ID": "8400"}, world=world)
        finally:
            a_run = self.resumed(a, a_tmp, world)
        self.assertNotEqual(b.code, 0, b.log)
        self.assertIn("another Deploy (gh-8300-1) holds the Deploy state", b.log)
        self.assertEqual([c for c in self.changed(b) if c != ["s3api", "put-object"]], [], "the full Deploy changed nothing")
        self.assert_done(a_run)
        self.assertEqual(len(a_run.worker_changes()), 1)
        self.worker_edit("VI-135: taken over during the push")
        state = json.loads(json.dumps(a_run.state))
        state["faults"].pop("pause")
        state["faults"]["steal_on_push"] = "gh-999-1"
        run = self.worker_only(state)
        self.assertNotEqual(run.code, 0, run.log)
        stolen = run.index(lambda c: c["tool"] == "steal")
        self.assertIsNotNone(stolen, "the state was taken over during the push")
        self.assertEqual(self.changes_after(run, stolen), [], "nothing changed after the takeover")
        self.assertEqual(run.worker_changes(), [])
        doc = run.deploy_state()
        self.assertEqual((doc["owner"], doc["phase"]), ("gh-999-1", "running"), "the other run's, not released")


    def test_VI135_g_worker_requires_only_its_referenced_inputs(self):
        first = self.deployed(self.granted3(self.production_state()))
        with self.subTest("release bucket"):
            state = json.loads(json.dumps(first.state))
            state["s3"]["buckets"].pop(RELEASES)
            run = self.worker_only(state)
            self.assert_done(run)
            self.assertFalse(any(RELEASES in args for args in run.aws("s3api", "head-bucket")))
        with self.subTest("provider key file"):
            run = self.worker_only(first.state, {"PITCHAPI_API_KEY_FILE": str(self.tmp / "missing")})
            self.assert_done(run)
        with self.subTest("unreferenced optional parameter"):
            state = json.loads(json.dumps(first.state))
            state["params"]["/vega/v2/odds-api-key"] = {"Type": "SecureString", "Value": "unused-test-key"}
            run = self.worker_only(state)
            self.assert_done(run)
            self.assertFalse(any("/vega/v2/odds-api-key" in args for args in run.aws("ssm", "get-parameter")))
        with self.subTest("workstation time zone after a hosted full deploy"):
            state = json.loads(json.dumps(first.state))
            state["faults"]["ssm_local_timestamp"] = True
            run = self.worker_only(state, {"TZ": "Europe/Paris"})
            self.assert_done(run)
        with self.subTest("changed required parameter reference"):
            state = json.loads(json.dumps(first.state))
            name = "/vega/v2/alternate-collect-database-url"
            state["params"][name] = {**state["params"]["/vega/v2/collect-database-url"], "Version": 2}
            state["stacks"]["vega-v2-worker"]["parameters"]["CollectUrlParameter"] = name
            run = self.worker_only(state)
            self.assertNotEqual(run.code, 0, run.log)
            self.assertIn("SecretsRevision", run.log)
            self.assertEqual(run.worker_changes(), [])
            self.assert_released(run)

    def test_VI135_h_worker_does_not_reexec_an_older_deploy_script(self):
        path = self.repo.path / "infra/aws/deploy.sh"
        current = path.read_text()
        self.repo.write("infra/aws/deploy.sh", "#!/usr/bin/env bash\necho legacy-deploy-executed\n")
        legacy = self.repo.commit("legacy deploy without a component selector")
        self.repo.write("infra/aws/deploy.sh", current)
        self.repo.commit("deploy with a component selector")
        for requested in ("api", "worker", "alerts", "auto", "invalid"):
            with self.subTest(components=requested):
                run = self.deploy(self.production_state(), {
                    "IMAGE_TAG": legacy,
                    "DEPLOY_COMPONENTS": requested,
                })
                self.assertNotEqual(run.code, 0, run.log)
                self.assertNotIn("legacy-deploy-executed", run.log)
                self.assertEqual(run.calls, [])
        all_mode = self.deploy(self.production_state(), {"IMAGE_TAG": legacy, "DEPLOY_COMPONENTS": "all"})
        self.assertEqual(all_mode.code, 0, all_mode.log)
        self.assertIn("legacy-deploy-executed", all_mode.out)

    # --- VI-135 (GH #195 / GH #297): api, alerts and auto component modes (written before the implementation) --------

    def assert_only_the_api(self, run):
        aws = [c["argv"] for c in run.calls if c["tool"] == "aws"]
        deployed = [a[a.index("--stack-name") + 1] for a in aws if a[:2] == ["cloudformation", "deploy"]]
        self.assertEqual(deployed, ["vega-v2-waf", "vega-v2-api", "vega-v2-edge-logs"])
        self.assertEqual([a for a in aws if a[:2] == ["cloudformation", "update-stack"]], [])
        self.assertEqual(run.docker("build") + run.docker("push") + run.docker("pull"), [])
        self.assertEqual(run.tasks(), [])
        self.assertEqual([a[:2] for a in aws if a[:2] in (["ecs", "run-task"], ["ecs", "list-tasks"], ["ssm", "put-parameter"])], [])
        nodes = [c["argv"][0] for c in run.calls if c["tool"] == "node"]
        self.assertEqual(sorted(nodes), sorted(["infra/aws/verify-deploy.mjs", "infra/aws/smoke-public-reads.mjs", "infra/aws/smoke-favourites.mjs"]))
        verify_argv = next(c["argv"] for c in run.calls if c["tool"] == "node" and c["argv"][0] == "infra/aws/verify-deploy.mjs")
        self.assertIn("--release", verify_argv)
        self.assertNotIn("--services", verify_argv)

    def assert_only_the_alerts(self, run):
        aws = [c["argv"] for c in run.calls if c["tool"] == "aws"]
        deployed = [a[a.index("--stack-name") + 1] for a in aws if a[:2] == ["cloudformation", "deploy"]]
        self.assertEqual(sorted(deployed), ["vega-v2-alerts", "vega-v2-alerts-edge"])
        self.assertEqual([a for a in aws if a[:2] == ["cloudformation", "update-stack"]], [])
        self.assertEqual(run.docker("build") + run.docker("push") + run.docker("pull"), [])
        self.assertEqual(run.tasks(), [])
        self.assertEqual([c for c in run.calls if c["tool"] in ("npm", "node")], [])
        self.assertEqual([a[:2] for a in aws if a[:2] in (["s3", "cp"], ["ecs", "run-task"], ["ssm", "put-parameter"])], [])

    def test_VI135_i_api_only_deploy_and_guards(self):
        first = self.deployed()  # DeployGrants=2: api mode does not need ECR pull (DeployGrants 3)
        self.repo.write("backend/api/src/routes/system.mjs", (self.repo.path / "backend/api/src/routes/system.mjs").read_text() + "\n// VI-135 api edit\n")
        self.repo.commit("api-only edit")
        run = self.deploy(first.state, {"DEPLOY_COMPONENTS": "api", "WAF_MODE": "Count", "PITCHAPI_API_KEY_FILE": str(self.tmp / "missing")})
        self.assert_done(run)
        self.assert_only_the_api(run)
        self.assertEqual(run.state["services"], first.state["services"], "worker and backfill untouched")
        self.assertEqual(run.deploy_state()["deployed"]["api"], self.repo.head)
        self.assert_released(run)
        # Refuses non-API inputs before any AWS call.
        for label, extra in (("archives", {"IMPORT_ARCHIVES": "true"}), ("worker count", {"WORKER_DESIRED_COUNT": "0"}),
                             ("backfill count", {"BACKFILL_DESIRED_COUNT": "1"})):
            with self.subTest(refused_input=label):
                bad = self.deploy(run.state, {"DEPLOY_COMPONENTS": "api", **extra})
                self.assertNotEqual(bad.code, 0, bad.log)
                self.assertEqual([c for c in bad.calls if c["tool"] == "aws"], [])
        # Refuses on first install (missing vega-v2-api stack), missing deployed.sql_sha baseline (fail-closed), and SQL diff.
        no_api = json.loads(json.dumps(run.state))
        del no_api["stacks"]["vega-v2-api"]
        bad_first = self.deploy(no_api, {"DEPLOY_COMPONENTS": "api"})
        self.assertNotEqual(bad_first.code, 0, bad_first.log)
        self.assertIn("vega-v2-api does not exist", bad_first.log)
        self.assert_released(bad_first)
        no_sql_sha = json.loads(json.dumps(run.state))
        doc = json.loads(no_sql_sha["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"])
        doc.pop("deployed", None)
        no_sql_sha["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"] = json.dumps(doc)
        bad_baseline = self.deploy(no_sql_sha, {"DEPLOY_COMPONENTS": "api"})
        self.assertNotEqual(bad_baseline.code, 0, bad_baseline.log)
        self.assertIn("no SQL migration digest", bad_baseline.log)
        self.assertEqual(bad_baseline.aws("cloudformation", "deploy"), [])
        self.assert_released(bad_baseline)
        # Refuses when SQL migration files changed since the last full Deploy.
        self.repo.write("backend/sql/199_api_only_guard.sql", "-- vega:online\nSELECT 1;\n")
        self.repo.commit("add sql migration")
        bad_sql = self.deploy(run.state, {"DEPLOY_COMPONENTS": "api"})
        self.assertNotEqual(bad_sql.code, 0, bad_sql.log)
        self.assertIn("migration files differ", bad_sql.log)
        self.assertEqual(bad_sql.aws("cloudformation", "deploy"), [])
        self.assert_released(bad_sql)

    def test_VI135_j_alerts_only_deploy_preserves_stack_state_and_guards(self):
        first = self.deployed(self.production_state(), {"WORKER_DESIRED_COUNT": "0", "BACKFILL_DESIRED_COUNT": "1", "LIVE_PROVIDER": "pitchapi"})
        self.assertEqual(first.state["stacks"]["vega-v2-alerts"]["parameters"]["WatchWorker"], "false")
        self.assertEqual(first.state["stacks"]["vega-v2-alerts"]["parameters"]["WatchBackfill"], "true")
        self.assertEqual(first.state["stacks"]["vega-v2-alerts"]["parameters"]["WatchLive"], "true")
        # Alerts-only deploy without WORKER_DESIRED_COUNT/BACKFILL_DESIRED_COUNT/LIVE_PROVIDER preserves all deployed flags!
        run = self.deploy(first.state, {"DEPLOY_COMPONENTS": "alerts", "PITCHAPI_API_KEY_FILE": str(self.tmp / "missing")})
        self.assert_done(run)
        self.assert_only_the_alerts(run)
        params = run.state["stacks"]["vega-v2-alerts"]["parameters"]
        self.assertEqual((params["WatchWorker"], params["WatchBackfill"], params["WatchLive"]), ("false", "true", "true"))
        self.assertEqual(run.state["stacks"]["vega-v2-alerts-edge"]["parameters"]["DistributionId"], "E2NNDNWK491L8W")
        self.assertEqual(run.deploy_state()["deployed"]["alerts"], self.repo.head)
        self.assert_released(run)
        # Refuses non-alerts inputs before any AWS call.
        for label, extra in (("waf", {"WAF_MODE": "Count"}), ("archives", {"IMPORT_ARCHIVES": "true"}),
                             ("worker count", {"WORKER_DESIRED_COUNT": "1"}), ("backfill", {"BACKFILL_DESIRED_COUNT": "0"})):
            with self.subTest(refused_input=label):
                bad = self.deploy(run.state, {"DEPLOY_COMPONENTS": "alerts", **extra})
                self.assertNotEqual(bad.code, 0, bad.log)
                self.assertEqual([c for c in bad.calls if c["tool"] == "aws"], [])

    def test_VI135_k_auto_component_selection_and_safe_fallback(self):
        first = self.deployed(self.granted3(self.production_state()), {"DEPLOY_COMPONENTS": "all"})
        self.assert_done(first)
        state = first.state
        with self.subTest("docs-only commit is a clean no-op"):
            self.repo.write("infra/aws/README.md", (self.repo.path / "infra/aws/README.md").read_text() + "\n<!-- auto noop -->\n")
            self.repo.commit("docs only")
            noop = self.deploy(state, {"DEPLOY_COMPONENTS": "auto"})
            self.assert_done(noop)
            self.assertIn("no backend component changed", noop.out)
            self.assertEqual(noop.aws("cloudformation", "deploy"), [])
            self.assertEqual(noop.aws("cloudformation", "update-stack"), [])
            self.assert_released(noop)
            state = noop.state
        with self.subTest("api-only commit selects api"):
            self.repo.write("backend/api/src/routes/system.mjs", (self.repo.path / "backend/api/src/routes/system.mjs").read_text() + "\n// auto api\n")
            commit_a = self.repo.commit("auto api edit")
            api_run = self.deploy(state, {"DEPLOY_COMPONENTS": "auto"})
            self.assert_done(api_run)
            self.assertIn("deploy: auto: selected api", api_run.out)
            self.assert_only_the_api(api_run)
            self.assert_released(api_run)
            state = api_run.state
        with self.subTest("failed partial deploy reverted to prior commit is reconciled by auto (Codex P2 on PR #300)"):
            self.repo.write("backend/api/src/routes/system.mjs", (self.repo.path / "backend/api/src/routes/system.mjs").read_text() + "\n// broken api B\n")
            self.repo.commit("broken api B")
            failed_b = self.deploy(state, {"DEPLOY_COMPONENTS": "api", "FAKE_NODE_FAIL": "infra/aws/verify-deploy.mjs"})
            self.assertNotEqual(failed_b.code, 0, failed_b.log)
            self.assert_released(failed_b)
            # Revert to commit A (same commit as before B): auto must NOT skip; it must redeploy api to restore A.
            self.repo.checkout(commit_a)
            reconciled = self.deploy(failed_b.state, {"DEPLOY_COMPONENTS": "auto"})
            self.assert_done(reconciled)
            self.assertIn("deploy: auto: selected api", reconciled.out)
            self.assert_only_the_api(reconciled)
            self.assertEqual(reconciled.deploy_state()["deployed"]["api"], commit_a)
            self.assert_released(reconciled)
            state = reconciled.state
        with self.subTest("alerts-only commit selects alerts"):
            self.repo.write("infra/aws/alerts.yaml", (self.repo.path / "infra/aws/alerts.yaml").read_text() + "\n# auto alerts\n")
            self.repo.commit("auto alerts edit")
            alerts_run = self.deploy(state, {"DEPLOY_COMPONENTS": "auto"})
            self.assert_done(alerts_run)
            self.assertIn("deploy: auto: selected alerts", alerts_run.out)
            self.assert_only_the_alerts(alerts_run)
            self.assert_released(alerts_run)
            state = alerts_run.state
        with self.subTest("worker-only commit selects worker"):
            self.worker_edit("auto worker edit")
            worker_run = self.deploy(state, {"DEPLOY_COMPONENTS": "auto"})
            self.assert_done(worker_run)
            self.assertIn("deploy: auto: selected worker", worker_run.out)
            self.assert_only_the_worker(worker_run, 1, 1)
            self.assert_released(worker_run)
            state = worker_run.state
        with self.subTest("migration commit falls back safely to all"):
            self.repo.write("backend/sql/198_auto_all.sql", "-- vega:online\nCREATE TABLE ops.auto_probe (id int);\n")
            self.repo.commit("auto migration")
            all_run = self.deploy(state, {"DEPLOY_COMPONENTS": "auto"})
            self.assert_done(all_run)
            self.assertIn("deploy: auto: selected all", all_run.out)
            deployed = {a[a.index("--stack-name") + 1] for a in all_run.aws("cloudformation", "deploy")}
            self.assertTrue({"vega-v2-database", "vega-v2-worker", "vega-v2-api", "vega-v2-alerts"} <= deployed)
            self.assert_released(all_run)
            state = all_run.state
        with self.subTest("multi-component commit (api + alerts) falls back safely to all"):
            self.repo.write("backend/api/src/routes/system.mjs", (self.repo.path / "backend/api/src/routes/system.mjs").read_text() + "\n// multi\n")
            self.repo.write("infra/aws/alerts.yaml", (self.repo.path / "infra/aws/alerts.yaml").read_text() + "\n# multi\n")
            commit_full = self.repo.commit("api and alerts together")
            multi_run = self.deploy(state, {"DEPLOY_COMPONENTS": "auto"})
            self.assert_done(multi_run)
            self.assertIn("deploy: auto: selected all", multi_run.out)
            self.assert_released(multi_run)
        with self.subTest("failed full deploy reverted to prior commit is reconciled by auto (Codex P2 on PR #300)"):
            self.repo.write("backend/api/src/routes/system.mjs", (self.repo.path / "backend/api/src/routes/system.mjs").read_text() + "\n// broken full\n")
            self.repo.commit("broken full deploy")
            failed_full = self.deploy(multi_run.state, {"DEPLOY_COMPONENTS": "all", "FAKE_NODE_FAIL": "infra/aws/verify-deploy.mjs"})
            self.assertNotEqual(failed_full.code, 0, failed_full.log)
            self.assert_released(failed_full)
            self.repo.checkout(commit_full)
            restored = self.deploy(failed_full.state, {"DEPLOY_COMPONENTS": "auto"})
            self.assert_done(restored)
            self.assertIn("deploy: auto: selected all", restored.out)
            self.assertEqual(restored.deploy_state()["deployed"]["all"], commit_full)
            self.assert_released(restored)
        with self.subTest("live-stack files force full Deploy (Codex P2 on PR #300)"):
            sys.path.insert(0, str(SOURCE / "infra/aws"))
            import deploy_components
            patterns = deploy_components.worker_patterns(SOURCE)
            for live_path in (
                "backend/api/src/live.mjs",
                "backend/api/src/http.mjs",
                "infra/aws/transport.mjs",
                "backend/vega/live/ingestor.py",
                "backend/vega/pitchapi.py",
                "backend/vega/scope.py",
                "backend/vega/sources/__init__.py",
                "backend/vega/store.py",
                "backend/vega/normalize.py",
                "backend/vega/seasons.py",
            ):
                self.assertEqual(deploy_components.classify_path(live_path, patterns), {"all"}, live_path)
            # Codex P2 on PR #300: renaming a deployed file into an excluded test directory must still include its source path.
            self.repo.write("backend/api/src/_rename_probe.mjs", "export const probe = 1;\n")
            c_before = self.repo.commit("add rename probe")
            (self.repo.path / "backend/api/src/_rename_probe.mjs").rename(self.repo.path / "backend/api/test/_rename_probe.mjs")
            c_after = self.repo.commit("move probe into tests")
            changed_paths = deploy_components.git_changed(str(self.repo.path / ".git"), c_before, c_after)
            self.assertIn("backend/api/src/_rename_probe.mjs", changed_paths)
            self.repo.checkout(commit_full)
        with self.subTest("missing deployed state history falls back safely to all"):
            fresh_state = json.loads(json.dumps(multi_run.state))
            doc = json.loads(fresh_state["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"])
            doc.pop("deployed", None)
            fresh_state["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"] = json.dumps(doc)
            fallback = self.deploy(fresh_state, {"DEPLOY_COMPONENTS": "auto"})
            self.assert_done(fallback)
            self.assertIn("deploy: auto: selected all", fallback.out)
            self.assert_released(fallback)

    # --- GH340 / VI-187: Deploy pipeline speed optimisations (DEP-2..DEP-7) ---------------------------------------------

    def test_GH340_step4_skip_static_offline_merge_buildx_and_s3_head(self):
        first = self.deployed()
        self.assert_done(first)
        # 1. Re-deploying with unchanged sql_sha + SecretsRevision skips Step 4 AND skips redundant s3 cp uploads.
        same = self.deploy(first.state)
        self.assert_done(same)
        self.assertEqual(same.tasks(), [], "unchanged sql_sha + secrets must skip Step 4 migrate task")
        self.assertIn("migrations and logins skipped", same.out)
        self.assertEqual(same.aws("s3", "cp"), [], "existing deterministic ZIPs must skip s3 cp via head-object")
        self.assertGreaterEqual(len(same.aws("s3api", "head-object")), 2)
        self.assert_released(same)
        # 2. BuildKit GHA cache flag invokes `docker buildx build` when runtime creds exist, and falls back to `docker build` without them (Codex P1).
        self.worker_edit("GH340 buildx fallback without runtime creds")
        no_creds = self.deploy(same.state, {"DEPLOY_BUILDX_CACHE": "type=gha,scope=worker"})
        self.assert_done(no_creds)
        self.assertEqual([c["argv"] for c in no_creds.calls if c["tool"] == "docker" and c["argv"][:2] == ["buildx", "build"]], [])
        self.assertEqual(len(no_creds.built()), 1)
        self.assert_released(no_creds)
        self.worker_edit("GH340 buildx cache probe")
        cached = self.deploy(no_creds.state, {
            "DEPLOY_BUILDX_CACHE": "type=gha,scope=worker",
            "ACTIONS_RUNTIME_TOKEN": "test-runtime-token",
            "ACTIONS_RESULTS_URL": "https://results-receiver.actions.githubusercontent.com/",
        })
        self.assert_done(cached)
        buildx_calls = [c["argv"] for c in cached.calls if c["tool"] == "docker" and c["argv"][:2] == ["buildx", "build"]]
        self.assertEqual(len(buildx_calls), 1, buildx_calls)
        self.assertIn("--cache-from", buildx_calls[0])
        self.assertIn("type=gha,scope=worker", buildx_calls[0])
        self.assertIn("--cache-to", buildx_calls[0])
        self.assertIn("type=gha,scope=worker,mode=max", buildx_calls[0])
        self.assertIn("--load", buildx_calls[0])
        self.assertEqual(len(cached.docker("push")), 1)
        self.assertEqual(cached.tasks(), [], "non-SQL worker change still skips Step 4")
        self.assert_released(cached)
        # 3. Unmarked SQL migration: static migrate-plan skips --online Fargate task AND merges stop+candidate into 2 CFN updates.
        self.repo.write("backend/sql/197_gh340_offline.sql", "CREATE TABLE ops.gh340_offline (id integer);\n")
        self.repo.commit("GH340 static offline migration")
        offline = self.deploy(cached.state)
        self.assert_done(offline)
        self.assertEqual(offline.tasks(), [([], 0)], "static migrate-plan must skip wasted --online Fargate task")
        worker_ops = [(kind, given.get("DesiredCount")) for _, kind, given in offline.worker_changes()]
        self.assertEqual(worker_ops, [("deploy", "0"), ("deploy", "1")], "offline stop+candidate merged into 2 CFN updates total")
        self.assertIn("197_gh340_offline.sql", self.applied())
        self.assert_released(offline)
        # 4. Missing deployed baseline falls back safely to runtime --online exit 3 -> offline stop + migrate.
        self.repo.write("backend/sql/198_gh340_offline_fallback.sql", "CREATE TABLE ops.gh340_offline_fb (id integer);\n")
        self.repo.commit("GH340 fallback offline migration")
        fb_state = json.loads(json.dumps(offline.state))
        fb_doc = json.loads(fb_state["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"])
        fb_doc.setdefault("deployed", {})["all"] = ""
        fb_state["s3"]["buckets"][STATE_BUCKET][STATE_KEY]["body"] = json.dumps(fb_doc)
        fallback = self.deploy(fb_state)
        self.assert_done(fallback)
        self.assertEqual(fallback.tasks(), [(["--online"], 3), ([], 0)])
        self.assertIn("198_gh340_offline_fallback.sql", self.applied())
        self.assert_released(fallback)

    def test_GH340_read_password_rotation_and_online_worker_template_update(self):
        """#30 & #41 directives (DEP-2 & DEP-8):
        1. Rotating /vega/v2/password-read (not in SecretsRevision) invalidates deployed.logins_sha and runs Step 4.
        2. Pure worker.yaml edit (unchanged SQL/logins/secrets) skips Step 4 with 0 stops and 1 CFN deploy.
        3. Editing worker.yaml + adding an -- vega:online migration stays online via previous_template + Step 5 (0 stops).
        4. Rolling back to an older commit whose worker.yaml ALSO differs exits 4 with TemplateDigest & ImageTag untouched."""
        first = self.deployed()
        self.assert_done(first)
        # 1. Rotate /vega/v2/password-read alone (SecretsRevision does NOT cover password-read).
        state = json.loads(json.dumps(first.state))
        new_read_pw = "readROTATED" + "z" * 29
        state["params"]["/vega/v2/password-read"].update(Value=new_read_pw, Version=2)
        rotated = self.deploy(state)
        self.assert_done(rotated)
        self.assertEqual(rotated.tasks(), [(["--online"], 0)], "password-read rotation must run Step 4 ensure_logins")
        target = urlsplit(sibling(self.db_name))
        with psycopg.connect(urlunsplit(target._replace(netloc=f"vega_v2_read:{new_read_pw}@{target.hostname}:{target.port}")), autocommit=True) as c:
            self.assertEqual(c.execute("SELECT current_user").fetchone()[0], "vega_v2_read")
        self.assert_released(rotated)
        # 2. Pure worker.yaml edit (no SQL/logins/secrets change): skips Step 4, 0 stops, 1 CFN update.
        self.repo.write("infra/aws/worker.yaml", (self.repo.path / "infra/aws/worker.yaml").read_text() + "\n# GH340 pure template edit\n")
        older_commit = self.repo.commit("pure worker.yaml edit")
        pure_tpl = self.deploy(rotated.state)
        self.assert_done(pure_tpl)
        self.assertEqual(pure_tpl.tasks(), [], "pure worker.yaml edit must skip Step 4")
        self.assertIn("migrations and logins skipped", pure_tpl.out)
        self.assertEqual([kind for _, kind, _ in pure_tpl.worker_changes()], ["deploy"], "pure worker.yaml edit must update CFN once")
        for name in ("worker", "backfill"):
            s, b = pure_tpl.state["services"][name], rotated.state["services"][name]
            self.assertEqual(s["stops"], b["stops"], f"{name} must not stop on pure worker.yaml edit")
            self.assertEqual(s["desired"], 1, name)
        self.assertEqual(pure_tpl.state["stacks"]["vega-v2-worker"]["parameters"]["TemplateDigest"], sha(self.repo.path / "infra/aws/worker.yaml"))
        self.assert_released(pure_tpl)
        # 3. Edit worker.yaml + add an online migration: previous_template for migrate --online, then 1 Step 5 deploy, 0 stops!
        self.repo.write("infra/aws/worker.yaml", (self.repo.path / "infra/aws/worker.yaml").read_text() + "\n# GH340 online template probe\n")
        self.repo.write("backend/sql/199_gh340_online_tpl.sql", "-- vega:online\nCREATE TABLE ops.gh340_online_tpl (id integer);\n")
        self.repo.commit("worker.yaml edit with online migration")
        tpl_run = self.deploy(pure_tpl.state)
        self.assert_done(tpl_run)
        self.assertEqual(tpl_run.tasks(), [(["--online"], 0)])
        self.assertIn("199_gh340_online_tpl.sql", self.applied())
        self.assertEqual([kind for _, kind, _ in tpl_run.worker_changes()], ["update-stack", "deploy"])
        for name in ("worker", "backfill"):
            s, b = tpl_run.state["services"][name], pure_tpl.state["services"][name]
            self.assertEqual(s["stops"], b["stops"], f"{name} must not stop on worker.yaml change without offline SQL")
            self.assertEqual(s["desired"], 1, name)
        newer_digest = sha(self.repo.path / "infra/aws/worker.yaml")
        self.assertEqual(tpl_run.state["stacks"]["vega-v2-worker"]["parameters"]["TemplateDigest"], newer_digest)
        self.assert_released(tpl_run)
        # 4. Rollback to older_commit (different worker.yaml AND missing 199_gh340_online_tpl.sql): exit 4, TemplateDigest & ImageTag untouched!
        self.repo.checkout(older_commit)
        downgrade = self.deploy(tpl_run.state)
        self.assertNotEqual(downgrade.code, 0)
        self.assertEqual(downgrade.tasks(), [(["--online"], 4)])
        self.assertIn("the base holds a migration this image does not know", downgrade.log)
        for name in ("worker", "backfill"):
            self.assertEqual(downgrade.state["services"][name]["stops"], tpl_run.state["services"][name]["stops"], name)
        params = downgrade.state["stacks"]["vega-v2-worker"]["parameters"]
        self.assertEqual(params["TemplateDigest"], newer_digest, "exit-4 downgrade must leave TemplateDigest untouched")
        self.assertEqual(params["ImageTag"], tpl_run.identity(), "exit-4 downgrade must leave ImageTag untouched")
        self.assert_released(downgrade)

    def test_GH203_C7_wave2_prebuilt_packages_fallback_and_waf_probes(self):
        """D10-2/3/4 & C7-2: deploy.sh preserves relative PREBUILT_PACKAGES_DIR across git archive re-exec,
        reuses verified CI ZIPs (skipping npm ci & package_api build), falls back cleanly on commit mismatch or
        tamper, and wires WAF_PROBES safely without ever setting Mode=Block."""
        import zipfile
        first = self.deployed(self.granted3(self.production_state()), {"DEPLOY_COMPONENTS": "all"})
        self.assert_done(first)
        target_sha = self.repo.head

        def make_bundle(root, commit, tamper=None):
            pkgs = {}
            for kind, extra_files in (("api", ("rds-ca.pem",)), ("live", ()), ("account-front", ()), ("account-store", ("rds-ca.pem",))):
                folder = root / kind
                folder.mkdir(parents=True, exist_ok=True)
                buf_path = folder / "tmp.zip"
                with zipfile.ZipFile(buf_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
                    z.writestr("index.mjs", f"export async function handler() {{ return {{ statusCode: 404, ok: false, code: 'NOT_CONFIGURED' }}; }}\n// {kind}\n")
                    for f in extra_files:
                        z.writestr(f, "-----BEGIN CERTIFICATE-----\nFAKE\n-----END CERTIFICATE-----\n")
                data = buf_path.read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                final = folder / f"{digest}.zip"
                buf_path.replace(final)
                pkgs[kind] = {"filename": final.name, "path": f"{kind}/{final.name}", "sha256": digest, "size": len(data)}
            (root / "manifest.json").write_text(json.dumps({"schema": 1, "commit": commit, "packages": pkgs}, indent=2))
            if tamper:
                p = root / pkgs[tamper]["path"]
                p.write_bytes(p.read_bytes() + b"TAMPERED")
            return pkgs

        # 1. Valid prebuilt bundle passed via RELATIVE path inside repo parent (survives git archive re-exec D10-4).
        rel_dir = Path("prebuilt-ok")
        abs_dir = self.repo.path / rel_dir
        pkgs = make_bundle(abs_dir, target_sha)
        # Note: abs_dir is untracked so git archive does not export it; deploy.sh must canonicalize before cd $export_dir.
        reused = self.deploy(first.state, {"DEPLOY_COMPONENTS": "api", "PREBUILT_PACKAGES_DIR": str(rel_dir), "WAF_PROBES": "off"})
        self.assert_done(reused)
        self.assertEqual([c for c in reused.calls if c["tool"] == "npm"], [], "D10: prebuilt api must skip npm ci")
        build_calls = [c for c in reused.calls if c["tool"] == "python3" and c["argv"][:1] == ["infra/aws/package_api.py"] and c["argv"][1:2] != ["verify"]]
        self.assertEqual(build_calls, [], "D10: prebuilt api must skip package_api.py build")
        api_deploy = next(a for a in reused.aws("cloudformation", "deploy") if a[a.index("--stack-name") + 1] == "vega-v2-api")
        self.assertIn(f"ReleaseKey=releases/v2-api/{pkgs['api']['filename']}", api_deploy)
        waf_deploy = next(a for a in reused.aws("cloudformation", "deploy") if a[a.index("--stack-name") + 1] == "vega-v2-waf")
        self.assertIn("ProbeRules=off", waf_deploy)
        self.assertNotIn("Mode=Block", waf_deploy)
        self.assert_released(reused)

        # 2. Commit mismatch (D10-2) -> falls back to local npm ci + package_api.py build.
        wrong_dir = self.tmp / "prebuilt-wrong-commit"
        make_bundle(wrong_dir, "0" * 40)
        mismatch = self.deploy(reused.state, {"DEPLOY_COMPONENTS": "api", "PREBUILT_PACKAGES_DIR": str(wrong_dir)})
        self.assert_done(mismatch)
        self.assertIn("building locally", mismatch.log)
        self.assertTrue([c for c in mismatch.calls if c["tool"] == "npm"], "commit mismatch must fall back to npm ci")
        self.assert_released(mismatch)

        # 3. Tampered ZIP (D10-3) -> falls back to local npm ci + package_api.py build.
        tampered_dir = self.tmp / "prebuilt-tampered"
        make_bundle(tampered_dir, target_sha, tamper="api")
        tampered = self.deploy(mismatch.state, {"DEPLOY_COMPONENTS": "api", "PREBUILT_PACKAGES_DIR": str(tampered_dir)})
        self.assert_done(tampered)
        self.assertIn("building locally", tampered.log)
        self.assertTrue([c for c in tampered.calls if c["tool"] == "npm"], "tampered ZIP must fall back to npm ci")
        self.assert_released(tampered)

        # 4. WAF_PROBES validation and non-api partial refusal (C7-2).
        bad_probes = self.deploy(tampered.state, {"DEPLOY_COMPONENTS": "api", "WAF_PROBES": "yes"})
        self.assertNotEqual(bad_probes.code, 0)
        self.assertIn("WAF_PROBES is auto, on or off", bad_probes.log)
        worker_probes = self.deploy(tampered.state, {"DEPLOY_COMPONENTS": "worker", "WAF_PROBES": "off"})
        self.assertNotEqual(worker_probes.code, 0)
        self.assertIn("WAF_PROBES", worker_probes.log)

    def test_GH348_live_blocking_migration_disables_drains_and_bidirectional_auto_routing(self):
        """Fable P1-4, P1-5, P2-5 & Astra P1-01, P1-02, P1-10, P2-09:
        1. Enabling LIVE_PROVIDER=pitchapi in auto mode routes to all; steady-state pitchapi on doc-only change routes to none!
        2. Clearing LIVE_PROVIDER='' in auto mode (kill switch) routes to all and disables the schedule!
        3. Blocking migration while vega-v2-live has LiveProvider=pitchapi disables the live schedule BEFORE draining and
           migrating, aborts BEFORE migration if a live task is RUNNING OR STOPPING (desiredStatus=STOPPED, lastStatus=STOPPING),
           and restores LiveProvider=pitchapi in Step 6 once lastStatus=STOPPED.
        4. Fractional LIVE_MAX_RPM=12.5 AND out-of-range LIVE_POLL_INTERVAL=5 are rejected before any AWS write."""
        first = self.deployed()
        self.assert_done(first)
        # 1. Fractional & out-of-range live integer parameters refused before any AWS write (Astra P2-09, Fable P2-5).
        bad_num = self.deploy(first.state, {"LIVE_PROVIDER": "pitchapi", "LIVE_MAX_RPM": "12.5"})
        self.assertNotEqual(bad_num.code, 0)
        self.assertIn("LIVE_MAX_RPM", bad_num.log)
        self.assertEqual([c for c in bad_num.calls if c["tool"] == "aws"], [], "invalid numeric param must fail before AWS calls")
        for env_key, bad_val in (
            ("LIVE_POLL_INTERVAL", "5"),
            ("LIVE_POLL_INTERVAL", "301"),
            ("LIVE_POLL_INTERVAL", "99999999999999999999"),
            ("LIVE_MAX_RPM", "0"),
            ("LIVE_MAX_RPM", "551"),
            ("LIVE_MAX_RPM", "99999999999999999999"),
            ("LIVE_DAILY_BUDGET", "15001"),
            ("LIVE_DAILY_BUDGET", "99999999999999999999"),
            ("LIVE_QUOTA_RESERVE", "499"),
            ("LIVE_QUOTA_RESERVE", "12001"),
            ("LIVE_QUOTA_RESERVE", "99999999999999999999"),
        ):
            bad_rng = self.deploy(first.state, {"LIVE_PROVIDER": "pitchapi", env_key: bad_val})
            self.assertNotEqual(bad_rng.code, 0, f"{env_key}={bad_val} must be rejected")
            self.assertIn(env_key, bad_rng.log)
            self.assertEqual([c for c in bad_rng.calls if c["tool"] == "aws"], [], f"{env_key}={bad_val} must fail before AWS calls")

        # 2. Auto mode enabling LIVE_PROVIDER=pitchapi routes to all.
        enabled = self.deploy(first.state, {"DEPLOY_COMPONENTS": "auto", "LIVE_PROVIDER": "pitchapi", "LIVE_EXPOSURE": "off"})
        self.assert_done(enabled)
        self.assertIn("deploy: auto: selected all", enabled.out)
        self.assertEqual(enabled.state["stacks"]["vega-v2-live"]["parameters"]["LiveProvider"], "pitchapi")
        self.assert_released(enabled)

        # 3. Steady-state LIVE_PROVIDER=pitchapi with doc-only commit -> auto selects none (NO permanent-all churn!).
        self.repo.write("docs/gh348_noop.md", "noop\n")
        self.repo.commit("GH348 doc-only commit with live enabled")
        steady = self.deploy(enabled.state, {"DEPLOY_COMPONENTS": "auto", "LIVE_PROVIDER": "pitchapi", "LIVE_EXPOSURE": "off"})
        self.assert_done(steady)
        self.assertIn("deploy: auto: no backend component changed", steady.out)
        self.assert_released(steady)

        # 3b. Claude P2-5: explicit partial deploys (worker/api/alerts) with cleared LIVE_PROVIDER='' (kill switch) MUST refuse!
        granted_steady = self.granted3(steady.state)
        for partial_comp in ("worker", "api", "alerts"):
            refused_partial = self.deploy(granted_steady, {"DEPLOY_COMPONENTS": partial_comp, "LIVE_PROVIDER": "", "LIVE_EXPOSURE": "off"})
            self.assertNotEqual(refused_partial.code, 0, f"explicit {partial_comp} deploy must refuse changed live digest")
            self.assertIn("components all", refused_partial.log)
            self.assertEqual(refused_partial.state["stacks"]["vega-v2-live"]["parameters"]["LiveProvider"], "pitchapi")
            self.assert_released(refused_partial)

        # 4. Blocking migration with LiveProvider=pitchapi while a live task is RUNNING -> disables schedule FIRST, then aborts BEFORE migrate_task!
        self.repo.write("backend/sql/197_gh348_blocking.sql", "CREATE TABLE ops.gh348_blocking (id integer);\n")
        self.repo.commit("GH348 blocking migration")
        stuck_state = json.loads(json.dumps(steady.state))
        stuck_state.setdefault("tasks", {})["arn:aws:ecs:us-east-2:111111111111:task/vega-v2/live-stuck"] = {
            "family": "vega-v2-live",
            "desiredStatus": "RUNNING",
            "lastStatus": "RUNNING",
            "exit": None,
        }
        aborted = self.deploy(
            stuck_state,
            {"LIVE_PROVIDER": "pitchapi", "LIVE_EXPOSURE": "off", "LIVE_STOP_WAIT_SECONDS": "1", "LIVE_STOP_POLL_SECONDS": "1"},
        )
        self.assertNotEqual(aborted.code, 0, aborted.log)
        self.assertEqual(aborted.tasks(), [], "blocking migration MUST NOT run while live ingestor task is still running")
        self.assertEqual(aborted.state["stacks"]["vega-v2-live"]["parameters"]["LiveProvider"], "", "live schedule must be disabled before draining")
        self.assertIn("still", aborted.log)

        # 4b. Astra P1-10: task with desiredStatus=STOPPED and lastStatus=STOPPING MUST ALSO block migration!
        stopping_state = json.loads(json.dumps(aborted.state))
        stopping_state["tasks"]["arn:aws:ecs:us-east-2:111111111111:task/vega-v2/live-stuck"]["desiredStatus"] = "STOPPED"
        stopping_state["tasks"]["arn:aws:ecs:us-east-2:111111111111:task/vega-v2/live-stuck"]["lastStatus"] = "STOPPING"
        aborted_stopping = self.deploy(
            stopping_state,
            {"LIVE_PROVIDER": "pitchapi", "LIVE_EXPOSURE": "off", "LIVE_STOP_WAIT_SECONDS": "1", "LIVE_STOP_POLL_SECONDS": "1"},
        )
        self.assertNotEqual(aborted_stopping.code, 0, aborted_stopping.log)
        self.assertEqual(aborted_stopping.tasks(), [], "blocking migration MUST NOT run while live task is STOPPING")

        # 4c. Astra P1-06: daily task in desiredStatus=STOPPED, lastStatus=STOPPING MUST ALSO block offline migration!
        daily_stopping_state = json.loads(json.dumps(aborted_stopping.state))
        daily_stopping_state["tasks"]["arn:aws:ecs:us-east-2:111111111111:task/vega-v2/live-stuck"]["lastStatus"] = "STOPPED"
        daily_stopping_state["tasks"]["arn:aws:ecs:us-east-2:111111111111:task/vega-v2/daily-stopping"] = {
            "family": "vega-v2-daily",
            "desiredStatus": "STOPPED",
            "lastStatus": "STOPPING",
            "exit": None,
        }
        aborted_daily = self.deploy(
            daily_stopping_state,
            {
                "LIVE_PROVIDER": "pitchapi",
                "LIVE_EXPOSURE": "off",
                "LIVE_STOP_WAIT_SECONDS": "1",
                "LIVE_STOP_POLL_SECONDS": "1",
                "DAILY_STOP_WAIT_SECONDS": "1",
                "DAILY_STOP_POLL_SECONDS": "1",
            },
        )
        self.assertNotEqual(aborted_daily.code, 0, aborted_daily.log)
        self.assertEqual(aborted_daily.tasks(), [], "blocking migration MUST NOT run while daily task is STOPPING")

        # 5. Once live & daily tasks reach lastStatus=STOPPED, retry completes blocking migration and Step 6 restores LiveProvider=pitchapi!
        clear_state = json.loads(json.dumps(aborted_stopping.state))
        clear_state["tasks"]["arn:aws:ecs:us-east-2:111111111111:task/vega-v2/live-stuck"]["lastStatus"] = "STOPPED"
        migrated = self.deploy(clear_state, {"LIVE_PROVIDER": "pitchapi", "LIVE_EXPOSURE": "off"})
        self.assert_done(migrated)
        self.assertEqual(migrated.tasks(), [([], 0)])
        self.assertEqual(migrated.state["stacks"]["vega-v2-live"]["parameters"]["LiveProvider"], "pitchapi")
        self.assert_released(migrated)

        # 6. Clearing LIVE_PROVIDER='' in auto mode (same SHA!) routes to all (bidirectional kill switch!).
        killed = self.deploy(migrated.state, {"DEPLOY_COMPONENTS": "auto", "LIVE_PROVIDER": "", "LIVE_EXPOSURE": "off"})
        self.assert_done(killed)
        self.assertIn("deploy: auto: selected all", killed.out)
        self.assertEqual(killed.state["stacks"]["vega-v2-live"]["parameters"]["LiveProvider"], "")
        self.assert_released(killed)

    def test_TrackA_F12_native_panna_schedule_disable_drain_restore_and_override(self):
        """F12: deploy.sh validates PANNA_SCHEDULE_STATE, disables PannaScheduleState=DISABLED and drains
        vega-v2-panna-sync (RUNNING and STOPPING) before blocking migrations, restores ENABLED on completion,
        and honors explicit PANNA_SCHEDULE_STATE=DISABLED overrides."""
        first = self.deployed()
        self.assert_done(first)
        # Default deploy without PANNA_SCHEDULE_STATE leaves PannaScheduleState/WatchPannaSync at template defaults (DISABLED/false).
        self.assertIn(first.state["stacks"]["vega-v2-worker"]["parameters"].get("PannaScheduleState", ""), ("", "DISABLED"))
        self.assertIn(first.state["stacks"]["vega-v2-alerts"]["parameters"].get("WatchPannaSync", ""), ("", "false"))

        # 1. Invalid PANNA_SCHEDULE_STATE fails fast BEFORE any AWS call.
        bad = self.deploy(first.state, {"PANNA_SCHEDULE_STATE": "MAYBE"})
        self.assertNotEqual(bad.code, 0)
        self.assertIn("PANNA_SCHEDULE_STATE", bad.log)
        self.assertEqual([c for c in bad.calls if c["tool"] == "aws"], [])

        # 2. Enable PannaScheduleState=ENABLED explicitly -> stack & WatchPannaSync=true updated.
        enabled = self.deploy(first.state, {"PANNA_SCHEDULE_STATE": "ENABLED"})
        self.assert_done(enabled)
        self.assertEqual(enabled.state["stacks"]["vega-v2-worker"]["parameters"]["PannaScheduleState"], "ENABLED")
        self.assertEqual(enabled.state["stacks"]["vega-v2-alerts"]["parameters"]["WatchPannaSync"], "true")

        # 3. Blocking migration while vega-v2-panna-sync is RUNNING -> disables PannaScheduleState=DISABLED FIRST,
        #    then aborts BEFORE migrate_task!
        self.repo.write("backend/sql/199_f12_blocking.sql", "CREATE TABLE ops.f12_blocking (id integer);\n")
        self.repo.commit("F12 blocking migration")
        running_panna = json.loads(json.dumps(enabled.state))
        running_panna.setdefault("tasks", {})["arn:aws:ecs:us-east-2:111111111111:task/vega-v2/panna-running"] = {
            "family": "vega-v2-panna-sync",
            "desiredStatus": "RUNNING",
            "lastStatus": "RUNNING",
            "exit": None,
        }
        aborted_run = self.deploy(
            running_panna,
            {"PANNA_STOP_WAIT_SECONDS": "1", "PANNA_STOP_POLL_SECONDS": "1"},
        )
        self.assertNotEqual(aborted_run.code, 0, aborted_run.log)
        self.assertEqual(aborted_run.tasks(), [], "F12: blocking migration MUST NOT run while vega-v2-panna-sync is RUNNING")
        self.assertEqual(
            aborted_run.state["stacks"]["vega-v2-worker"]["parameters"]["PannaScheduleState"],
            "DISABLED",
            "F12: PannaScheduleState must be disabled before draining vega-v2-panna-sync",
        )

        # 4. Blocking migration while vega-v2-panna-sync is desiredStatus=STOPPED, lastStatus=STOPPING -> ALSO aborts!
        stopping_panna = json.loads(json.dumps(aborted_run.state))
        stopping_panna["tasks"]["arn:aws:ecs:us-east-2:111111111111:task/vega-v2/panna-running"]["desiredStatus"] = "STOPPED"
        stopping_panna["tasks"]["arn:aws:ecs:us-east-2:111111111111:task/vega-v2/panna-running"]["lastStatus"] = "STOPPING"
        aborted_stop = self.deploy(
            stopping_panna,
            {"PANNA_STOP_WAIT_SECONDS": "1", "PANNA_STOP_POLL_SECONDS": "1"},
        )
        self.assertNotEqual(aborted_stop.code, 0, aborted_stop.log)
        self.assertEqual(aborted_stop.tasks(), [], "F12: blocking migration MUST NOT run while vega-v2-panna-sync is STOPPING")

        # 5. Clean blocking migration starting from ENABLED with 0 running panna-sync tasks:
        #    Step 4 disables PannaScheduleState=DISABLED, runs migrate_task, Step 5 restores ENABLED!
        clean_enabled = json.loads(json.dumps(enabled.state))
        migrated = self.deploy(clean_enabled)
        self.assert_done(migrated)
        self.assertEqual(migrated.tasks(), [([], 0)])
        worker_ops = [(given.get("DesiredCount"), given.get("PannaScheduleState")) for _, _, given in migrated.worker_changes()]
        self.assertEqual(worker_ops, [("0", "DISABLED"), ("1", "ENABLED")], f"expected disable then restore: {worker_ops}")
        self.assertEqual(migrated.state["stacks"]["vega-v2-worker"]["parameters"]["PannaScheduleState"], "ENABLED")

        # 5b. Track A #216 P2-4: Blocking deploy from ENABLED that fails mid-migration (STATE_UNSAFE=true,
        #     worker stack left at PannaScheduleState=DISABLED, phase=stopped) MUST persist before.panna_schedule=ENABLED
        #     in state.json and restore PannaScheduleState=ENABLED + WatchPannaSync=true on the recovery Deploy!
        self.repo.write("backend/sql/200_f12_recover.sql", "CREATE TABLE ops.f12_recover (id integer);\nSELECT 1 / 0;\n")
        self.repo.commit("F12 failing migration")
        failed = self.deploy(migrated.state)
        self.assertNotEqual(failed.code, 0, failed.log)
        self.assertEqual([exit_code for _, exit_code in failed.tasks()], [1])
        self.assertEqual(failed.state["stacks"]["vega-v2-worker"]["parameters"]["PannaScheduleState"], "DISABLED")
        st_failed = failed.deploy_state()
        self.assertEqual((st_failed["phase"], st_failed["unsafe"], (st_failed.get("before") or {}).get("panna_schedule")),
                         ("stopped", True, "ENABLED"))
        self.repo.write("backend/sql/200_f12_recover.sql", "CREATE TABLE ops.f12_recover (id integer);\n")
        self.repo.commit("F12 fixed migration")
        recovered = self.deploy(failed.state)
        self.assert_done(recovered)
        self.assertEqual(recovered.state["stacks"]["vega-v2-worker"]["parameters"]["PannaScheduleState"], "ENABLED")
        self.assertEqual(recovered.state["stacks"]["vega-v2-alerts"]["parameters"]["WatchPannaSync"], "true")

        # 6. Track A #216 P1-1: DEPLOY_COMPONENTS=auto on an UNCHANGED commit MUST NOT exit "nothing to deploy"
        #    when PANNA_SCHEDULE_STATE=DISABLED (or ENABLED) is explicitly supplied — it MUST select all and apply it!
        auto_disabled = self.deploy(recovered.state, {"DEPLOY_COMPONENTS": "auto", "PANNA_SCHEDULE_STATE": "DISABLED"})
        self.assert_done(auto_disabled)
        self.assertIn("deploy: auto: selected all (PANNA_SCHEDULE_STATE=DISABLED requires a full Deploy)", auto_disabled.log)
        self.assertEqual(auto_disabled.state["stacks"]["vega-v2-worker"]["parameters"]["PannaScheduleState"], "DISABLED")
        self.assertEqual(auto_disabled.state["stacks"]["vega-v2-alerts"]["parameters"]["WatchPannaSync"], "false")

        auto_enabled = self.deploy(auto_disabled.state, {"DEPLOY_COMPONENTS": "auto", "PANNA_SCHEDULE_STATE": "ENABLED"})
        self.assert_done(auto_enabled)
        self.assertIn("deploy: auto: selected all (PANNA_SCHEDULE_STATE=ENABLED requires a full Deploy)", auto_enabled.log)
        self.assertEqual(auto_enabled.state["stacks"]["vega-v2-worker"]["parameters"]["PannaScheduleState"], "ENABLED")
        self.assertEqual(auto_enabled.state["stacks"]["vega-v2-alerts"]["parameters"]["WatchPannaSync"], "true")

        # 7. Explicit DEPLOY_COMPONENTS=all PANNA_SCHEDULE_STATE=DISABLED override honors DISABLED and sets WatchPannaSync=false!
        disabled = self.deploy(auto_enabled.state, {"PANNA_SCHEDULE_STATE": "DISABLED"})
        self.assert_done(disabled)
        self.assertEqual(disabled.state["stacks"]["vega-v2-worker"]["parameters"]["PannaScheduleState"], "DISABLED")
        self.assertEqual(disabled.state["stacks"]["vega-v2-alerts"]["parameters"]["WatchPannaSync"], "false")


class Wave2DeployPackageAndSsmTest(unittest.TestCase):
    """Offline tests for D10 package_api.py bundle/verify & DEP-W2-1 ssm_versions boto3/parallel path."""

    def test_GH203_package_api_verify_valid_offline_tamper_mismatch_and_traversal(self):
        import zipfile
        pkg_script = str(SOURCE / "infra/aws/package_api.py")
        commit = "a" * 40
        node = shutil.which("node")

        def make_valid_dir(root):
            handlers = {
                "api": "export async function handler() { return { statusCode: 404 }; }\n",
                "live": "export async function handler() { return { statusCode: 404 }; }\n",
                "account-front": "export async function handler() { return { statusCode: 503, body: JSON.stringify({ error: { code: 'NOT_CONFIGURED' } }) }; }\n",
                "account-store": "export async function handler() { return { ok: false, code: 'NOT_CONFIGURED' }; }\n",
            }
            extras = {"api": ("rds-ca.pem",), "live": (), "account-front": (), "account-store": ("rds-ca.pem",)}
            pkgs = {}
            for kind, code in handlers.items():
                d = root / kind
                d.mkdir(parents=True, exist_ok=True)
                tmpz = d / "release.zip"
                with zipfile.ZipFile(tmpz, "w", compression=zipfile.ZIP_DEFLATED) as z:
                    z.writestr("index.mjs", code)
                    for extra in extras[kind]:
                        z.writestr(extra, "CERT\n")
                raw = tmpz.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                final = d / f"{digest}.zip"
                tmpz.replace(final)
                pkgs[kind] = {"filename": final.name, "path": f"{kind}/{final.name}", "sha256": digest, "size": len(raw)}
            (root / "manifest.json").write_text(json.dumps({"schema": 1, "commit": commit, "packages": pkgs}, indent=2))
            return pkgs

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "pkgs"
            pkgs = make_valid_dir(root)
            # Valid all-kinds + offline check.
            cmd = [sys.executable, pkg_script, "verify", str(root), "--commit", commit] + (["--offline"] if node else [])
            ok = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            # Single-kind verification prints exact resolved path.
            one = subprocess.run([sys.executable, pkg_script, "verify", str(root), "--commit", commit, "--kind", "api"], capture_output=True, text=True)
            self.assertEqual(one.returncode, 0, one.stderr)
            self.assertEqual(Path(one.stdout.strip()).resolve(), (root / pkgs["api"]["path"]).resolve())
            # Commit mismatch refused.
            bad_commit = subprocess.run([sys.executable, pkg_script, "verify", str(root), "--commit", "b" * 40], capture_output=True, text=True)
            self.assertNotEqual(bad_commit.returncode, 0)
            self.assertIn("commit", bad_commit.stderr.lower())

        # Path traversal refused.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "pkgs"
            pkgs = make_valid_dir(root)
            escape = Path(td) / pkgs["api"]["filename"]
            shutil.copyfile(root / pkgs["api"]["path"], escape)
            m = json.loads((root / "manifest.json").read_text())
            m["packages"]["api"]["path"] = f"../{pkgs['api']['filename']}"
            (root / "manifest.json").write_text(json.dumps(m))
            bad = subprocess.run([sys.executable, pkg_script, "verify", str(root), "--commit", commit, "--kind", "api"], capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)

        # Missing required rds-ca.pem member refused.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "pkgs"
            pkgs = make_valid_dir(root)
            bad_zip = root / "api" / "tmp.zip"
            with zipfile.ZipFile(bad_zip, "w", compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr("index.mjs", "export async function handler() { return { statusCode: 404 }; }\n")
            raw = bad_zip.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            final = root / "api" / f"{digest}.zip"
            bad_zip.replace(final)
            m = json.loads((root / "manifest.json").read_text())
            m["packages"]["api"] = {"filename": final.name, "path": f"api/{final.name}", "sha256": digest, "size": len(raw)}
            (root / "manifest.json").write_text(json.dumps(m))
            bad = subprocess.run([sys.executable, pkg_script, "verify", str(root), "--commit", commit, "--kind", "api"], capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("rds-ca.pem", bad.stderr)

        # Failing offline check refused.
        if node:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td) / "pkgs"
                pkgs = make_valid_dir(root)
                bad_zip = root / "live" / "tmp.zip"
                with zipfile.ZipFile(bad_zip, "w", compression=zipfile.ZIP_DEFLATED) as z:
                    z.writestr("index.mjs", "export async function handler() { return { statusCode: 200 }; }\n")
                raw = bad_zip.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                final = root / "live" / f"{digest}.zip"
                bad_zip.replace(final)
                m = json.loads((root / "manifest.json").read_text())
                m["packages"]["live"] = {"filename": final.name, "path": f"live/{final.name}", "sha256": digest, "size": len(raw)}
                (root / "manifest.json").write_text(json.dumps(m))
                bad = subprocess.run([sys.executable, pkg_script, "verify", str(root), "--commit", commit, "--kind", "live", "--offline"], capture_output=True, text=True)
                self.assertNotEqual(bad.returncode, 0)

    def test_DEP_W2_1_ssm_versions_boto3_get_parameter_only_and_fallback(self):
        """DEP-W2-1: deploy.sh ssm_versions() uses boto3 ssm.get_parameter() (NEVER get_parameters or
        WithDecryption), matches AWS CLI ISO timestamp format under TZ=UTC, falls back to parallel aws CLI on
        NoCredentialsError, and fails loudly on ClientError."""
        deploy_text = (SOURCE / "infra/aws/deploy.sh").read_text()
        self.assertIn("ssm_versions()", deploy_text)
        self.assertNotIn("get_parameters", deploy_text, "DeployRole grants ssm:GetParameter only, never GetParameters")
        # Extract ssm_versions + call + secrets_revision + sha256 from deploy.sh and execute against fake boto3 + fake aws.
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            fake_boto = td / "fake_boto"
            fake_boto.mkdir()
            calls_file = td / "boto_calls.json"
            (fake_boto / "boto3.py").write_text(
                "import datetime, json, os\n"
                "from pathlib import Path\n"
                "class _ClientError(Exception):\n"
                "    def __init__(self, code): self.response = {'Error': {'Code': code, 'Message': code}}; super().__init__(code)\n"
                "class _NoCreds(Exception): pass\n"
                "class _Client:\n"
                "    def get_parameter(self, **kwargs):\n"
                "        log = Path(os.environ['BOTO_LOG'])\n"
                "        entries = json.loads(log.read_text()) if log.exists() else []\n"
                "        entries.append(kwargs)\n"
                "        log.write_text(json.dumps(entries))\n"
                "        mode = os.environ.get('BOTO_MODE', 'ok')\n"
                "        if mode == 'nocreds': raise _NoCreds('no creds')\n"
                "        if mode == 'denied': raise _ClientError('AccessDeniedException')\n"
                "        dt = datetime.datetime(2026, 11, 9, 13, 19, 28, 216000, tzinfo=datetime.timezone.utc)\n"
                "        return {'Parameter': {'Name': kwargs['Name'], 'Version': 3, 'LastModifiedDate': dt}}\n"
                "    def get_parameters(self, **kwargs): raise AssertionError('FORBIDDEN get_parameters called')\n"
                "class Session:\n"
                "    def get_credentials(self):\n"
                "        if os.environ.get('BOTO_MODE') == 'nocreds': return None\n"
                "        return object()\n"
                "    def client(self, svc, region_name=None):\n"
                "        assert svc == 'ssm', svc\n"
                "        return _Client()\n"
                "def client(svc, region_name=None): return Session().client(svc, region_name=region_name)\n"
            )
            fake_bin = td / "bin"
            fake_bin.mkdir()
            aws_log = td / "aws_calls.log"
            fake_aws = fake_bin / "aws"
            fake_aws.write_text(
                f"#!{sys.executable}\n"
                "import os, sys\n"
                "with open(os.environ['AWS_LOG'], 'a') as f: f.write(' '.join(sys.argv[1:]) + '\\n')\n"
                "print('3\\t2026-11-09T13:19:28.216000+00:00')\n"
            )
            fake_aws.chmod(0o755)
            # Helper bash snippet sourcing deploy.sh helper block via VEGA_V2_SOURCE_HELPERS=1.
            runner = (
                f'set -euo pipefail; VEGA_V2_SOURCE_HELPERS=1 source "{SOURCE / "infra/aws/deploy.sh"}"; '
                'TZ=UTC secrets_revision /vega/v2/a /vega/v2/b; printf "%s" "$SECRETS"'
            )
            base_env = {
                "PATH": f"{fake_bin}:{Path(sys.executable).parent}:/usr/bin:/bin",
                "PYTHONPATH": str(fake_boto),
                "BOTO_LOG": str(calls_file),
                "AWS_LOG": str(aws_log),
                "AWS_REGION": "us-east-2",
            }
            expected_rev = hashlib.sha256(
                b"/vega/v2/a 3\t2026-11-09T13:19:28.216000+00:00\n/vega/v2/b 3\t2026-11-09T13:19:28.216000+00:00\n"
            ).hexdigest()
            # 1. boto3 fast-path: calls get_parameter only, zero aws CLI spawns, exact digest parity.
            r_ok = subprocess.run(["bash", "-c", runner], env={**base_env, "BOTO_MODE": "ok"}, capture_output=True, text=True)
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
            self.assertEqual(r_ok.stdout, expected_rev)
            self.assertEqual(json.loads(calls_file.read_text()), [{"Name": "/vega/v2/a"}, {"Name": "/vega/v2/b"}])
            self.assertFalse(aws_log.exists(), "boto3 fast-path must not spawn aws CLI")
            # 2. NoCredentialsError -> falls back cleanly to parallel aws ssm get-parameter with identical digest.
            calls_file.unlink()
            r_fb = subprocess.run(["bash", "-c", runner], env={**base_env, "BOTO_MODE": "nocreds"}, capture_output=True, text=True)
            self.assertEqual(r_fb.returncode, 0, r_fb.stderr)
            self.assertEqual(r_fb.stdout, expected_rev)
            aws_lines = sorted(aws_log.read_text().splitlines())
            self.assertEqual(len(aws_lines), 2, aws_lines)
            self.assertTrue(all("ssm get-parameter" in line and "--with-decryption" not in line for line in aws_lines))
            # 3. ClientError (AccessDeniedException) -> fails loudly, never silently falls back or succeeds.
            r_err = subprocess.run(["bash", "-c", runner], env={**base_env, "BOTO_MODE": "denied"}, capture_output=True, text=True)
            self.assertNotEqual(r_err.returncode, 0)
            self.assertIn("AccessDeniedException", r_err.stderr)

    def test_C7_5_auto_component_selection_includes_waf_probes(self):
        """Codex P2 / C7-5: DEPLOY_COMPONENTS=auto must pass --waf-probes to deploy_components.py decide so
        same-commit WAF_PROBES=off runs api (not none) and worker-only diff + WAF_PROBES=off runs all (not worker)."""
        deploy_src = (SOURCE / "infra/aws/deploy.sh").read_text()
        self.assertIn('--waf-probes "${WAF_PROBES:-}"', deploy_src)
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            g = ["git", "-c", "init.defaultBranch=main", "-c", "user.name=T", "-c", "user.email=t@e.invalid", "-c", "commit.gpgsign=false"]
            subprocess.run([*g, "init", "-q"], cwd=repo, check=True)
            (repo / "backend/vega").mkdir(parents=True)
            (repo / "backend/Dockerfile.dockerignore").write_text("*\n!backend/vega/**\n")
            (repo / "backend/vega/sample_worker.py").write_text("# v1\n")
            subprocess.run([*g, "add", "."], cwd=repo, check=True)
            subprocess.run([*g, "commit", "-q", "-m", "base"], cwd=repo, check=True)
            base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
            git_dir = subprocess.run(["git", "rev-parse", "--absolute-git-dir"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
            script = str(SOURCE / "infra/aws/deploy_components.py")
            default_live_sha = subprocess.run(
                [sys.executable, script, "live-digest"],
                cwd=repo, check=True, capture_output=True, text=True,
            ).stdout.strip()
            # 1. Same commit + --waf-probes off/on -> api (never none).
            for probes in ("off", "on"):
                same = subprocess.run(
                    [sys.executable, script, "decide", "--git-dir", git_dir, "--target", base_sha,
                     "--deployed-all", base_sha, "--deployed-api", base_sha, "--deployed-worker", base_sha,
                     "--deployed-alerts", base_sha, "--deployed-live-sha", default_live_sha,
                     "--waf-probes", probes, "--deploy-grants", "3"],
                    cwd=repo, capture_output=True, text=True,
                )
                self.assertEqual(same.returncode, 0, same.stderr)
                self.assertIn("AUTO_COMPONENT=api", same.stdout)
                self.assertIn(f"WAF_PROBES={probes}", same.stdout)
            # 1b. Missing --deployed-live-sha on a legacy baseline MUST force 'all' so a kill-switch clear is never skipped (Astra P2-01)!
            missing_digest = subprocess.run(
                [sys.executable, script, "decide", "--git-dir", git_dir, "--target", base_sha,
                 "--deployed-all", base_sha, "--deployed-api", base_sha, "--deployed-worker", base_sha,
                 "--deployed-alerts", base_sha, "--deployed-live-sha", "", "--deploy-grants", "3"],
                cwd=repo, capture_output=True, text=True,
            )
            self.assertEqual(missing_digest.returncode, 0, missing_digest.stderr)
            self.assertIn("AUTO_COMPONENT=all", missing_digest.stdout)
            # 2. Worker-only commit + --waf-probes off -> all (so both worker and WAF probes apply).
            (repo / "backend/vega/sample_worker.py").write_text("# v2\n")
            subprocess.run([*g, "add", "."], cwd=repo, check=True)
            subprocess.run([*g, "commit", "-q", "-m", "worker edit"], cwd=repo, check=True)
            worker_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
            mixed = subprocess.run(
                [sys.executable, script, "decide", "--git-dir", git_dir, "--target", worker_sha,
                 "--deployed-all", base_sha, "--deployed-api", base_sha, "--deployed-worker", base_sha,
                 "--deployed-alerts", base_sha, "--deployed-live-sha", default_live_sha,
                 "--waf-probes", "off", "--deploy-grants", "3"],
                cwd=repo, capture_output=True, text=True,
            )
            self.assertEqual(mixed.returncode, 0, mixed.stderr)
            self.assertIn("AUTO_COMPONENT=all", mixed.stdout)


class DeployFakesDaemonTest(unittest.TestCase):
    def test_wait_live_ingestor_stopped_fails_closed_on_timeout_and_cli_error(self):
        # Committed test for wait_ecs_family_stopped() + wait_live_ingestor_stopped() extracted directly from infra/aws/deploy.sh (Astra P1-06).
        deploy_text = (SOURCE / "infra/aws/deploy.sh").read_text(encoding="utf-8")
        fns = []
        for fn_name in ("call", "wait_ecs_family_stopped", "wait_live_ingestor_stopped"):
            m = re.search(rf"(?m)^{fn_name}\(\) \{{.*?\n\}}", deploy_text, re.S)
            self.assertIsNotNone(m, f"{fn_name}() missing from deploy.sh")
            fns.append(m.group(0))
        fn_body = "\n\n".join(fns)
        py_bin = str(Path(sys.executable).parent)

        def run_wait(fake_aws_body):
            script = f"set -euo pipefail\naws() {{\n{fake_aws_body}\n}}\n{fn_body}\nwait_live_ingestor_stopped\n"
            return subprocess.run(
                ["bash", "-c", script],
                capture_output=True,
                text=True,
                env={"PATH": f"{py_bin}:/usr/bin:/bin", "LIVE_STOP_WAIT_SECONDS": "1", "LIVE_STOP_POLL_SECONDS": "1"},
                timeout=15,
            )

        # 1. Empty / None across RUNNING and STOPPED -> exits 0.
        ok = run_wait('echo "None"')
        self.assertEqual(ok.returncode, 0, ok.stderr)
        # 2. Task stays RUNNING past deadline -> MUST fail closed (non-zero)!
        timeout_res = run_wait(
            'if [[ "$*" == *"list-tasks"* && "$*" == *"RUNNING"* ]]; then echo "arn:aws:ecs:us-east-2:123:task/vega-v2/active"; '
            'elif [[ "$*" == *"list-tasks"* ]]; then echo "None"; '
            'else echo \'{"tasks":[{"taskArn":"arn:aws:ecs:us-east-2:123:task/vega-v2/active","lastStatus":"RUNNING"}],"failures":[]}\'; fi'
        )
        self.assertNotEqual(timeout_res.returncode, 0, "still-running live task past deadline must fail closed")
        # 3. Astra P1-06: RUNNING empty, STOPPED lists a task whose lastStatus is STOPPING -> MUST fail closed!
        stopping_res = run_wait(
            'if [[ "$*" == *"list-tasks"* && "$*" == *"RUNNING"* ]]; then echo "None"; '
            'elif [[ "$*" == *"list-tasks"* && "$*" == *"STOPPED"* ]]; then echo "arn:aws:ecs:us-east-2:123:task/vega-v2/stopping-arn"; '
            'elif [[ "$*" == *"describe-tasks"* ]]; then echo \'{"tasks":[{"taskArn":"arn:aws:ecs:us-east-2:123:task/vega-v2/stopping-arn","lastStatus":"STOPPING"}],"failures":[]}\'; '
            'else return 99; fi'
        )
        self.assertNotEqual(stopping_res.returncode, 0, "STOPPING task (desiredStatus=STOPPED, lastStatus=STOPPING) MUST NOT pass drain check")
        # 3b. Astra P1-06: describe-tasks returns empty tasks[] + per-ARN MISSING failure -> MUST fail closed!
        missing_res = run_wait(
            'if [[ "$*" == *"list-tasks"* && "$*" == *"RUNNING"* ]]; then echo "None"; '
            'elif [[ "$*" == *"list-tasks"* && "$*" == *"STOPPED"* ]]; then echo "arn:aws:ecs:us-east-2:123:task/vega-v2/missing-arn"; '
            'elif [[ "$*" == *"describe-tasks"* ]]; then echo \'{"tasks":[],"failures":[{"arn":"arn:aws:ecs:us-east-2:123:task/vega-v2/missing-arn","reason":"MISSING"}]}\'; '
            'else return 99; fi'
        )
        self.assertNotEqual(missing_res.returncode, 0, "describe-tasks MISSING failure MUST abort drain")
        # 3c. Astra P1-06: 2 ARNs listed, describe-tasks returns 1 STOPPED and 1 omitted/missing -> MUST fail closed!
        partial_res = run_wait(
            'if [[ "$*" == *"list-tasks"* && "$*" == *"RUNNING"* ]]; then echo "None"; '
            'elif [[ "$*" == *"list-tasks"* && "$*" == *"STOPPED"* ]]; then echo "arn:aws:ecs:us-east-2:123:task/vega-v2/t1 arn:aws:ecs:us-east-2:123:task/vega-v2/t2"; '
            'elif [[ "$*" == *"describe-tasks"* ]]; then echo \'{"tasks":[{"taskArn":"arn:aws:ecs:us-east-2:123:task/vega-v2/t1","lastStatus":"STOPPED"}],"failures":[{"arn":"arn:aws:ecs:us-east-2:123:task/vega-v2/t2","reason":"MISSING"}]}\'; '
            'else return 99; fi'
        )
        self.assertNotEqual(partial_res.returncode, 0, "1-of-2 missing ARN in describe-tasks MUST abort drain")
        # 4. RUNNING empty, STOPPED lists a task whose lastStatus is STOPPED and failures=[] -> exits 0!
        stopped_ok = run_wait(
            'if [[ "$*" == *"list-tasks"* && "$*" == *"RUNNING"* ]]; then echo "None"; '
            'elif [[ "$*" == *"list-tasks"* && "$*" == *"STOPPED"* ]]; then echo "arn:aws:ecs:us-east-2:123:task/vega-v2/done-arn"; '
            'elif [[ "$*" == *"describe-tasks"* ]]; then echo \'{"tasks":[{"taskArn":"arn:aws:ecs:us-east-2:123:task/vega-v2/done-arn","lastStatus":"STOPPED"}],"failures":[]}\'; '
            'else return 99; fi'
        )
        self.assertEqual(stopped_ok.returncode, 0, stopped_ok.stderr)
        # 5. AWS CLI error on list-tasks or describe-tasks -> MUST fail closed (non-zero)!
        err_res = run_wait('echo "AccessDenied" >&2; return 255')
        self.assertNotEqual(err_res.returncode, 0, "AWS CLI error during list-tasks must fail closed")
        desc_err = run_wait(
            'if [[ "$*" == *"list-tasks"* && "$*" == *"RUNNING"* ]]; then echo "None"; '
            'elif [[ "$*" == *"list-tasks"* ]]; then echo "arn:aws:ecs:us-east-2:123:task/vega-v2/t1"; '
            'else echo "AccessDenied" >&2; return 255; fi'
        )
        self.assertNotEqual(desc_err.returncode, 0, "AWS CLI error during describe-tasks must fail closed")

        # 6. Claude R4 P1-2: Older STOPPED task T0 ages out (MISSING) while T1 runs then stops -> MUST return 0!
        self.assertIn("LIVE_STOP_WAIT_SECONDS:-120", deploy_text, "Claude R4 P2-10: default live stop wait should be 120s")
        p1_2_script = f"""set -euo pipefail
{fn_body}
ITER=0
call() {{
  if [ "$1 $2" = "ecs list-tasks" ]; then
    case " $* " in
      *" RUNNING "*) ITER=$((ITER+1)); [ $ITER -le 3 ] && AWS_OUT="arn:T1" || AWS_OUT="";;
      *" STOPPED "*) [ $ITER -le 3 ] && AWS_OUT="arn:T0" || AWS_OUT="arn:T1";;
    esac
    AWS_CODE=
    return 0
  fi
  AWS_OUT='{{"tasks":[{{"taskArn":"arn:T1","lastStatus":"STOPPED"}}],"failures":[{{"arn":"arn:T0","reason":"MISSING"}}]}}'
  AWS_CODE=
  return 0
}}
wait_ecs_family_stopped vega-v2-daily 4 0 "daily task" nohold
"""
        aged_out_ok = subprocess.run(
            ["bash", "-c", p1_2_script],
            capture_output=True,
            text=True,
            env={"PATH": f"{py_bin}:/usr/bin:/bin"},
            timeout=15,
        )
        self.assertEqual(aged_out_ok.returncode, 0, f"Claude R4 P1-2: aged-out STOPPED task T0 while T1 stops must succeed: {aged_out_ok.stderr}")

        # 7. Claude R4 P1-2: Task T1 ever seen in RUNNING turning MISSING MUST STILL fail closed (exit 1)!
        running_missing_script = f"""set -euo pipefail
{fn_body}
ITER=0
call() {{
  if [ "$1 $2" = "ecs list-tasks" ]; then
    case " $* " in
      *" RUNNING "*) ITER=$((ITER+1)); [ $ITER -le 1 ] && AWS_OUT="arn:T1" || AWS_OUT="";;
      *" STOPPED "*) AWS_OUT="";;
    esac
    AWS_CODE=
    return 0
  fi
  AWS_OUT='{{"tasks":[],"failures":[{{"arn":"arn:T1","reason":"MISSING"}}]}}'
  AWS_CODE=
  return 0
}}
wait_ecs_family_stopped vega-v2-daily 1 0 "daily task" nohold
"""
        running_missing = subprocess.run(
            ["bash", "-c", running_missing_script],
            capture_output=True,
            text=True,
            env={"PATH": f"{py_bin}:/usr/bin:/bin"},
            timeout=15,
        )
        self.assertNotEqual(running_missing.returncode, 0, "Claude R4 P1-2: task seen in RUNNING turning MISSING MUST fail closed")

    def test_alerts_only_preserves_watch_live_and_fails_closed_on_describe_error(self):
        # Astra P2-07: alerts-only deploy MUST fail closed if describe-stacks vega-v2-alerts errors (never silently WatchLive=false!).
        deploy_text = (SOURCE / "infra/aws/deploy.sh").read_text(encoding="utf-8")
        m_call = re.search(r"(?m)^call\(\) \{.*?\n\}", deploy_text, re.S)
        self.assertIsNotNone(m_call)
        # Extract the alerts-only LIVE_PROVIDER preservation block inside `if [ "$COMPONENTS" = alerts ]; then ... fi`
        m_block = re.search(r"  if \[ -z \"\$\{LIVE_PROVIDER:-\}\" \]; then\n(.*?)\n  fi\nfi\nif \[ \"\$COMPONENTS\" = all \]; then", deploy_text, re.S)
        self.assertIsNotNone(m_block, "alerts-only WatchLive lookup block missing from deploy.sh")
        block = "if [ -z \"${LIVE_PROVIDER:-}\" ]; then\n" + m_block.group(1) + "\nfi\n"
        # 1. describe-stacks exits 255 (transient/access error) -> MUST exit non-zero (NEVER set WatchLive=false)!
        fail_script = f"set -euo pipefail\n{m_call.group(0)}\naws() {{ echo 'Throttling' >&2; return 255; }}\nLIVE_PROVIDER=\n{block}echo \"LP=$LIVE_PROVIDER\"\n"
        res_fail = subprocess.run(["bash", "-c", fail_script], capture_output=True, text=True, timeout=10)
        self.assertNotEqual(res_fail.returncode, 0, f"describe-stacks error must abort alerts-only deploy, got stdout={res_fail.stdout!r}")
        # 2. describe-stacks returns true -> preserves LIVE_PROVIDER=deployed (WatchLive=true)!
        ok_script = f"set -euo pipefail\n{m_call.group(0)}\naws() {{ echo 'true'; }}\nLIVE_PROVIDER=\n{block}echo \"LP=$LIVE_PROVIDER\"\n"
        res_ok = subprocess.run(["bash", "-c", ok_script], capture_output=True, text=True, timeout=10)
        self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
        self.assertIn("LP=deployed", res_ok.stdout)
        # 3. describe-stacks returns ValidationError does not exist -> allowed (first install, WatchLive=false)!
        absent_script = (
            f"set -euo pipefail\n{m_call.group(0)}\n"
            "aws() { echo 'An error occurred (ValidationError) when calling the DescribeStacks operation: Stack with id vega-v2-alerts does not exist' >&2; return 255; }\n"
            f"LIVE_PROVIDER=\n{block}echo \"LP=$LIVE_PROVIDER\"\n"
        )
        res_absent = subprocess.run(["bash", "-c", absent_script], capture_output=True, text=True, timeout=10)
        self.assertEqual(res_absent.returncode, 0, res_absent.stderr)
        self.assertIn("LP=", res_absent.stdout)

    def test_paused_daemon_request_aborts_when_client_is_killed(self):
        # Codex P2 on PR #301: when a paused client shim is SIGKILLed, the daemon must abort without
        # logging "resumed" or executing aws(argv) and mutating shared FAKE_STATE.
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bin_dir = deploy_fakes.install(tmp / "bin")
            state_path = tmp / "state.json"
            log_path = tmp / "calls.log"
            state = {
                "account": ACCOUNT,
                "region": "us-east-2",
                "params": {},
                "stacks": {},
                "faults": {"pause": {"run": "killed-client", "call": ["ssm", "put-parameter"]}},
            }
            state_path.write_text(json.dumps(state))
            env = {
                **os.environ,
                "FAKE_STATE": str(state_path),
                "FAKE_LOG": str(log_path),
                "FAKE_RUN": "killed-client",
            }
            proc = subprocess.Popen(
                [str(bin_dir / "aws"), "ssm", "put-parameter", "--name", "/vega/v2/should-not-write", "--type", "String", "--value", "mutated"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if log_path.exists() and '"paused"' in log_path.read_text():
                    break
                time.sleep(0.02)
            self.assertTrue(log_path.exists() and '"paused"' in log_path.read_text(), "client never reached pause_point")
            proc.kill()
            proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()
            # Give the daemon handler ample time to detect EOF and exit (or erroneously mutate state).
            time.sleep(0.3)
            after_state = json.loads(state_path.read_text())
            entries = [json.loads(line) for line in log_path.read_text().splitlines() if line.strip()]
            self.assertEqual(after_state["params"], {}, "killed paused client must not mutate FAKE_STATE")
            self.assertEqual([e["tool"] for e in entries], ["paused"], f"expected only paused entry, got {entries}")


if __name__ == "__main__":
    unittest.main()
