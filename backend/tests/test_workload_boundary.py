"""The stacks' roles cannot be made stronger than the workloads need (security review of 23 November 2026, ported
10 December 2026; infra/aws/README.md, The workload boundary).

vega-v2-cloudformation creates the roles of the stacks vega-v2-api, vega-v2-worker, vega-v2-live and vega-v2-account,
and vega-v2-deploy hands it any template of a vega-v2-* stack: without a limit, a template could create a role with
AdministratorAccess and run a function or a task with it. Every one of those roles carries the permissions boundary
vega-v2-workload-boundary (deploy-roles.yaml, WorkloadBoundary): a role's rights are its own policies cut to it. Here:

- every AWS::IAM::Role of the stacks deployed through vega-v2-cloudformation carries exactly that boundary;
- the boundary covers every Allow (action, resource, condition) of every such role, as deployed (deploy.sh's parameters,
  the names CloudFormation gives), and what AmazonECSTaskExecutionRolePolicy gives the roles that attach it (the pull of
  their tasks' images, their tasks' logs): the boundary takes no right from a workload;
- the KMS decryption behind their SecureString and Secrets Manager reads, through SSM and Secrets Manager only;
- the boundary grants no wildcard action, nothing of STS, nothing of IAM but the passing of the worker's and live
  stack's roles to ECS tasks (never vega-v2-cloudformation, vega-v2-deploy or vega-v2-pilot), and fits IAM's limit of a
  managed policy (6,144 characters, whitespace not counted);
- those stacks hold no other IAM resource (a managed policy, a user, a group, an instance profile) and attach no managed
  policy but AmazonECSTaskExecutionRolePolicy;
- vega-v2-cloudformation may set the boundary on a role that lacks it (AWS::IAM::Role's update handler,
  fixtures/cfn-handlers.json), and the roles stack names it in its output WorkloadBoundary, which deploy.sh requires
  before a run that deploys roles (test_account_deploy.py runs it).

The templates are read by cfn_template.py (no YAML library in the suites); where PyYAML is installed, its reading of
every template is compared with that one. Not verifiable here: AWS's own evaluation of these policies.
"""
import itertools
import json
from pathlib import Path
import re
import unittest

from cfn_template import ACCOUNT, AWS, BOUNDARY_ARN, REGION, Stack, covers, decision, load, policy, role_policies

HANDLERS = json.loads((Path(__file__).parent / "fixtures/cfn-handlers.json").read_text())
DEPLOY = (AWS / "deploy.sh").read_text()
RELEASES = f"vega-v2-releases-{ACCOUNT}-{REGION}"
# The base's master secret, which RDS names rds!db-<id> (database.yaml, ManageMasterUserPassword), its ARN ending with
# the six characters Secrets Manager adds.
MASTER_SECRET = f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:rds!db-0f1e2d3c-4b5a-6978-8091-a2b3c4d5e6f7-AbCdEf"
IMAGE = "0123456789ab"
# What deploy.sh gives a stack where it does not keep the template's default: the images (an identity), the archive
# sources' bucket (the release bucket unless ARCHIVE_SOURCES_BUCKET names another) and the optional keys, by the names
# step 2 finds in SSM.
DEPLOYED = {
    "worker.yaml": {"ImageTag": IMAGE, "TaskImageTag": IMAGE, "ArchiveSourcesBucket": RELEASES, "OddsApiKeyParameter": "/vega/v2/odds-api-key",
                    "YoutubeApiKeyParameter": "/vega/v2/youtube-api-key", "VkApiTokenParameter": "/vega/v2/vk-api-token",
                    "ChinaHighlightsApiKeyParameter": "/vega/v2/china-highlights-api-key",
                    "ChinaHighlightsApiBaseParameter": "/vega/v2/china-highlights-api-base"},
    "live.yaml": {"ImageTag": IMAGE},
}
IMPORTS = {"vega-v2-db-master-secret": MASTER_SECRET}
# The stacks with roles, by template, and the roles they hold on 10 December 2026 (at least these).
WORKLOADS = {"api.yaml": "vega-v2-api", "worker.yaml": "vega-v2-worker", "live.yaml": "vega-v2-live", "account.yaml": "vega-v2-account"}
KNOWN_ROLES = {
    "api.yaml": {"RuntimeRole"},
    "worker.yaml": {"ExecutionRole", "DailyTaskRole", "PannaTaskRole", "TaskRole", "ArchiveRole", "PannaScheduleRole"},
    "live.yaml": {"ReadRole", "WebhookRole", "IngestorExecutionRole", "IngestorRole", "SchedulerRole"},
    "account.yaml": {"StoreRole", "FrontRole"},
}
# Every stack the Deploy deploys, through vega-v2-cloudformation (deploy.sh: `stack <name> <template>`).
THROUGH_THE_ROLE = {"vega-v2-database": "database.yaml", "vega-v2-worker": "worker.yaml", "vega-v2-live": "live.yaml",
                    "vega-v2-api": "api.yaml", "vega-v2-waf": "waf.yaml", "vega-v2-edge-logs": "edge-logs.yaml",
                    "vega-v2-alerts": "alerts.yaml", "vega-v2-alerts-edge": "alerts-edge.yaml", "vega-v2-account": "account.yaml"}
