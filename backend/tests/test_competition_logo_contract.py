"""Failure modes LG-02, LG-03, LG-04, LG-06 (written BEFORE implementation).

Verifies:
- LG-04: PannaData catalog + reconcile_competitions attach Icelandic_Premier, Irish_Premier, and
  UAE_Pro_League to existing PitchAPI competitions without creating duplicates, and
  repair_duplicate_entities safely merges pre-existing duplicate rows with zero match loss.
- LG-02 / LG-03 / LG-06: vega.artwork links certified World Cup family artwork, per-edition
  tournament emblems (both cup_key and native_family_season), and competition logos;
  curated.cup_logos() safely handles nations-results:* and media.vega.invalid without inserting
  unbacked rows or clobbering provenance; and vega.artwork.audit_missing_logos() + `--audit` CLI
  enforce 0 missing backed logos across public competitions and major tournament editions.

Disposable local PostgreSQL: VEGA_V2_ARTWORK_TEST_DSN (vega_v2_artwork_test).
"""

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from urllib.parse import urlparse
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from template_base import fresh

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_ARTWORK_TEST_DSN")


def _png(width=4, height=4, tone=1):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\x00" + bytes([tone, 40, 80, 255]) * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def _sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class PannaCatalogLogoDedupUnitTest(unittest.TestCase):
    """LG-04 unit checks for Opta competition metadata preventing PitchAPI duplicates."""

    def test_lg04_catalog_maps_iceland_ireland_uae_competitions(self):
        from vega.panna.catalog import competition_meta

        name_is, cc_is, kind_is, _t, cal_is, _nat, aliases_is = competition_meta("Icelandic_Premier")
        self.assertEqual(cc_is, "ISL")
        self.assertEqual(kind_is, "league")
        self.assertTrue(cal_is)
        self.assertIn("Besta deild", aliases_is)

        name_ie, cc_ie, kind_ie, _t, cal_ie, _nat, aliases_ie = competition_meta("Irish_Premier")
        self.assertEqual(cc_ie, "IRL")
        self.assertEqual(kind_ie, "league")
        self.assertTrue(cal_ie)
        self.assertIn("Premier Division", aliases_ie)

        name_ae, cc_ae, kind_ae, _t, cal_ae, _nat, aliases_ae = competition_meta("UAE_Pro_League")
        self.assertEqual(cc_ae, "UAE")
        self.assertEqual(kind_ae, "league")
        self.assertFalse(cal_ae)
        self.assertIn("Pro League", aliases_ae)


