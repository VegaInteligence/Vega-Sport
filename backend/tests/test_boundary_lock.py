"""Phase 2 of the workload boundary, the lock (infra/aws/README.md, The workload boundary; deployed by the owner once
phase 1's check prints nothing): vega-v2-cloudformation can no longer make a role without vega-v2-workload-boundary,
take it off, or change it, and vega-v2-deploy can no longer change the roles stack.

- vega-v2-cloudformation (its inline policy and the managed policies it takes) allows iam:CreateRole, iam:PutRolePolicy
  and iam:PutRolePermissionsBoundary only with iam:PermissionsBoundary = the boundary, iam:AttachRolePolicy only with it
  and iam:PolicyARN = AmazonECSTaskExecutionRolePolicy, and no other statement allows them; it explicitly denies those
  four when the boundary is another or none, iam:DeleteRolePermissionsBoundary, and any change of the boundary policy;
- IAM's evaluation of those statements (cfn_template.decision: an explicit Deny wins, then an Allow, else refused):
  a role made without the boundary, AdministratorAccess attached, the boundary taken off or edited are all refused, and
  what AWS::IAM::Role's handlers do to a role of the four stacks that carries it is allowed (fixtures/cfn-handlers.json);
- vega-v2-deploy explicitly denies every action that changes the stack vega-v2-deploy-roles (cloudformation:* would also
  deny the DescribeStacks with which deploy.sh's preflight reads its outputs), and every call of the Deploy
  (test_deploy_grants.CALLS) stays allowed.

Not verifiable here: AWS's own evaluation (the README gives the owner's aws iam simulate-principal-policy commands).
"""
import json
from pathlib import Path
import unittest

from cfn_template import ACCOUNT, BOUNDARY_ARN, REGION, Stack, decision, matches, role_policies
import test_deploy_grants

HANDLERS = json.loads((Path(__file__).parent / "fixtures/cfn-handlers.json").read_text())
ECS_EXECUTION = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
ADMIN = "arn:aws:iam::aws:policy/AdministratorAccess"
LOCKED = ("iam:CreateRole", "iam:PutRolePolicy", "iam:PutRolePermissionsBoundary", "iam:AttachRolePolicy")
PREFIXES = ("vega-v2-worker-", "vega-v2-api-", "vega-v2-live-", "vega-v2-account-")
POLICY_EDITS = ("iam:CreatePolicyVersion", "iam:SetDefaultPolicyVersion", "iam:DeletePolicyVersion", "iam:DeletePolicy")
BOUNDED = {"iam:PermissionsBoundary": BOUNDARY_ARN}
# The CloudFormation actions that take a stack (IAM's Service Authorization Reference, as cfn-lint 1.43.0 bundles it,
# data/AdditionalSpecs/Policies.json, read on 10 December 2026). The reads stay allowed on the roles stack.
STACK_ACTIONS = ("CancelUpdateStack", "ContinueUpdateRollback", "CreateChangeSet", "CreateStack", "CreateStackRefactor",
                 "DeleteChangeSet", "DeleteStack", "DescribeChangeSet", "DescribeChangeSetHooks", "DescribeEvents",
                 "DescribeStackEvents", "DescribeStackRefactor", "DescribeStackResource", "DescribeStackResourceDrifts",
                 "DescribeStackResources", "DescribeStacks", "DetectStackDrift", "DetectStackResourceDrift", "ExecuteChangeSet",
                 "ExecuteStackRefactor", "GetStackPolicy", "GetTemplate", "GetTemplateSummary", "ListChangeSets",
                 "ListHookResults", "ListStackRefactorActions", "ListStackRefactors", "ListStackResources",
                 "RecordHandlerProgress", "RollbackStack", "SetStackPolicy", "SignalResource", "TagResource", "UntagResource",
                 "UpdateStack", "UpdateTerminationProtection")
READS = ("Describe", "Get", "List")
ROLES_STACK = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/vega-v2-deploy-roles/0aa0a000-0000-0000-0000-000000000000"


def roles_stack():
    return Stack("deploy-roles.yaml", "vega-v2-deploy-roles")


def role(prefix):
    return f"arn:aws:iam::{ACCOUNT}:role/{prefix}Role-A1B2C3D4E5F6"


