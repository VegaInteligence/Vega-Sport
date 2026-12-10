"""Pure-Python static integrity guard for backend/vega/panna/catalog.py (MC-03).

Verifies that every competition registered in COMPETITIONS carries a valid
canonical name, valid country/confederation code, valid kind/tier/flags,
non-empty normalized aliases, and zero cross-competition alias collisions within
the same reconciliation scope (country, kind, womens) before ingestion.
Runs with zero PostgreSQL or optional dependency requirements.
"""

import re
import unittest

from vega.panna import catalog
from vega.sources import normalize

VALID_CONFED_CODES = frozenset({"UEFA", "CONMEBOL", "CAF", "AFC", "CONCACAF", "OFC", "INT"})
VALID_KINDS = frozenset({"league", "cup", "international"})
ISO3_RE = re.compile(r"^[A-Z]{3}$")
CODE_KEY_RE = re.compile(r"^[A-Za-z0-9_]+$")
WOMENS_RE = re.compile(r"women|wsl", re.I)


class PannaCatalogIntegrityTest(unittest.TestCase):
    def test_mc03_every_competition_has_valid_schema_and_country_code(self):
        self.assertGreaterEqual(len(catalog.COMPETITIONS), 50)
        for code, entry in catalog.COMPETITIONS.items():
            with self.subTest(code=code):
                self.assertIsInstance(code, str)
                self.assertRegex(code, CODE_KEY_RE)
                self.assertIsInstance(entry, tuple)
                self.assertEqual(len(entry), 7)

                name, country, kind, tier, calendar_year, is_national, aliases = entry
                self.assertIsInstance(name, str)
                self.assertTrue(name.strip() and name == name.strip(), f"{code}: invalid name {name!r}")

                if country is not None:
                    self.assertIsInstance(country, str)
                    self.assertTrue(
                        bool(ISO3_RE.fullmatch(country)) or country in VALID_CONFED_CODES,
                        f"{code}: invalid country/confederation code {country!r}",
                    )
                if kind == "league":
                    self.assertIsNotNone(country, f"{code}: domestic league must declare a country code")

                self.assertIn(kind, VALID_KINDS, f"{code}: invalid kind {kind!r}")
                self.assertIs(type(tier), int, f"{code}: tier must be int, got {type(tier).__name__}")
                self.assertIn(tier, (1, 2, 3, 4), f"{code}: tier {tier} out of expected 1..4 range")
                self.assertIs(type(calendar_year), bool)
                self.assertIs(type(is_national), bool)
                self.assertEqual(
                    is_national,
                    kind == "international",
                    f"{code}: is_national={is_national} inconsistent with kind={kind!r}",
                )

                self.assertIsInstance(aliases, tuple)
                self.assertGreaterEqual(len(aliases), 1, f"{code}: must declare at least one alias")
                self.assertEqual(len(set(aliases)), len(aliases), f"{code}: duplicate raw aliases {aliases!r}")
                for alias in aliases:
                    self.assertIsInstance(alias, str)
                    self.assertTrue(alias.strip() and alias == alias.strip(), f"{code}: messy alias {alias!r}")
                    self.assertTrue(normalize(alias), f"{code}: alias {alias!r} normalizes to empty")

    def test_mc03_no_cross_competition_alias_collisions_within_scope(self):
        # Reconciliation matches within (country, kind, womens) scope; distinct canonical
        # competitions in the same scope must never share a normalized alias.
        # Intentional code synonyms (same normalized canonical name, e.g. Saudi_League / Saudi_Pro_League)
        # are allowed to share aliases so they reconcile to one canonical competition.
        seen: dict[tuple[str | None, str, bool, str], tuple[str, str]] = {}
        collisions: list[str] = []

        for code, (name, country, kind, _tier, _cal, _nat, aliases) in catalog.COMPETITIONS.items():
            is_womens = bool(WOMENS_RE.search(code) or WOMENS_RE.search(name))
            canonical_norm = normalize(name)
            for alias in aliases:
                norm_alias = normalize(alias)
                scope = (country, kind, is_womens, norm_alias)
                if scope in seen:
                    prev_code, prev_name = seen[scope]
                    if normalize(prev_name) != canonical_norm:
                        collisions.append(
                            f"alias {alias!r} (norm={norm_alias!r}) collides in scope "
                            f"(country={country!r}, kind={kind!r}, womens={is_womens}): "
                            f"{prev_code} ({prev_name!r}) vs {code} ({name!r})"
                        )
                else:
                    seen[scope] = (code, name)

        self.assertEqual(collisions, [], "Cross-competition alias collisions:\n" + "\n".join(collisions))

    def test_mc03_derived_catalog_maps_and_competition_meta_consistent(self):
        for code in catalog.TOURNAMENT_NAMES:
            self.assertIn(code, catalog.COMPETITIONS, f"TOURNAMENT_NAMES key {code!r} missing from COMPETITIONS")
        for code in catalog.DATED_COMPETITIONS:
            self.assertIn(code, catalog.COMPETITIONS, f"DATED_COMPETITIONS key {code!r} missing from COMPETITIONS")
        for src_code, opta_code in catalog.FBREF_LEAGUE_TO_OPTA.items():
            self.assertIn(
                opta_code,
                catalog.COMPETITIONS,
                f"FBREF_LEAGUE_TO_OPTA[{src_code!r}] -> {opta_code!r} missing from COMPETITIONS",
            )
        for code, expected in catalog.COMPETITIONS.items():
            self.assertEqual(catalog.competition_meta(code), expected)

        fallback = catalog.competition_meta("Unknown_Test_Cup")
        self.assertEqual(fallback[0], "Unknown Test Cup")
        self.assertIsNone(fallback[1])
        self.assertEqual(fallback[2], "cup")
        self.assertEqual(fallback[6], ("Unknown Test Cup",))


if __name__ == "__main__":
    unittest.main()