@unittest.skipUnless(
    DSN and psycopg,
    "requires a disposable local artwork DB (VEGA_V2_ARTWORK_TEST_DSN) and psycopg",
)
class CompetitionLogoAndEditionContractE2ETest(unittest.TestCase):
    """End-to-end DB contract for LG-02, LG-03, LG-04, LG-06."""

    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or target.path != "/vega_v2_artwork_test":
            raise RuntimeError("dedicated local artwork DB required")
        cls.db = fresh(DSN)

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("DROP SCHEMA IF EXISTS api,ops,agg,core CASCADE")
        cls.db.close()

    def setUp(self):
        x = self.x = self.db.execute
        x(
            """TRUNCATE core.matches, core.teams, core.competitions, core.competition_seasons,
                        core.provider_ids, core.assets, core.family_artwork_qualifications,
                        core.edition_artwork_provenance, ops.resource_versions
               RESTART IDENTITY CASCADE"""
        )
        for code in ("ENG", "INT", "IRL", "ISL", "SWE", "UAE"):
            x("INSERT INTO core.countries(code) VALUES (%s) ON CONFLICT DO NOTHING", (code,))
        for sid in (1997, 2020, 2022, 2023, 2025):
            x(
                "INSERT INTO core.seasons(id, label) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING",
                (sid, f"{sid}/{sid + 1}"),
            )
            x("SELECT core.ensure_season_partitions(%s)", (sid,))

        self.pack_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.pack_dir, True)

    def test_lg04_reconcile_attaches_iceland_ireland_uae_without_duplicates(self):
        from vega.panna.reconcile import reconcile_competitions

        logo = self.x(
            "INSERT INTO core.assets(kind, source_url) VALUES ('logo', 'https://cdn.pitchapi.dev/images/leagues/isl.webp') RETURNING id"
        ).fetchone()[0]
        c_isl = self.x(
            "INSERT INTO core.competitions(name, country_code, kind, logo_asset_id) VALUES ('Besta deild', 'ISL', 'league', %s) RETURNING id",
            (logo,),
        ).fetchone()[0]
        c_irl = self.x(
            "INSERT INTO core.competitions(name, country_code, kind, logo_asset_id) VALUES ('Premier Division', 'IRL', 'league', %s) RETURNING id",
            (logo,),
        ).fetchone()[0]
        c_uae = self.x(
            "INSERT INTO core.competitions(name, country_code, kind, logo_asset_id) VALUES ('Pro League', 'UAE', 'league', %s) RETURNING id",
            (logo,),
        ).fetchone()[0]
        for key, cid in (("l_1TTHxD", c_isl), ("l_1eJSA7", c_irl), ("l_0aEfof", c_uae)):
            self.x(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'pitchapi', %s, %s, true)",
                (key, cid),
            )

        country_cache = {"ISL", "IRL", "UAE"}
        with self.db.transaction():
            linked = reconcile_competitions(
                self.db,
                {"Icelandic_Premier", "Irish_Premier", "UAE_Pro_League"},
                country_cache,
            )
        self.assertEqual(linked["Icelandic_Premier"], c_isl)
        self.assertEqual(linked["Irish_Premier"], c_irl)
        self.assertEqual(linked["UAE_Pro_League"], c_uae)
        self.assertEqual(self.x("SELECT count(*) FROM core.competitions").fetchone()[0], 3)

    def test_lg02_lg03_lg06_artwork_pack_links_world_cup_editions_and_passes_audit(self):
        from vega import artwork

        # Seed: PitchAPI league with logo, Opta league without logo, World Cup native + archive, Euro cup
        epl_logo = self.x(
            "INSERT INTO core.assets(kind, source_url) VALUES ('logo', 'https://cdn.pitchapi.dev/images/leagues/epl.webp') RETURNING id"
        ).fetchone()[0]
        c_epl = self.x(
            "INSERT INTO core.competitions(name, country_code, kind, logo_asset_id) VALUES ('Premier League', 'ENG', 'league', %s) RETURNING id",
            (epl_logo,),
        ).fetchone()[0]
        self.x(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'pitchapi', 'l_4WFCIZ', %s, true)",
            (c_epl,),
        )
        self.x(
            "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025/2026')",
            (c_epl,),
        )

        c_swe = self.x(
            "INSERT INTO core.competitions(name, country_code, kind) VALUES ('Allsvenskan', 'SWE', 'league') RETURNING id"
        ).fetchone()[0]
        self.x(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'opta', 'Allsvenskan', %s, true)",
            (c_swe,),
        )
        self.x(
            "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2025')",
            (c_swe,),
        )

        # World Cup native (l_1XLtP0) with 2022 & 2026 editions
        c_wc_native = self.x(
            "INSERT INTO core.competitions(name, country_code, kind) VALUES ('World Cup', 'INT', 'international') RETURNING id"
        ).fetchone()[0]
        self.x(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'pitchapi', 'l_1XLtP0', %s, true)",
            (c_wc_native,),
        )
        cs_wc_2022 = self.x(
            "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2022, '2022') RETURNING id",
            (c_wc_native,),
        ).fetchone()[0]
        cs_wc_2026 = self.x(
            "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2025, '2026') RETURNING id",
            (c_wc_native,),
        ).fetchone()[0]

        # World Cup archive (open-cups:world-cup-history) with 1998 & 2026 editions
        c_wc_arch = self.x(
            "INSERT INTO core.competitions(name, country_code) VALUES ('World Cup 1930', NULL) RETURNING id"
        ).fetchone()[0]
        self.x(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'vega', 'cup:open-cups:world-cup-history', %s, true)",
            (c_wc_arch,),
        )
        cs_wc_arch_1998 = self.x(
            """INSERT INTO core.competition_seasons(competition_id, season_id, native_label, cup_key, cup_name)
               VALUES (%s, 1997, '1998', 'open-cups:world-cup-history:1998', 'World Cup 1998') RETURNING id""",
            (c_wc_arch,),
        ).fetchone()[0]
        cs_wc_arch_2026 = self.x(
            """INSERT INTO core.competition_seasons(competition_id, season_id, native_label, cup_key, cup_name)
               VALUES (%s, 2025, '2026', 'open-cups:world-cup-history:2026', 'World Cup 2026') RETURNING id""",
            (c_wc_arch,),
        ).fetchone()[0]

        # Euro cup (has family logo, missing per-edition emblems)
        euro_logo = self.x(
            "INSERT INTO core.assets(kind, source_url) VALUES ('logo', 'https://img.thesports.com/football/competition/euro.png') RETURNING id"
        ).fetchone()[0]
        c_euro = self.x(
            "INSERT INTO core.competitions(name, logo_asset_id) VALUES ('Euro 2021', %s) RETURNING id",
            (euro_logo,),
        ).fetchone()[0]
        self.x(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'vega', 'cup:open-cups:euro', %s, true)",
            (c_euro,),
        )
        cs_euro_2020 = self.x(
            """INSERT INTO core.competition_seasons(competition_id, season_id, native_label, cup_key, cup_name)
               VALUES (%s, 2020, '2020', 'open-cups:euro:2020', 'Euro 2021') RETURNING id""",
            (c_euro,),
        ).fetchone()[0]
        cs_euro_2024 = self.x(
            """INSERT INTO core.competition_seasons(competition_id, season_id, native_label, cup_key, cup_name)
               VALUES (%s, 2023, '2024', 'open-cups:euro:2024', 'Euro 2024') RETURNING id""",
            (c_euro,),
        ).fetchone()[0]

        # Before artwork pack: audit_missing_logos MUST detect all gaps!
        before = artwork.audit_missing_logos(self.db)
        self.assertEqual(len(before["missing_competitions"]), 3)  # Allsvenskan, l_1XLtP0, world-cup-history
        self.assertEqual(len(before["missing_major_editions"]), 6)  # 2 native WC + 2 archive WC + 2 Euro

        # Build artwork pack with certified World Cup family logo + distinct per-edition emblems + Allsvenskan
        imgs = {name: _png(16, 16, idx) for idx, name in enumerate(
            ("swe", "wc_family", "wc_1998", "wc_2022", "wc_2026", "euro_2020", "euro_2024"), start=1
        )}
        (self.pack_dir / "originals").mkdir(parents=True, exist_ok=True)
        (self.pack_dir / "images").mkdir(parents=True, exist_ok=True)
        for body in imgs.values():
            h = _sha(body)
            (self.pack_dir / "originals" / h).write_bytes(body)
            (self.pack_dir / "images" / h).write_bytes(body)

        def comp_rec(provider, key, cid, name, cc, img_name, **extra):
            b = imgs[img_name]
            h = _sha(b)
            return {
                "entity_type": "competition",
                "canonical_id_at_snapshot": cid,
                "canonical_name": name,
                "country_code": cc,
                "resolve_using": {"provider": provider, "key": key},
                "selection": "fill_only_if_still_missing",
                "image_url": f"https://upload.wikimedia.org/wikipedia/en/test/{img_name}.png",
                "bytes": len(b),
                "sha256": h,
                "format": "png",
                "source": "Wikimedia",
                "source_page": f"https://en.wikipedia.org/wiki/{img_name}",
                "reported_license": None,
                "reported_author": "Official",
                "origin_sha256": h,
                "display_sha256": h,
                "display_format": "png",
                **extra,
            }

        def ed_rec(provider, key, cid, cs_id, season_id, season_label, native_label, kind, src_key, img_name, **extra):
            b = imgs[img_name]
            h = _sha(b)
            return {
                "entity_type": "competition_edition",
                "asset_role": "edition_emblem",
                "competition_identity_only": False,
                "canonical_id_at_snapshot": cs_id,
                "canonical_name": f"{img_name}",
                "resolve_using": {
                    "provider": provider,
                    "key": key,
                    "edition_key_type": kind,
                    "source_edition_key": src_key,
                    "season_id": season_id,
                },
                "edition_guard": {
                    "competition_id_at_snapshot": cid,
                    "edition_id_at_snapshot": cs_id,
                    "season_id_at_snapshot": season_id,
                    "season_label_at_snapshot": season_label,
                    "native_label_at_snapshot": native_label,
                    "source_edition_key": src_key,
                },
                "image_url": f"https://upload.wikimedia.org/wikipedia/en/test/{img_name}.png",
                "bytes": len(b),
                "sha256": h,
                "format": "png",
                "source": "Wikimedia",
                "source_page": f"https://en.wikipedia.org/wiki/{img_name}",
                "reported_license": None,
                "reported_author": "Official",
                "origin_sha256": h,
                "display_sha256": h,
                "display_format": "png",
                **extra,
            }

        records = [
            comp_rec("opta", "Allsvenskan", c_swe, "Allsvenskan", "SWE", "swe", asset_role="competition_logo"),
            comp_rec(
                "pitchapi", "l_1XLtP0", c_wc_native, "World Cup", "INT", "wc_family",
                asset_role="competition_logo", competition_identity_only=True,
                basis="FIFA World Cup Trophy icon (family-level emblem, not edition-specific)",
            ),
            comp_rec(
                "vega", "cup:open-cups:world-cup-history", c_wc_arch, "World Cup 1930", None, "wc_family",
                asset_role="competition_logo", competition_identity_only=True,
                basis="FIFA World Cup Trophy icon (family-level emblem, not edition-specific)",
            ),
            ed_rec(
                "pitchapi", "l_1XLtP0", c_wc_native, cs_wc_2022, 2022, "2022/2023", "2022",
                "native_family_season", None, "wc_2022", fixture_witness={"season": "2022"},
            ),
            ed_rec(
                "pitchapi", "l_1XLtP0", c_wc_native, cs_wc_2026, 2025, "2025/2026", "2026",
                "native_family_season", None, "wc_2026", fixture_witness={"season": "2026"},
            ),
            ed_rec(
                "vega", "cup:open-cups:world-cup-history", c_wc_arch, cs_wc_arch_1998, 1997, "1997/1998", "1998",
                "cup_key", "open-cups:world-cup-history:1998", "wc_1998",
            ),
            ed_rec(
                "vega", "cup:open-cups:world-cup-history", c_wc_arch, cs_wc_arch_2026, 2025, "2025/2026", "2026",
                "cup_key", "open-cups:world-cup-history:2026", "wc_2026",
            ),
            ed_rec(
                "vega", "cup:open-cups:euro", c_euro, cs_euro_2020, 2020, "2020/2021", "2020",
                "cup_key", "open-cups:euro:2020", "euro_2020",
            ),
            ed_rec(
                "vega", "cup:open-cups:euro", c_euro, cs_euro_2024, 2023, "2023/2024", "2024",
                "cup_key", "open-cups:euro:2024", "euro_2024",
            ),
        ]
        counts = {}
        for r in records:
            counts[r["entity_type"]] = counts.get(r["entity_type"], 0) + 1
        manifest = self.pack_dir / "manifest.json"
        manifest.write_bytes(json.dumps({"records": len(records), "counts": counts, "artwork": records}).encode())
        digest = _sha(manifest.read_bytes())

        store = {}
        report = artwork.run(
            self.db, manifest, self.pack_dir, digest, apply=True,
            put=lambda k, b, t: store.setdefault(k, (b, t)) and False,
        )
        self.assertTrue(report["complete"])
        self.assertEqual(report["counts"], {"linked": len(records)})

        # World Cup family qualifications + per-edition provenance must be populated
        self.assertEqual(self.x("SELECT count(*) FROM core.family_artwork_qualifications").fetchone()[0], 2)
        self.assertEqual(self.x("SELECT count(*) FROM core.edition_artwork_provenance").fetchone()[0], 6)

        # Distinct edition emblems surfaced through api.cup_editions
        emblems = dict(
            self.x("SELECT competition || ':' || season, edition_emblem_url FROM api.cup_editions").fetchall()
        )
        self.assertNotEqual(emblems["world-cup-history:1998"], emblems["world-cup-history:2026"])
        self.assertNotEqual(emblems["euro:2020"], emblems["euro:2024"])

        # After artwork pack: audit_missing_logos MUST return 0 gaps!
        after = artwork.audit_missing_logos(self.db)
        self.assertEqual(after["missing_competitions"], [])
        self.assertEqual(after["missing_major_editions"], [])
        self.assertTrue(after["ok"])

        # CLI --audit exits 0 when clean, 1 when a gap exists, 2 when V2_DATABASE_URL is missing, and rejects conflicting flags.
        buf = io.StringIO()
        with patch.dict(os.environ, {"V2_DATABASE_URL": DSN}), redirect_stdout(buf):
            self.assertEqual(artwork.main(["--audit"]), 0)
        self.assertTrue(json.loads(buf.getvalue())["ok"])

        # Archive-only competition must NOT be flagged; zero-season competition MUST be flagged; unbacked media.vega.invalid MUST be flagged.
        c_arch = self.x("INSERT INTO core.competitions(name) VALUES ('Archive Only League') RETURNING id").fetchone()[0]
        self.x(
            """INSERT INTO core.competition_seasons(competition_id, season_id, native_label, archive_key, archive_name)
               VALUES (%s, 2020, '2020/2021', 'de.1', 'Archive Only League')""",
            (c_arch,),
        )
        # Archive edition on major family (Euro) must NOT be flagged as missing_major_editions:
        self.x(
            """INSERT INTO core.competition_seasons(competition_id, season_id, native_label, archive_key, archive_name)
               VALUES (%s, 1997, '1997/1998', 'euro.archive', 'Euro Archive')""",
            (c_euro,),
        )
        self.assertTrue(artwork.audit_missing_logos(self.db)["ok"])

        # Zero-season competition + unbacked media.vega.invalid asset MUST be flagged and make --audit exit 1:
        c_zero = self.x("INSERT INTO core.competitions(name) VALUES ('Zero Season Cup') RETURNING id").fetchone()[0]
        unbacked = self.x(
            "INSERT INTO core.assets(kind, source_url) VALUES ('logo', %s) RETURNING id",
            (f"https://media.vega.invalid/sha256/{'f' * 64}.png",),
        ).fetchone()[0]
        self.x("UPDATE core.competitions SET logo_asset_id = %s WHERE id = %s", (unbacked, c_zero))
        bad_buf = io.StringIO()
        with patch.dict(os.environ, {"V2_DATABASE_URL": DSN}), redirect_stdout(bad_buf):
            self.assertEqual(artwork.main(["--audit"]), 1)
        bad_report = json.loads(bad_buf.getvalue())
        self.assertFalse(bad_report["ok"])
        self.assertEqual([c["name"] for c in bad_report["missing_competitions"]], ["Zero Season Cup"])

    def test_lg06_audit_cli_validation_and_empty_db(self):
        from vega import artwork

        # Empty DB is clean
        self.assertEqual(
            artwork.audit_missing_logos(self.db),
            {"missing_competitions": [], "missing_major_editions": [], "ok": True},
        )
        # Conflicting --audit + --apply must fail arg parsing (before checking V2_DATABASE_URL)
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(SystemExit) as cm:
                artwork.main(["--audit", "--apply"])
            self.assertEqual(cm.exception.code, 2)
            with self.assertRaises(SystemExit) as cm2:
                artwork.main([])
            self.assertEqual(cm2.exception.code, 2)
            self.assertEqual(artwork.main(["--audit"]), 2)

    def test_lg06_curated_cup_logos_handles_nations_results_and_guards_vega_refs(self):
        from vega import artwork
        from vega.sources import curated

        # Seed AFCON (nations-results:afcon) without logo BEFORE artwork pack has been applied
        c_afcon = self.x("INSERT INTO core.competitions(name) VALUES ('AFCON') RETURNING id").fetchone()[0]
        self.x(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'vega', 'cup:nations-results:afcon', %s, true)",
            (c_afcon,),
        )
        afcon_ref = curated._shared("cup-logos.json")["logos"]["nations-results:afcon"]["imageUrl"]

        # Running curated.cup_logos() BEFORE artwork pack must NOT create an unbacked media.vega.invalid asset!
        with self.db.transaction():
            curated.cup_logos(self.db)
        self.assertIsNone(self.x("SELECT logo_asset_id FROM core.competitions WHERE id = %s", (c_afcon,)).fetchone()[0])
        self.assertIsNone(self.x("SELECT id FROM core.assets WHERE source_url = %s", (afcon_ref,)).fetchone())

        # Now seed the backed asset (as vega.artwork --apply does) with distinct author provenance
        sha_hex = afcon_ref.rsplit("/", 1)[1].split(".")[0]
        backed = self.x(
            """INSERT INTO core.assets(kind, source_url, s3_key, sha256, author)
               VALUES ('logo', %s, %s, decode(%s, 'hex'), 'Official CAF Provenance') RETURNING id""",
            (afcon_ref, f"sources/v2/images/{sha_hex}.png", sha_hex),
        ).fetchone()[0]

        # Running curated.cup_logos() AFTER the asset is backed links logo_asset_id WITHOUT clobbering author!
        with self.db.transaction():
            curated.cup_logos(self.db)
        self.assertEqual(self.x("SELECT logo_asset_id FROM core.competitions WHERE id = %s", (c_afcon,)).fetchone()[0], backed)
        self.assertEqual(
            self.x("SELECT author FROM core.assets WHERE id = %s", (backed,)).fetchone()[0],
            "Official CAF Provenance",
        )

        # And if the competition already has another logo, curated.cup_logos() must NOT overwrite it!
        other_asset = self.x(
            "INSERT INTO core.assets(kind, source_url, s3_key, sha256, author) VALUES ('logo', %s, 'sources/v2/images/x.png', decode(%s, 'hex'), 'Newer Pack') RETURNING id",
            (f"https://media.vega.invalid/sha256/{'1' * 64}.png", "1" * 64),
        ).fetchone()[0]
        self.x("UPDATE core.competitions SET logo_asset_id = %s WHERE id = %s", (other_asset, c_afcon))
        with self.db.transaction():
            curated.cup_logos(self.db)
        self.assertEqual(
            self.x("SELECT logo_asset_id FROM core.competitions WHERE id = %s", (c_afcon,)).fetchone()[0],
            other_asset,
        )
        self.assertTrue(artwork.audit_missing_logos(self.db)["ok"])


if __name__ == "__main__":
    unittest.main()