EAST = {"vega-v2-waf", "vega-v2-edge-logs", "vega-v2-alerts-edge"}
ECS_EXECUTION = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
# AmazonECSTaskExecutionRolePolicy (AWS managed, version 1): these six actions on every resource. The boundary gives
# them where the roles that attach it use them: their tasks' images and log groups.
ECS_EXECUTION_ACTIONS = ["ecr:GetAuthorizationToken", "ecr:BatchCheckLayerAvailability", "ecr:GetDownloadUrlForLayer",
                         "ecr:BatchGetImage", "logs:CreateLogStream", "logs:PutLogEvents"]
PREFIXES = ("vega-v2-worker-", "vega-v2-api-", "vega-v2-live-", "vega-v2-account-")
FOREIGN_ROLES = ("vega-v2-cloudformation", "vega-v2-deploy", "vega-v2-pilot")
KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/0f1e2d3c-4b5a-6978-8091-a2b3c4d5e6f7"
LIMIT = 6144


def stack(file):
    return Stack(file, WORKLOADS.get(file) or next(n for n, f in THROUGH_THE_ROLE.items() if f == file),
                 DEPLOYED.get(file), IMPORTS, "us-east-1" if f"vega-v2-{file[:-5]}" in EAST else REGION)


def roles_stack():
    return Stack("deploy-roles.yaml", "vega-v2-deploy-roles")


def boundary():
    """The boundary's statements, as deployed; the test fails when deploy-roles.yaml has none."""
    roles = roles_stack()
    resource = roles.resources.get("WorkloadBoundary")
    assert resource, "deploy-roles.yaml has no WorkloadBoundary"
    assert resource["Type"] == "AWS::IAM::ManagedPolicy", resource["Type"]
    assert roles.one(resource["Properties"]["ManagedPolicyName"]) == "vega-v2-workload-boundary"
    return policy(resource["Properties"]["PolicyDocument"], roles, "deploy-roles.yaml:WorkloadBoundary")


def instance(text):
    """One string an IAM pattern matches."""
    return text.replace("*", "x0").replace("?", "y")


def implied(wider, narrower):
    """Every request that meets the conditions of `narrower` (a role's statement) meets those of `wider` (the boundary's)."""
    for operator, keys in wider.conditions.items():
        for key, values in keys.items():
            equal = operator.replace("Like", "Equals")
            given = narrower.conditions.get(operator, {}).get(key) or narrower.conditions.get(equal, {}).get(key)
            if not given:
                return False
            if operator.endswith("Like"):
                if not all(any(covers(w, n) for w in values) for n in given):
                    return False
            elif not set(given) <= set(values):
                return False
    return True


def covering(statements, action, resource, needed):
    """The boundary's Allow statements that cover `action` on `resource` under the conditions of `needed`."""
    return [s for s in statements if s.effect == "Allow"
            and any(covers(a.lower(), action.lower()) for a in s.actions)
            and any(covers(r, resource) for r in s.resources)
            and implied(s, needed)]


def contexts(statement):
    """Request contexts that meet a role statement's conditions (one per value of each key)."""
    entries = []
    for operator, keys in statement.conditions.items():
        for key, values in keys.items():
            many = operator.startswith("ForAllValues:") or operator.startswith("ForAnyValue:")
            entries.append([(key, [instance(v)] if many else instance(v)) for v in values])
    return [dict(chosen) for chosen in itertools.product(*entries)] or [{}]


