"""vega-v2-cloudformation's CloudFront, Secrets Manager and KMS rights, as AWS's handlers document them (security review of
23 November 2026, ported 10 December 2026; phase 2b of infra/aws/README.md, The workload boundary).

Until then the role held cloudfront:* on every resource, every Secrets Manager write it uses on every secret, and
kms:CreateGrant, Decrypt and GenerateDataKey on every key however called. Now, checked against CloudFormation's registry
schemas (fixtures/cfn-handlers.json, read 10 December 2026) the way test_deploy_grants.py checks the buckets:

- CloudFront: the actions of the create, read, update, delete and list handlers of every AWS::CloudFront::* type of the
  stacks deployed through the role, and cloudfront:AllowVendedLogDeliveryForResource (IAM's permission-only action on
  a distribution for vended log delivery, which no handler lists; kept for edge-logs.yaml's delivery source, which names
  the distribution, as cloudfront:* granted it until now); nothing else of CloudFront, no wildcard action.
  cloudfront:CreateDistributionWithTags, in the distribution's create handler, is no IAM action (IAM's Service
  Authorization Reference as cfn-lint 1.43.0 bundles it knows none): that API is authorized as CreateDistribution and
  TagResource, both granted;
- the base (AWS::RDS::DBInstance, database.yaml): its handlers' Secrets Manager actions on the secrets RDS manages
  (rds!*) only, their KMS grant and the decryption only as RDS or Secrets Manager use the key (kms:ViaService),
  kms:DescribeKey as before.

Not verifiable here: AWS's own evaluation, and what a handler calls beyond its documented permissions.
"""
import json
from pathlib import Path
import unittest

from cfn_template import ACCOUNT, REGION, Stack, decision, matches, role_policies

HANDLERS = json.loads((Path(__file__).parent / "fixtures/cfn-handlers.json").read_text())
THROUGH_THE_ROLE = {"vega-v2-database": "database.yaml", "vega-v2-worker": "worker.yaml", "vega-v2-live": "live.yaml",
                    "vega-v2-api": "api.yaml", "vega-v2-waf": "waf.yaml", "vega-v2-edge-logs": "edge-logs.yaml",
                    "vega-v2-alerts": "alerts.yaml", "vega-v2-alerts-edge": "alerts-edge.yaml", "vega-v2-account": "account.yaml"}
NOT_IAM = {"cloudfront:CreateDistributionWithTags": ("cloudfront:CreateDistribution", "cloudfront:TagResource")}
VENDED_LOGS = "cloudfront:AllowVendedLogDeliveryForResource"
CLOUDFRONT_ARN = {"AWS::CloudFront::Distribution": "distribution/E2NNDNWK491L8W", "AWS::CloudFront::CachePolicy": "cache-policy/0a1b2c3d",
                  "AWS::CloudFront::Function": "function/vega-v2-api-family", "AWS::CloudFront::OriginAccessControl": "origin-access-control/E1A2B3",
                  "AWS::CloudFront::OriginRequestPolicy": "origin-request-policy/0a1b2c3d",
                  "AWS::CloudFront::ResponseHeadersPolicy": "response-headers-policy/0a1b2c3d"}
MASTER_SECRET = f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:rds!db-0f1e2d3c-4b5a-6978-8091-a2b3c4d5e6f7-AbCdEf"
KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/0f1e2d3c-4b5a-6978-8091-a2b3c4d5e6f7"
VIA = {"rds": f"rds.{REGION}.amazonaws.com", "secretsmanager": f"secretsmanager.{REGION}.amazonaws.com"}


def cloudformation_role():
    return role_policies(Stack("deploy-roles.yaml", "vega-v2-deploy-roles"), "CloudFormationRole")


def types_used():
    """{type: [(stack file, logical id)]} of the stacks deployed through the role."""
    found = {}
    for file in THROUGH_THE_ROLE.values():
        stack = Stack(file, "unused")
        for logical, resource in stack.resources.items():
            found.setdefault(resource["Type"], []).append((file, logical))
    return found


def granted_actions(policy, prefix):
    return sorted({a for s in policy if s.effect == "Allow" for a in s.actions if a.lower().startswith(prefix)})