class CloudFormationRoleStatementsTest(unittest.TestCase):
    def setUp(self):
        self.policy = role_policies(roles_stack(), "CloudFormationRole")

    def matching(self, action, effect):
        """The statements of `effect` whose actions take `action` (IAM's wildcards, without case)."""
        return [s for s in self.policy if s.effect == effect and any(matches(action, a, case=False) for a in s.actions)]

    def test_the_locked_actions_are_allowed_only_with_the_boundary(self):
        for action in LOCKED:
            allowing = self.matching(action, "Allow")
            self.assertTrue(allowing, f"{action}: no statement allows it")
            for statement in allowing:
                self.assertEqual(statement.conditions.get("StringEquals", {}).get("iam:PermissionsBoundary"), [BOUNDARY_ARN], f"{action}: {statement}")
                self.assertTrue(all(any(r.startswith(f"arn:aws:iam::{ACCOUNT}:role/{p}") for p in PREFIXES) for r in statement.resources), statement)
                if action == "iam:AttachRolePolicy":
                    self.assertEqual(statement.conditions.get("ArnEquals", {}).get("iam:PolicyARN"), [ECS_EXECUTION], statement)

    def test_the_explicit_denies(self):
        denying = [s for s in self.policy if s.effect == "Deny"]
        locked = [s for s in denying if set(LOCKED) <= set(s.actions)]
        self.assertEqual(len(locked), 1, denying)
        self.assertEqual(locked[0].resources, ["*"])
        self.assertEqual(locked[0].conditions, {"StringNotEquals": {"iam:PermissionsBoundary": [BOUNDARY_ARN]}})
        removal = [s for s in denying if "iam:DeleteRolePermissionsBoundary" in s.actions]
        self.assertEqual([(s.resources, s.conditions) for s in removal], [(["*"], {})])
        edits = [s for s in denying if set(POLICY_EDITS) <= set(s.actions)]
        self.assertEqual([(s.resources, s.conditions) for s in edits], [([BOUNDARY_ARN], {})])