def execution_needs(workload, logical):
    """(action, resource) of AmazonECSTaskExecutionRolePolicy that the role's tasks use: their images' repositories and
    their log groups, read from the task definitions whose execution role it is."""
    needs = set()
    for name, resource in workload.resources.items():
        props = resource.get("Properties") or {}
        if resource["Type"] != "AWS::ECS::TaskDefinition" or props.get("ExecutionRoleArn") != {"Fn::GetAtt": [logical, "Arn"]}:
            continue
        for container in props["ContainerDefinitions"]:
            for image in workload.resolve(container["Image"]):
                registry = re.fullmatch(rf"{ACCOUNT}\.dkr\.ecr\.{workload.region}\.amazonaws\.com/([a-z0-9._/-]+):[a-f0-9]+", image)
                assert registry, f"{workload.file}:{name}: an image outside this account's registry: {image}"
                repository = f"arn:aws:ecr:{workload.region}:{ACCOUNT}:repository/{registry[1]}"
                needs |= {(a, repository) for a in ECS_EXECUTION_ACTIONS if a.startswith("ecr:") and a != "ecr:GetAuthorizationToken"}
            needs.add(("ecr:GetAuthorizationToken", "*"))
            options = container["LogConfiguration"]["Options"]
            group = workload.one(options["awslogs-group"])
            stream = f"{workload.one(options['awslogs-stream-prefix'])}/{container['Name']}/0123456789abcdef"
            for action in ("logs:CreateLogStream", "logs:PutLogEvents"):
                needs.add((action, f"arn:aws:logs:{workload.region}:{ACCOUNT}:log-group:{group}"))
                needs.add((action, f"arn:aws:logs:{workload.region}:{ACCOUNT}:log-group:{group}:log-stream:{stream}"))
    return needs


class BoundaryOnEveryRoleTest(unittest.TestCase):
    def test_every_role_of_the_stacks_carries_exactly_the_boundary(self):
        seen, wrong = {}, []
        for name, file in THROUGH_THE_ROLE.items():
            workload = stack(file)
            for logical, role in workload.roles().items():
                seen.setdefault(file, set()).add(logical)
                given = role["Properties"].get("PermissionsBoundary")
                if given is None or workload.resolve(given) != [BOUNDARY_ARN]:
                    wrong.append(f"{file}:{logical}: {given!r}")
        for file, names in KNOWN_ROLES.items():
            self.assertLessEqual(names, seen.get(file, set()), f"{file}: a role is missing from the reading")
        self.assertGreaterEqual(sum(len(v) for v in seen.values()), 14)
        self.assertEqual(wrong, [], "roles without the boundary vega-v2-workload-boundary")

    def test_the_stacks_deployed_through_the_cloudformation_role_are_these(self):
        deployed = dict(re.findall(r"(?m)^\s*(?:api\(\) \{ )?stack (vega-v2-[\w-]+) ([\w-]+\.yaml)\b", DEPLOY))
        self.assertEqual(deployed, THROUGH_THE_ROLE)

    def test_those_stacks_hold_no_other_iam_resource_and_attach_only_the_ecs_execution_policy(self):
        found, attached = [], []
        for file in THROUGH_THE_ROLE.values():
            workload = stack(file)
            for logical, resource in workload.resources.items():
                if resource["Type"].startswith("AWS::IAM::") and resource["Type"] != "AWS::IAM::Role":
                    found.append(f"{file}:{logical} {resource['Type']}")
            for logical, role in workload.roles().items():
                for arn in role["Properties"].get("ManagedPolicyArns") or []:
                    if workload.resolve(arn) != [ECS_EXECUTION]:
                        attached.append(f"{file}:{logical} {arn!r}")
        self.assertEqual(found, [], "an IAM resource other than a role (managed policy, policy, user, group, instance profile)")
        self.assertEqual(attached, [], "a managed policy other than AmazonECSTaskExecutionRolePolicy")