class CloudFrontTest(unittest.TestCase):
    def setUp(self):
        self.policy = cloudformation_role()
        self.types = sorted(t for t in types_used() if t.startswith("AWS::CloudFront::"))

    def handler_actions(self):
        actions = set()
        for kind in self.types:
            for step, listed in HANDLERS["types"][kind]["handlers"].items():
                actions |= set(listed)
        return actions

    def test_the_fixture_holds_every_cloudfront_type_the_stacks_use(self):
        self.assertEqual(self.types, sorted(CLOUDFRONT_ARN), "a CloudFront type: add it to the fixture and to CLOUDFRONT_ARN")
        self.assertLessEqual(set(self.types), set(HANDLERS["types"]))

    def test_the_role_does_what_the_cloudfront_handlers_do(self):
        refused = []
        for kind in self.types:
            arn = f"arn:aws:cloudfront::{ACCOUNT}:{CLOUDFRONT_ARN[kind]}"
            for step, listed in HANDLERS["types"][kind]["handlers"].items():
                for action in listed:
                    for needed in NOT_IAM.get(action, (action,)):
                        if decision(self.policy, needed, arn) != "allow" and decision(self.policy, needed, "*") != "allow":
                            refused.append(f"{kind} ({step}): {needed}")
        self.assertEqual(refused, [])

    def test_the_distribution_s_access_logs_may_name_it(self):
        listed = {a for step in HANDLERS["types"]["AWS::Logs::DeliverySource"]["handlers"].values() for a in step}
        self.assertNotIn(VENDED_LOGS, listed, "no handler lists it: granted apart, for the delivery source that names the distribution")
        edge = Stack("edge-logs.yaml", "vega-v2-edge-logs", {"DistributionId": "E2NNDNWK491L8W"}, region="us-east-1")
        source = edge.one(edge.resources["AccessSource"]["Properties"]["ResourceArn"])
        self.assertEqual(source, f"arn:aws:cloudfront::{ACCOUNT}:distribution/E2NNDNWK491L8W")
        self.assertEqual(decision(self.policy, VENDED_LOGS, source), "allow")

    def test_nothing_else_of_cloudfront(self):
        granted = granted_actions(self.policy, "cloudfront:")
        self.assertEqual([a for a in granted if "*" in a or "?" in a], [], "a wildcard action")
        allowed = (self.handler_actions() - set(NOT_IAM)) | {VENDED_LOGS}
        self.assertEqual(sorted(set(granted) - allowed), [], "beyond the handlers")
        for action in ("cloudfront:CreateInvalidation", "cloudfront:CreateKeyValueStore", "cloudfront:UpdateKeys",
                       "cloudfront:CreateFieldLevelEncryptionConfig", "cloudfront:CreateStreamingDistribution",
                       "cloudfront:CreateRealtimeLogConfig", "cloudfront:AssociateAlias", "cloudfront:CreateCloudFrontOriginAccessIdentity",
                       "cloudfront:CreatePublicKey", "cloudfront:CreateTrustStore", "cloudfront:CreateAnycastIpList"):
            self.assertNotEqual(decision(self.policy, action, "*"), "allow", action)
            self.assertNotEqual(decision(self.policy, action, f"arn:aws:cloudfront::{ACCOUNT}:distribution/E2NNDNWK491L8W"), "allow", action)


class DatabaseSecretAndKeysTest(unittest.TestCase):
    def setUp(self):
        self.policy = cloudformation_role()
        self.handlers = HANDLERS["types"]["AWS::RDS::DBInstance"]["handlers"]

    def test_the_base_is_the_role_s_one_instance(self):
        self.assertEqual(types_used()["AWS::RDS::DBInstance"], [("database.yaml", "Database")])
        props = Stack("database.yaml", "vega-v2-database").resources["Database"]["Properties"]
        self.assertEqual(str(props["ManageMasterUserPassword"]), "true", "RDS manages the master secret (rds!db-<id>)")

    def test_the_handlers_secrets_manager_actions_on_the_rds_secrets_only(self):
        actions = sorted({a for listed in self.handlers.values() for a in listed if a.startswith("secretsmanager:")})
        self.assertTrue(actions, "the handlers name Secrets Manager actions")
        for action in actions:
            self.assertEqual(decision(self.policy, action, MASTER_SECRET), "allow", action)
        for action in granted_actions(self.policy, "secretsmanager:"):
            self.assertNotEqual(decision(self.policy, action, f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:another-AbCdEf"), "allow", action)
            self.assertEqual(decision(self.policy, action, MASTER_SECRET), "allow", action)

    def test_the_keys_only_as_rds_and_secrets_manager_use_them(self):
        actions = sorted({a for listed in self.handlers.values() for a in listed if a.startswith("kms:")})
        self.assertEqual(actions, ["kms:CreateGrant", "kms:DescribeKey"])
        self.assertEqual(decision(self.policy, "kms:DescribeKey", KEY), "allow")
        for action in ("kms:CreateGrant", "kms:Decrypt", "kms:GenerateDataKey"):
            for service in VIA.values():
                self.assertEqual(decision(self.policy, action, KEY, {"kms:ViaService": service}), "allow", (action, service))
            for context in ({}, {"kms:ViaService": f"s3.{REGION}.amazonaws.com"}, {"kms:ViaService": f"ssm.{REGION}.amazonaws.com"}):
                self.assertNotEqual(decision(self.policy, action, KEY, context), "allow", (action, context))
        keys = ("kms:CreateGrant", "kms:Decrypt", "kms:GenerateDataKey", "kms:Encrypt", "kms:ReEncryptFrom", "kms:ReEncryptTo")
        unconditioned = [a for s in self.policy if s.effect == "Allow" and not s.conditions for a in s.actions
                         if any(matches(k, a, case=False) for k in keys)]
        self.assertEqual(unconditioned, [], "a key's use without kms:ViaService")


if __name__ == "__main__":
    unittest.main()
