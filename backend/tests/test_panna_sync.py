"""The hosted runner's durable inventory, claim and recovery boundary on PostgreSQL."""
import os
from pathlib import Path
import sys
import unittest
from datetime import UTC, date, datetime

from prerequisites import required

try:
    import psycopg
except ImportError:
    psycopg = None

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "infra/aws/panna"))
DSN = os.environ.get("VEGA_V2_PANNA_SYNC_TEST_DSN")


@required(DSN and psycopg, "requires VEGA_V2_PANNA_SYNC_TEST_DSN and psycopg")
class DailyQueueTest(unittest.TestCase):
    def setUp(self):
        from vega.store import connect_local

        self.db = connect_local(DSN)
        self.addCleanup(self.db.close)
        self.db.execute("DROP SCHEMA IF EXISTS panna_sync CASCADE")
        self.db.execute((ROOT / "infra/aws/panna/queue.sql").read_text())

    def test_inventory_claim_expire_and_recover_after_lost_ack(self):
        import autosync

        asset = {"origin": "github", "container": "opta-latest", "name": "opta_fixtures.parquet",
                 "sha256": "f" * 64, "bytes": 42, "asset_id": 7, "updated_at": "2026-11-28T01:00:00Z",
                 "url": "https://github.com/peteowen1/pannadata/releases/download/opta-latest/opta_fixtures.parquet"}
        t = datetime(2026, 11, 28, 1, tzinfo=UTC)
        cutoff = date(2026, 11, 28)
        queue = autosync.Queue(self.db)
        self.assertTrue(queue.discovery_due(t))
        queue.discover({"fixture": asset}, cutoff, t)
        queue.discover({"fixture": asset}, cutoff, t)
        first = queue.claim(t)
        self.assertIsNotNone(first)
        self.assertIsNone(queue.claim(t))
        self.db.execute("UPDATE panna_sync.work SET lease_until=%s", (t,))
        second = queue.claim(t)
        self.assertEqual(first["id"], second["id"])
        self.assertNotEqual(first["fence"], second["fence"])
        self.assertFalse(queue.finish(first, "verified", "PROOF", t, run_id=99))
        self.assertTrue(queue.finish(second, "verified", "PROOF", t, run_id=99))
        self.assertFalse(queue.discovery_due(t))
        self.assertEqual(self.db.execute("SELECT state,detail FROM panna_sync.sources WHERE source_key=%s",
                                         (autosync.SOURCE,)).fetchone(), ("partial", "LINEUPS_PIN_MISSING"))
        self.assertEqual(self.db.execute("SELECT status,run_id FROM panna_sync.work WHERE id=%s",
                                       (second["id"],)).fetchone(), ("verified", 99))

    def test_unsupported_and_identity_dependencies_stay_open(self):
        import autosync

        t = datetime(2026, 11, 28, 1, tzinfo=UTC)
        queue = autosync.Queue(self.db)
        def make(name, sha):
            return {"origin": "github", "container": "opta-latest", "name": name, "sha256": sha,
                    "bytes": 31, "asset_id": 11, "updated_at": "2026-11-28T01:00:00Z",
                    "url": "https://github.com/peteowen1/pannadata/releases/download/opta-latest/" + name}

        queue.discover({"fixture": make("opta_fixtures.parquet", "a" * 64),
                        "event": make("events_test.parquet", "b" * 64),
                        "unsupported": make("unknown.rds", "c" * 64)}, t.date(), t)
        states = dict(self.db.execute("SELECT handler,status FROM panna_sync.work"))
        self.assertEqual(states, {"fixtures": "pending", "identity": "dependency_pending",
                                 "actions": "dependency_pending", "unsupported": "handler_pending"})
        self.assertEqual(queue.claim(t)["handler"], "fixtures")
        self.assertIsNone(queue.claim(t))

        queue.activate_dependencies(True, True)
        identity = self.db.execute("SELECT status,reason FROM panna_sync.work WHERE handler='identity'").fetchone()
        self.assertEqual(identity, ("dependency_pending", "LINEUPS_PIN_MISSING"))

    def test_identity_and_actions_require_the_same_alias_generation(self):
        import autosync

        t = datetime(2026, 11, 28, 1, tzinfo=UTC)
        queue = autosync.Queue(self.db)
        def make(name, sha, asset_id, updated="2026-11-28T01:00:00Z"):
            return {"origin": "github", "container": "opta-latest", "name": name,
                    "sha256": sha * 64, "bytes": 31, "asset_id": asset_id,
                    "updated_at": updated, "url": autosync.RELEASE_URL + name,
                    "publication": {"status": "manifest_attested", "generation": "source-fixture-test", "sha256": "b"*64}}

        fixture = make(autosync.ASSET, "a", 7)
        event = make("events_test.parquet", "c", 9)
        future_lineups = make("opta_lineups.parquet", "b", 8, "2026-11-29T01:00:00Z")
        queue.discover({"fixture": fixture, "event": event, "lineups": future_lineups}, t.date(), t)
        self.assertEqual(self.db.execute("SELECT reason FROM panna_sync.work WHERE handler='identity'").fetchone(),
                         ("LINEUPS_PIN_CONTRADICTORY",))
        selected = queue.claim(t)
        self.assertEqual(selected["handler"], "fixtures")
        self.assertTrue(queue.finish(selected, "verified", "PROOF", t, run_id=1))
        queue.activate_dependencies(True, True)
        self.assertIsNone(queue.claim(t))

        contradictory = make("opta_lineups.parquet", "d", 19)
        contradictory["publication"]["generation"] = "unrelated"
        self.assertFalse(queue.discover({"fixture": fixture, "event": event, "lineups": contradictory}, t.date(), t))
        missing = make("opta_lineups.parquet", "d", 19)
        missing.pop("publication")
        self.assertFalse(queue.discover({"fixture": fixture, "event": event, "lineups": missing}, t.date(), t))
        self.assertEqual(self.db.execute("SELECT detail FROM panna_sync.sources WHERE source_key=%s",
                                         (autosync.SOURCE,)).fetchone(), ("LINEUPS_PUBLICATION_NOT_VERIFIED",))
        for alias in ("d", "e"):
            lineups = make("opta_lineups.parquet", alias, 10 + ord(alias), "2026-11-27T02:00:00Z")
            self.assertTrue(queue.discover({"fixture": fixture, "event": event, "lineups": lineups}, t.date(), t))
        queue.activate_dependencies(True, True)
        self.assertEqual(self.db.execute("SELECT DISTINCT status FROM panna_sync.work WHERE asset_name=%s AND handler='unsupported'",
                                         (autosync.LINEUPS,)).fetchall(), [("handler_pending",)])
        first = queue.claim(t)
        self.assertEqual((first["handler"], first["alias_pin"]), ("identity", "d" * 64))
        self.assertTrue(queue.finish(first, "verified", "PROOF", t, run_id=2))
        queue.activate_dependencies(True, True)
        actions = self.db.execute("SELECT alias_pin,status FROM panna_sync.work WHERE handler='actions'").fetchall()
        self.assertEqual(dict(actions), {"": "dependency_pending", "d"*64: "pending", "e"*64: "dependency_pending"})

        tomorrow = datetime(2026, 11, 29, 1, tzinfo=UTC)
        self.assertTrue(queue.discovery_due(tomorrow))
        assets = {"fixture": fixture, "event": event, "lineups": lineups}
        self.assertTrue(queue.discover(assets, tomorrow.date(), tomorrow))
        queue.activate_dependencies(True, True)
        self.assertEqual(self.db.execute("SELECT status FROM panna_sync.work WHERE handler='identity' AND cutoff=%s",
                                         (tomorrow.date(),)).fetchone(), ("handler_pending",))
        corrected_fixture = make(autosync.ASSET, "f", 42, "2026-11-29T00:30:00Z")
        assets["fixture"] = corrected_fixture
        self.assertTrue(queue.discover(assets, tomorrow.date(), tomorrow))
        queue.activate_dependencies(True, True)
        self.assertEqual(dict(self.db.execute("SELECT fixture_pin,status FROM panna_sync.work WHERE handler='actions' AND cutoff=%s",
                                              (tomorrow.date(),))), {"a"*64: "dependency_pending", "f"*64: "dependency_pending"})
        self.assertEqual(self.db.execute("SELECT count(*) FROM panna_sync.work WHERE handler='identity' AND cutoff=%s",
                                         (tomorrow.date(),)).fetchone(), (2,))

    def test_catalog_keeps_unhandled_channels_and_new_pins_open(self):
        import autosync
        from datetime import timedelta

        t = datetime(2026, 11, 28, 1, tzinfo=UTC)
        queue = autosync.Queue(self.db)
        self.assertTrue(queue.catalog_due(t))
        queue.record_catalog(None, t)
        self.assertFalse(queue.catalog_due(t))
        channel = {"origin": "r2", "container": "football", "generation": "r1"}
        publication = {"source_key": "r2:football:players.rds", "sha256": "a"*64,
                       "disposition": "scope_pending", "kind": "publication",
                       "verification": "manifest_attested", "bytes": 42, "generation": "r1"}
        now = t + timedelta(minutes=30)
        self.assertTrue(queue.catalog_due(now))
        queue.record_catalog({"channels": [channel, {"origin":"github","container":"opta-other"}],
                              "assets": [publication]}, now)
        queue.record_catalog({"channels": [channel], "assets": [publication]}, now)
        queue.record_catalog({"channels": [channel], "assets": [{**publication, "sha256":"b"*64}]}, now)
        self.assertFalse(queue.catalog_due(now))
        self.assertEqual(self.db.execute("SELECT count(*) FROM panna_sync.catalog").fetchone(), (2,))
        self.assertEqual(self.db.execute("SELECT status FROM panna_sync.catalog ORDER BY digest").fetchall(),
                         [("scope_pending",), ("scope_pending",)])
        self.assertEqual(self.db.execute("SELECT state FROM panna_sync.sources WHERE source_key='r2:football'").fetchone(),
                         ("handler_pending",))
        self.assertIsNone(queue.claim(now))