class BoundaryCoversTheRolesTest(unittest.TestCase):
    def test_the_deployed_values_are_deploy_sh_s(self):
        self.assertIn('[ -z "$ARCHIVES" ] && ARCHIVES=$RELEASES', DEPLOY)
        for name, value in DEPLOYED["worker.yaml"].items():
            if name.endswith("Parameter") and value.startswith("/"):
                self.assertIn(f"--name {value} ", DEPLOY, name)
                self.assertIn(f'{name}="$', DEPLOY, name)

    def test_the_boundary_covers_every_right_of_every_role(self):
        bounds = boundary()
        missing, checked = [], 0
        for file in WORKLOADS:
            workload = stack(file)
            for logical in workload.roles():
                for statement in role_policies(workload, logical):
                    if statement.effect != "Allow":
                        continue
                    for action, resource in itertools.product(statement.actions, statement.resources):
                        checked += 1
                        if not covering(bounds, action, resource, statement):
                            missing.append(f"{file}:{logical}: {action} on {resource} {statement.conditions or ''}")
                            continue
                        for context in contexts(statement):
                            if decision(bounds, action, instance(resource), context) != "allow":
                                missing.append(f"{file}:{logical}: {action} on {instance(resource)} with {context} (evaluated)")
        self.assertGreater(checked, 60, "the roles' statements were read")
        self.assertEqual(missing, [])

    def test_the_boundary_covers_the_ecs_execution_policy_of_the_roles_that_attach_it(self):
        bounds = boundary()
        missing, attaching = [], []
        for file in WORKLOADS:
            workload = stack(file)
            for logical, role in workload.roles().items():
                if ECS_EXECUTION not in [workload.one(a) for a in role["Properties"].get("ManagedPolicyArns") or []]:
                    continue
                attaching.append(f"{file}:{logical}")
                needs = execution_needs(workload, logical)
                self.assertTrue(needs, f"{file}:{logical}: no task definition runs with it")
                for action, resource in sorted(needs):
                    if decision(bounds, action, resource) != "allow":
                        missing.append(f"{file}:{logical}: {action} on {resource}")
        self.assertEqual(sorted(attaching), ["live.yaml:IngestorExecutionRole", "worker.yaml:ExecutionRole"])
        self.assertEqual(missing, [])

    def test_the_secrets_keys_through_ssm_and_secrets_manager_only(self):
        bounds = boundary()
        services = {"ssm": f"ssm.{REGION}.amazonaws.com", "secretsmanager": f"secretsmanager.{REGION}.amazonaws.com"}
        readers = set()
        for file in WORKLOADS:
            workload = stack(file)
            for logical in workload.roles():
                for statement in role_policies(workload, logical):
                    for action in statement.actions:
                        if statement.effect == "Allow" and action in ("ssm:GetParameter", "ssm:GetParameters", "secretsmanager:GetSecretValue"):
                            readers.add(action.split(":")[0])
        self.assertEqual(readers, {"ssm", "secretsmanager"})
        for service in readers:
            self.assertEqual(decision(bounds, "kms:Decrypt", KEY, {"kms:ViaService": services[service]}), "allow", service)
        for context in ({}, {"kms:ViaService": f"s3.{REGION}.amazonaws.com"}, {"kms:ViaService": f"ssm.us-east-1.amazonaws.com"}):
            self.assertEqual(decision(bounds, "kms:Decrypt", KEY, context), "implicit", context)
        kms = [s for s in bounds if any(a.lower().startswith("kms:") for a in s.actions)]
        self.assertEqual([a for s in kms for a in s.actions], ["kms:Decrypt"], "kms:Decrypt alone, in one statement")
        self.assertEqual(list(kms[0].conditions), ["StringEquals"])
        self.assertEqual(list(kms[0].conditions["StringEquals"]), ["kms:ViaService"])
        self.assertEqual(sorted(kms[0].conditions["StringEquals"]["kms:ViaService"]), sorted(services.values()))