class CloudFormationRoleEvaluationTest(unittest.TestCase):
    """What IAM would decide for vega-v2-cloudformation, request by request."""

    def setUp(self):
        self.policy = role_policies(roles_stack(), "CloudFormationRole")

    def decide(self, action, resource, context=None):
        return decision(self.policy, action, resource, context or {})

    def test_a_role_without_the_boundary_is_refused(self):
        for prefix in PREFIXES:
            self.assertEqual(self.decide("iam:CreateRole", role(prefix)), "deny", f"{prefix}: no boundary")
            self.assertEqual(self.decide("iam:CreateRole", role(prefix), {"iam:PermissionsBoundary": ADMIN}), "deny", f"{prefix}: another")
            self.assertEqual(self.decide("iam:CreateRole", role(prefix), BOUNDED), "allow", prefix)
        for name in ("vega-v2-cloudformation", "vega-v2-deploy", "vega-v2-pilot", "admin"):
            self.assertNotEqual(self.decide("iam:CreateRole", f"arn:aws:iam::{ACCOUNT}:role/{name}", BOUNDED), "allow", name)

    def test_no_policy_but_the_ecs_execution_policy_is_attached(self):
        for prefix in PREFIXES:
            self.assertNotEqual(self.decide("iam:AttachRolePolicy", role(prefix), {**BOUNDED, "iam:PolicyARN": ADMIN}), "allow", prefix)
            self.assertEqual(self.decide("iam:AttachRolePolicy", role(prefix), {"iam:PolicyARN": ADMIN}), "deny", prefix)
            self.assertEqual(self.decide("iam:AttachRolePolicy", role(prefix), {"iam:PolicyARN": ECS_EXECUTION}), "deny", f"{prefix}: an unbounded role")
            self.assertEqual(self.decide("iam:AttachRolePolicy", role(prefix), {**BOUNDED, "iam:PolicyARN": ECS_EXECUTION}), "allow", prefix)

    def test_an_unbounded_role_takes_no_policy_and_the_boundary_is_the_only_one(self):
        for prefix in PREFIXES:
            self.assertEqual(self.decide("iam:PutRolePolicy", role(prefix)), "deny", prefix)
            self.assertEqual(self.decide("iam:PutRolePolicy", role(prefix), BOUNDED), "allow", prefix)
            self.assertEqual(self.decide("iam:PutRolePermissionsBoundary", role(prefix), {"iam:PermissionsBoundary": ADMIN}), "deny", prefix)
            self.assertEqual(self.decide("iam:PutRolePermissionsBoundary", role(prefix), BOUNDED), "allow", prefix)

    def test_the_boundary_is_never_taken_off_nor_edited(self):
        for prefix in PREFIXES:
            self.assertEqual(self.decide("iam:DeleteRolePermissionsBoundary", role(prefix), BOUNDED), "deny", prefix)
        for action in POLICY_EDITS:
            self.assertEqual(self.decide(action, BOUNDARY_ARN), "deny", action)
        iam = f"arn:aws:iam::{ACCOUNT}"
        for action, resource in (("iam:CreatePolicy", f"{iam}:policy/vega-v2-x"), ("iam:CreateUser", f"{iam}:user/vega-v2-x"),
                                 ("iam:AttachUserPolicy", f"{iam}:user/vega-v2-x"), ("iam:PutUserPolicy", f"{iam}:user/vega-v2-x"),
                                 ("iam:CreateAccessKey", f"{iam}:user/vega-v2-x"), ("iam:AttachGroupPolicy", f"{iam}:group/vega-v2-x"),
                                 ("iam:CreateInstanceProfile", f"{iam}:instance-profile/vega-v2-x")):
            self.assertNotEqual(self.decide(action, resource, {**BOUNDED, "iam:PolicyARN": ADMIN}), "allow", action)
        for name in ("vega-v2-cloudformation", "vega-v2-deploy", "vega-v2-pilot"):
            for action in ("iam:UpdateAssumeRolePolicy", "iam:PassRole", "iam:PutRolePolicy", "iam:AttachRolePolicy"):
                self.assertNotEqual(self.decide(action, f"arn:aws:iam::{ACCOUNT}:role/{name}", {**BOUNDED, "iam:PolicyARN": ECS_EXECUTION}),
                                    "allow", f"{action} on {name}")

    def test_the_role_handlers_still_manage_a_bounded_role(self):
        """AWS::IAM::Role's handlers (fixtures/cfn-handlers.json) on a role of the four stacks that carries the boundary.
        Not granted, as on main: iam:UpdateRole and iam:UpdateRoleDescription (the templates set neither MaxSessionDuration
        nor Description) and the list handler's iam:ListRoles (CloudFormation's own listing, unused by a stack);
        iam:DeleteRolePermissionsBoundary is refused on purpose (no template takes the boundary off any more)."""
        handlers = HANDLERS["types"]["AWS::IAM::Role"]["handlers"]
        refused = []
        for step in ("create", "read", "update", "delete"):
            for action in handlers[step]:
                if action in ("iam:UpdateRole", "iam:UpdateRoleDescription", "iam:DeleteRolePermissionsBoundary"):
                    continue
                for prefix in PREFIXES:
                    if self.decide(action, role(prefix), {**BOUNDED, "iam:PolicyARN": ECS_EXECUTION}) != "allow":
                        refused.append(f"{step}: {action} on {prefix}*")
        self.assertEqual(refused, [])


class DeployRoleTest(unittest.TestCase):
    def setUp(self):
        self.policy = role_policies(roles_stack(), "DeployRole")

    def test_the_deploy_role_cannot_change_the_roles_stack(self):
        for name in STACK_ACTIONS:
            action = f"cloudformation:{name}"
            got = decision(self.policy, action, ROLES_STACK)
            if name == "DescribeStacks":  # deploy.sh's preflight reads the stack's outputs
                self.assertEqual(got, "allow", action)
            elif name.startswith(READS):
                self.assertNotEqual(got, "deny", action)
            else:
                self.assertEqual(got, "deny", action)
        another = ROLES_STACK.replace("vega-v2-deploy-roles", "vega-v2-api")
        for action in ("cloudformation:CreateChangeSet", "cloudformation:ExecuteChangeSet", "cloudformation:UpdateStack"):
            self.assertEqual(decision(self.policy, action, another), "allow", action)

    def test_every_call_of_the_deploy_is_still_allowed(self):
        context = {"iam:PassedToService": "ecs-tasks.amazonaws.com", "kms:ViaService": f"ssm.{REGION}.amazonaws.com",
                   "ecs:cluster": f"arn:aws:ecs:{REGION}:{ACCOUNT}:cluster/vega-v2"}
        refused = []
        for pair, grants in test_deploy_grants.CALLS.items():
            for actions, resources in grants:
                for action in actions:
                    for resource in resources:
                        if decision(self.policy, action, resource, context) != "allow":
                            refused.append(f"{' '.join(pair)}: {action} on {resource}")
        self.assertEqual(refused, [])


if __name__ == "__main__":
    unittest.main()
