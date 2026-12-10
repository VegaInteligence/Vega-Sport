"""The read API's response headers (infra/aws/api.yaml, ViewerHeaders).

Failure modes, and what is expected:
- HTTPS not remembered -> Strict-Transport-Security, two years, includeSubDomains (the
  distribution's host has none of its own), never preload (a cloudfront.net name cannot be);
- a JSON or an image answer opened as a page, or framed by another site -> a policy that
  allows nothing (default-src 'none', frame-ancestors 'none') and X-Frame-Options DENY;
- the address of the page that read the API sent on -> Referrer-Policy no-referrer;
- the security headers overriding the CORS the site depends on -> CorsConfig unchanged:
  any origin, GET/HEAD/OPTIONS, no credentials, the same exposed headers;
- a behavior left without the policy -> the default behavior, api/league-history (its own cache
  policy, FAILURE_MODES_OPTIMISATIONS.md, GH137), live/config (its own cache policy, GH145), live/* and api/ops/* use it
  (data/*, the image copies, has MediaHeaders). api/ops/* since the security review (10 Dec 2026): the private status
  page (VegaInteligence/Vega-Status, lib/ops.ts) reads it from its server only, where none of these headers applies, and
  the policy's CORS is what transport.mjs already sends; the behavior still allows no OPTIONS.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = (ROOT / "infra/aws/api.yaml").read_text()


def block(name):
    found = re.findall(rf"\n  {name}:\n((?:    .*\n|\n)+?)(?=  \S)", TEMPLATE)
    assert len(found) == 1, f"{name}: expected once, found {len(found)}"
    return found[0]


class ApiSecurityHeadersTest(unittest.TestCase):
    def setUp(self):
        self.policy = block("ViewerHeaders")
        security = re.search(r"\n        SecurityHeadersConfig:\n((?:          .*\n)+)", self.policy)
        self.assertIsNotNone(security, "SecurityHeadersConfig missing")
        self.security = security.group(1)

    def test_https_is_remembered(self):
        self.assertIn(
            "StrictTransportSecurity: {AccessControlMaxAgeSec: 63072000, IncludeSubdomains: true, Preload: false, Override: true}",
            self.security,
        )

    def test_answers_are_not_pages(self):
        self.assertIn("ContentTypeOptions: {Override: true}", self.security)
        self.assertIn("FrameOptions: {FrameOption: DENY, Override: true}", self.security)
        self.assertIn("ReferrerPolicy: {ReferrerPolicy: no-referrer, Override: true}", self.security)
        csp = re.search(r"ContentSecurityPolicy: \{ContentSecurityPolicy: \"([^\"]+)\", Override: true\}", self.security)
        self.assertIsNotNone(csp, "ContentSecurityPolicy missing")
        directives = dict(
            (part.split()[0], part.split()[1:]) for part in (p.strip() for p in csp.group(1).split(";")) if part
        )
        self.assertEqual(directives["default-src"], ["'none'"])
        self.assertEqual(directives["frame-ancestors"], ["'none'"])
        self.assertNotIn("*", csp.group(1))

    def test_cors_is_unchanged(self):
        self.assertIn(
            """        CorsConfig:
          AccessControlAllowCredentials: false
          AccessControlAllowHeaders: {Items: ['*']}
          AccessControlAllowMethods: {Items: [GET, HEAD, OPTIONS]}
          AccessControlAllowOrigins: {Items: ['*']}
          AccessControlExposeHeaders:
            Items: [ETag, Content-Length, Cache-Control, Age, X-Cache, X-Data-Source, Server-Timing, Retry-After, X-Amzn-ErrorType]
          OriginOverride: true
""",
            self.policy,
        )

    def test_the_reads_carry_the_policy(self):
        distribution = block("Distribution")
        self.assertEqual(distribution.count("ResponseHeadersPolicyId: !Ref ViewerHeaders"), 6)
        for pattern in ("live/config", r"live/\*", r"api/ops/\*", "api/league-history", "api/read/home-favourites"):
            behavior = re.search(rf"- PathPattern: {pattern}\n((?:            .*\n)+)", distribution).group(1)
            self.assertIn("ResponseHeadersPolicyId: !Ref ViewerHeaders", behavior, pattern)
        default = re.search(r"DefaultCacheBehavior:\n((?:          .*\n)+)", distribution).group(1)
        self.assertIn("ResponseHeadersPolicyId: !Ref ViewerHeaders", default)

    def test_the_status_page_keeps_its_reads(self):
        """api/ops/*: the policy added, nothing else of the behavior changed (no cache, its key, no OPTIONS)."""
        ops = re.search(r"- PathPattern: api/ops/\*\n((?:            .*\n)+)", block("Distribution")).group(1)
        self.assertEqual(
            ops,
            """            TargetOriginId: api
            ViewerProtocolPolicy: https-only
            AllowedMethods: [GET, HEAD]
            CachedMethods: [GET, HEAD]
            Compress: false
            CachePolicyId: 4135ea2d-6df8-44a3-9df3-4b5a84be39ad
            FunctionAssociations: [{EventType: viewer-request, FunctionARN: !GetAtt EdgeFamily.FunctionMetadata.FunctionARN}]
            OriginRequestPolicyId: !Ref OpsHeaders
            ResponseHeadersPolicyId: !Ref ViewerHeaders
""",
        )

    def test_media_assets_carry_cors_and_security_headers(self):
        media = block("MediaHeaders")
        self.assertIn("Name: vega-v2-media", media)
        self.assertIn("ContentTypeOptions: {Override: true}", media)
        self.assertIn("StrictTransportSecurity: {AccessControlMaxAgeSec: 63072000, IncludeSubdomains: true, Preload: false, Override: true}", media)
        self.assertIn("FrameOptions: {FrameOption: DENY, Override: true}", media)
        self.assertIn("ReferrerPolicy: {ReferrerPolicy: no-referrer, Override: true}", media)
        self.assertIn("AccessControlAllowCredentials: false", media)
        self.assertIn("AccessControlAllowOrigins: {Items: ['*']}", media)
        self.assertIn("AccessControlAllowMethods: {Items: [GET, HEAD, OPTIONS]}", media)
        self.assertIn("OriginOverride: true", media)
        distribution = block("Distribution")
        data = re.search(r"- PathPattern: data/\*\n((?:            .*\n)+)", distribution).group(1)
        self.assertIn("ResponseHeadersPolicyId: !Ref MediaHeaders", data)
        self.assertIn("AllowedMethods: [GET, HEAD, OPTIONS]", data)


if __name__ == "__main__":
    unittest.main()