class BoundaryShapeTest(unittest.TestCase):
    def test_no_wildcard_action_no_sts_and_no_iam_but_passing_task_roles(self):
        bounds = boundary()
        self.assertEqual({s.effect for s in bounds}, {"Allow"})
        actions = [a for s in bounds for a in s.actions]
        self.assertEqual([a for a in actions if "*" in a or "?" in a], [], "a wildcard action")
        self.assertEqual([a for a in actions if a.lower().startswith("sts:")], [], "an STS action")
        self.assertEqual({a for a in actions if a.lower().startswith("iam:")}, {"iam:PassRole"})
        passing = [s for s in bounds if "iam:PassRole" in s.actions]
        for s in passing:
            self.assertEqual(s.actions, ["iam:PassRole"], s)
            self.assertEqual(s.conditions, {"StringEquals": {"iam:PassedToService": ["ecs-tasks.amazonaws.com"]}}, s)
            for resource in s.resources:
                self.assertTrue(any(covers(f"arn:aws:iam::{ACCOUNT}:role/{p}*", resource) for p in ("vega-v2-worker-", "vega-v2-live-")), resource)
        to_tasks = {"iam:PassedToService": "ecs-tasks.amazonaws.com"}
        for name in FOREIGN_ROLES:
            for context in (to_tasks, {"iam:PassedToService": "lambda.amazonaws.com"}, {}):
                self.assertEqual(decision(bounds, "iam:PassRole", f"arn:aws:iam::{ACCOUNT}:role/{name}", context), "implicit", name)
        self.assertEqual(decision(bounds, "iam:PassRole", f"arn:aws:iam::{ACCOUNT}:role/vega-v2-worker-TaskRole-ABC", to_tasks), "allow")
        self.assertEqual(decision(bounds, "iam:PassRole", f"arn:aws:iam::{ACCOUNT}:role/vega-v2-api-RuntimeRole-ABC", to_tasks), "implicit")
        self.assertEqual(decision(bounds, "iam:PassRole", f"arn:aws:iam::{ACCOUNT}:role/vega-v2-worker-TaskRole-ABC",
                                  {"iam:PassedToService": "lambda.amazonaws.com"}), "implicit")
        for action in ("iam:CreateRole", "iam:AttachRolePolicy", "iam:PutRolePolicy", "sts:AssumeRole", "iam:CreatePolicyVersion"):
            self.assertEqual(decision(bounds, action, f"arn:aws:iam::{ACCOUNT}:role/vega-v2-worker-x"), "implicit", action)

    def test_the_boundary_fits_a_managed_policy(self):
        boundary()
        roles = roles_stack()
        document = roles.render(roles.resources["WorkloadBoundary"]["Properties"]["PolicyDocument"])
        text = json.dumps(document, separators=(",", ":"))
        self.assertNotIn("${", text)
        size = len(re.sub(r"\s", "", text))
        self.assertLessEqual(len(text), LIMIT, f"{len(text)} characters (whitespace not counted: {size})")


class PolicySizeTest(unittest.TestCase):
    """IAM's limits, whitespace not counted: a role's inline policies together 10,240 characters, a managed policy 6,144.
    An update of the roles stack beyond either fails; vega-v2-cloudformation's inline policy is near its limit (8,753
    characters on 10 December 2026, before the boundary's statements)."""

    def test_the_roles_stack_s_policies_fit_iam_s_limits(self):
        roles = roles_stack()

        def size(document):
            return len(re.sub(r"\s", "", json.dumps(roles.render(document), separators=(",", ":"))))
        sizes = {}
        for logical, resource in roles.resources.items():
            props = resource.get("Properties") or {}
            if resource["Type"] == "AWS::IAM::Role":
                sizes[logical] = (sum(size(p["PolicyDocument"]) for p in props.get("Policies") or []), 10240)
            elif resource["Type"] == "AWS::IAM::ManagedPolicy":
                sizes[logical] = (size(props["PolicyDocument"]), 6144)
        self.assertIn("CloudFormationRole", sizes)
        self.assertEqual({k: v for k, v in sizes.items() if v[0] > v[1]}, {}, sizes)


