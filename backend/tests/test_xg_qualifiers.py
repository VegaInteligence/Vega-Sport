"""Standalone tests for Opta pre-shot / post-shot qualifier quarantine in vega.xg (PR 2)."""

from __future__ import annotations

import unittest

from vega import xg


class OptaQualifierQuarantineTest(unittest.TestCase):
    def test_hindsight_and_postshot_qualifiers_never_enter_preshot_output(self):
        self.assertEqual(xg.LEAKED_PRESHOT_QUALIFIER_IDS, frozenset({"214", "113", "154"}))
        for qid in ("214", "113", "154", "146", "147", "230", "231", "102", "103", "82", "100", "101", "138", "139", "140", "141", "233"):
            self.assertNotIn(qid, xg.PRESHOT_QUALIFIER_MAP)
            self.assertIn(qid, xg.POSTSHOT_QUALIFIER_IDS)

        raw = "214:1,113:1,154:1,146:92.1,147:48.2,230:98.5,231:50.0,102:51.2,103:18.4,82:1,100:1,138:1,15:1,22:1"
        parsed = xg.extract_preshot_qualifiers(raw)
        self.assertEqual(parsed, {"header": True, "regular_play": True})

    def test_boolean_and_valueless_qualifier_semantics(self):
        # Opta presence flags ("15:", bare "22", or dict value None) must evaluate True; explicit 0/false/False -> False.
        self.assertEqual(
            xg.extract_preshot_qualifiers("15:,22,29:0,108:false,72:False,20:1,214:"),
            {
                "header": True,
                "regular_play": True,
                "assisted": False,
                "volley": False,
                "left_foot": False,
                "right_foot": True,
            },
        )
        self.assertEqual(
            xg.extract_preshot_qualifiers({"15": True, "22": False, "72": None, "20": 0, "29": "1", "214": True, "102": 52.0}),
            {
                "header": True,
                "regular_play": False,
                "left_foot": True,
                "right_foot": False,
                "assisted": True,
            },
        )
        self.assertEqual(xg.extract_preshot_qualifiers(""), {})
        self.assertEqual(xg.extract_preshot_qualifiers(None), {})

    def test_goalmouth_coordinates_isolated_to_postshot_path(self):
        raw = "15:,214:1,102:51.25,103:18.4,82:1,146:95.0"
        pre = xg.extract_preshot_qualifiers(raw)
        post = xg.extract_postshot_goalmouth_qualifiers(raw)
        self.assertNotIn("goalmouth_y", pre)
        self.assertNotIn("goalmouth_z", pre)
        self.assertEqual(post, {"goalmouth_y": 51.25, "goalmouth_z": 18.4})
        # Reject non-numeric / NaN / boolean values in post-shot goalmouth path
        self.assertEqual(
            xg.extract_postshot_goalmouth_qualifiers({"102": "nan", "103": True, "15": "1"}),
            {},
        )

    def test_incumbent_xg_v3_public_outputs_unchanged(self):
        # Verify incumbent xg-v3 geometry and scoring helpers remain completely unaffected.
        self.assertEqual(xg.MODEL_VERSION, "xg-v3")
        px, py = xg.opta_to_meters(88.5, 50.0)
        self.assertAlmostEqual(px, 94.0, places=6)
        self.assertAlmostEqual(py, 34.0, places=6)
        zero_coeff = [0.0] * len(xg.TERMS)
        terms = xg.features("regular_play", "right_foot", 11.0, 0.5)
        self.assertEqual(len(terms), len(xg.TERMS))
        self.assertAlmostEqual(xg.probability(zero_coeff, terms), 0.5, places=6)


if __name__ == "__main__":
    unittest.main()