class CloudFormationRoleSetsTheBoundaryTest(unittest.TestCase):
    def role(self):
        roles = roles_stack()
        return role_policies(roles, "CloudFormationRole")

    def test_the_role_handler_s_boundary_actions_are_in_the_fixture(self):
        update = HANDLERS["types"]["AWS::IAM::Role"]["handlers"]["update"]
        self.assertIn("iam:PutRolePermissionsBoundary", update)
        self.assertIn("iam:DeleteRolePermissionsBoundary", update)
        self.assertNotIn("iam:DeleteRolePermissionsBoundary", HANDLERS["types"]["AWS::IAM::Role"]["handlers"]["delete"])

    def test_the_cloudformation_role_may_set_the_boundary_on_the_four_stacks_roles(self):
        policy_ = self.role()
        for prefix in PREFIXES:
            role = f"arn:aws:iam::{ACCOUNT}:role/{prefix}Role-ABC"
            self.assertEqual(decision(policy_, "iam:PutRolePermissionsBoundary", role, {"iam:PermissionsBoundary": BOUNDARY_ARN}), "allow", prefix)
            other = f"arn:aws:iam::{ACCOUNT}:policy/another"
            self.assertNotEqual(decision(policy_, "iam:PutRolePermissionsBoundary", role, {"iam:PermissionsBoundary": other}), "allow", prefix)
        for name in FOREIGN_ROLES:
            self.assertNotEqual(decision(policy_, "iam:PutRolePermissionsBoundary", f"arn:aws:iam::{ACCOUNT}:role/{name}",
                                         {"iam:PermissionsBoundary": BOUNDARY_ARN}), "allow", name)

    def test_the_rollback_of_the_update_that_sets_it_may_take_it_off(self):
        """Phase 1: a stack update that sets the boundary and fails is rolled back by the same handler, which takes the
        boundary off (iam:DeleteRolePermissionsBoundary): without it the stack is left UPDATE_ROLLBACK_FAILED."""
        policy_ = self.role()
        for prefix in PREFIXES:
            role = f"arn:aws:iam::{ACCOUNT}:role/{prefix}Role-ABC"
            self.assertEqual(decision(policy_, "iam:DeleteRolePermissionsBoundary", role, {"iam:PermissionsBoundary": BOUNDARY_ARN}), "allow", prefix)

    def test_the_roles_stack_names_the_boundary_and_deploy_sh_requires_it(self):
        """An output of its own, not a new DeployGrants version: the Deploy of the commit before this change accepts
        DeployGrants 2 or 3 only (and its worker-only and auto paths 3), so the owner can update the roles stack first
        without stopping a Deploy of main."""
        roles = roles_stack()
        self.assertEqual(roles.doc["Outputs"].get("WorkloadBoundary"), {"Value": {"Ref": "WorkloadBoundary"}})
        self.assertEqual(roles.resolve(roles.doc["Outputs"]["WorkloadBoundary"]["Value"]), [BOUNDARY_ARN])
        self.assertIn('case "$(output vega-v2-deploy-roles WorkloadBoundary)" in', DEPLOY)


class ReaderTest(unittest.TestCase):
    """cfn_template.py reads every template as PyYAML does, where PyYAML is installed (not in CI: the suites install
    backend/requirements.txt only); and refuses what it does not read."""

    def test_the_reader_refuses_what_it_does_not_read(self):
        for text in ("a: &x 1\nb: *x\n", "a: 1\n---\nb: 2\n", "a: !Foo x\n", "a:\n  b: 1\n   c: 2\n", "a: [1, 2\n", "a: 'x\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                load(text)

    def test_the_reader_reads_every_template_as_pyyaml_does(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed (the suites' requirements do not hold it)")
        import cfn_template

        class Loader(yaml.SafeLoader):
            pass

        def construct(loader, suffix, node):
            if isinstance(node, yaml.ScalarNode):
                value = loader.construct_scalar(node)
            elif isinstance(node, yaml.SequenceNode):
                value = loader.construct_sequence(node, deep=True)
            else:
                value = loader.construct_mapping(node, deep=True)
            return cfn_template.tagged(suffix, value)
        Loader.add_multi_constructor("!", construct)
        resolver, constructor = yaml.resolver.Resolver(), yaml.constructor.SafeConstructor()

        def plain(value):
            if isinstance(value, cfn_template.Plain):
                tag = resolver.resolve(yaml.nodes.ScalarNode, str(value), (True, False))
                return constructor.construct_object(yaml.nodes.ScalarNode(tag, str(value)))
            if isinstance(value, dict):
                return {str(k): plain(v) for k, v in value.items()}
            if isinstance(value, list):
                return [plain(v) for v in value]
            return value

        files = sorted(AWS.glob("*.yaml"))
        self.assertGreaterEqual(len(files), 11)
        for path in files:
            with self.subTest(template=path.name):
                text = path.read_text()
                self.assertEqual(json.dumps(plain(load(text)), sort_keys=True, default=str),
                                 json.dumps(yaml.load(text, Loader=Loader), sort_keys=True, default=str))


if __name__ == "__main__":
    unittest.main()
