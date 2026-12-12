"""Tests for migration 233_ml_shadow_observations.sql, schedule/lineup capture, and Gate B prefix invariance."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import unittest
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from prerequisites import required  # noqa: E402
from vega import ml_observations  # noqa: E402
from vega.normalize import EntityRef, NormalizedFamily  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")


class ObservationPureLogicTest(unittest.TestCase):
    def test_kickoff_precision_never_invents_midnight_utc(self):
        ko = datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(ml_observations.classify_kickoff_precision("2027-01-02", ko), ("exact", date(2027, 1, 2), ko))
        self.assertEqual(ml_observations.classify_kickoff_precision("2027-01-02", None), ("date_only", date(2027, 1, 2), None))
        self.assertEqual(ml_observations.classify_kickoff_precision(None, None), ("missing", None, None))
        with self.assertRaises(ValueError):
            ml_observations.classify_kickoff_precision("2027-01-02", datetime(2027, 1, 2, 15, 0))

    def test_lineup_hash_is_canonical_and_order_independent(self):
        h1 = ml_observations.compute_lineup_hash(
            confirmation_status="confirmed",
            starter_ids=[11, 2, 5, 1, 3, 4, 6, 7, 8, 9, 10],
            bench_ids=[14, 12, 13],
        )
        h2 = ml_observations.compute_lineup_hash(
            confirmation_status="confirmed",
            starter_ids=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 11],
            bench_ids=[12, 13, 14],
        )
        h3 = ml_observations.compute_lineup_hash(
            confirmation_status="probable",
            starter_ids=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11],
            bench_ids=[12, 13, 14],
        )
        self.assertEqual(len(h1), 32)
        self.assertEqual(h1, h2)
        self.assertNotEqual(h1, h3)


@required(DSN and psycopg, "requires disposable local agg DB (VEGA_V2_AGG_TEST_DSN) and psycopg")
class MlObservationsPgTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or target.path != "/vega_v2_agg_test":
            raise RuntimeError("dedicated local agg DB required")
        from template_base import fresh

        cls.db = fresh(DSN)

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("RESET ROLE")
        cls.db.execute("DROP SCHEMA IF EXISTS ml_shadow,api,ops,agg,core CASCADE")
        cls.db.close()

    def setUp(self):
        self.db.execute("RESET ROLE")

    def tearDown(self):
        self.db.execute("RESET ROLE")

    def _seed_edition(self, store) -> tuple[int, int]:
        with self.db.transaction():
            sid = store.season("2026/2027")
        self.db.execute("INSERT INTO core.competitions(id, name, kind) VALUES (9101, 'Obs League', 'league') ON CONFLICT DO NOTHING")
        self.db.execute(
            "INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) "
            "VALUES (9101, 9101, %s, '2026/2027', true) ON CONFLICT DO NOTHING",
            (sid,),
        )
        return sid, 9101

    def test_1_store_hooks_capture_schedule_revisions_and_lineup_observations_under_vega_collect(self):
        from vega.store import Store

        self.db.execute("SET ROLE vega_collect")
        store = Store(self.db)
        self.assertTrue(store._has_ml_observations)
        sid, eid = self._seed_edition(store)

        ko_1 = datetime(2027, 1, 3, 16, 30, tzinfo=timezone.utc)
        ko_2 = datetime(2027, 1, 4, 19, 45, tzinfo=timezone.utc)

        def match_batch(kickoff, status="not_started"):
            return NormalizedFamily(
                references=[
                    EntityRef("team", "t_obsh01", {"name": "Obs Home"}),
                    EntityRef("team", "t_obsa01", {"name": "Obs Away"}),
                ],
                rows={
                    "core.matches": [
                        {
                            "id": "m_obs001",
                            "home_team_id": "t_obsh01",
                            "away_team_id": "t_obsa01",
                            "status": status,
                            "match_date": kickoff.date().isoformat(),
                            "kickoff_at": kickoff,
                        }
                    ]
                },
            )

        mid = store.save_matches(match_batch(ko_1), eid)[0]
        # Repeat identical save must produce 0 additional schedule revisions.
        self.assertEqual(store.save_matches(match_batch(ko_1), eid), [mid])
        revs = self.db.execute(
            "SELECT schedule_revision, kickoff_precision, scheduled_kickoff_at "
            "FROM ml_shadow.fixture_schedule_revisions WHERE season_id = %s AND match_id = %s ORDER BY schedule_revision",
            (sid, mid),
        ).fetchall()
        self.assertEqual(len(revs), 1)
        self.assertEqual(revs[0][:2], (1, "exact"))
        self.assertEqual(revs[0][2].astimezone(timezone.utc), ko_1)

        # Kickoff reschedule appends schedule_revision = 2 while preserving revision 1 immutably.
        store.save_matches(match_batch(ko_2), eid)
        revs_after = self.db.execute(
            "SELECT schedule_revision, scheduled_kickoff_at "
            "FROM ml_shadow.fixture_schedule_revisions WHERE season_id = %s AND match_id = %s ORDER BY schedule_revision",
            (sid, mid),
        ).fetchall()
        self.assertEqual([r[0] for r in revs_after], [1, 2])
        self.assertEqual(revs_after[0][1].astimezone(timezone.utc), ko_1)
        self.assertEqual(revs_after[1][1].astimezone(timezone.utc), ko_2)

        # Save lineups via Store.save_family under vega_collect -> appends lineup_observations.
        home_players = [EntityRef("player", f"p_h{i:05d}", {"name": f"Home {i}"}) for i in range(1, 13)]
        away_players = [EntityRef("player", f"p_a{i:05d}", {"name": f"Away {i}"}) for i in range(1, 13)]

        def lineup_batch(confirmed: bool, bench_swap: bool = False):
            lp_rows = []
            for i in range(1, 13):
                is_starter = (i <= 11) if not bench_swap else (i != 11)
                lp_rows.append({"team_id": "t_obsh01", "player_id": f"p_h{i:05d}", "is_starter": is_starter})
                lp_rows.append({"team_id": "t_obsa01", "player_id": f"p_a{i:05d}", "is_starter": i <= 11})
            return NormalizedFamily(
                references=[*home_players, *away_players],
                rows={
                    "core.lineups": [
                        {"team_id": "t_obsh01", "side": "home", "confirmed": confirmed, "formation": "4-3-3"},
                        {"team_id": "t_obsa01", "side": "away", "confirmed": confirmed, "formation": "4-4-2"},
                    ],
                    "core.lineup_players": lp_rows,
                },
            )

        self.assertTrue(store.save_family(mid, "lineups", lineup_batch(confirmed=False)))
        # Identical replay is a 0-insert no-op.
        self.assertFalse(store.save_family(mid, "lineups", lineup_batch(confirmed=False)))
        # Confirmation + starter change appends source_revision = 2.
        self.assertTrue(store.save_family(mid, "lineups", lineup_batch(confirmed=True, bench_swap=True)))

        obs_rows = self.db.execute(
            """SELECT team_id, source_revision, confirmation_status, cardinality(starter_ids), cardinality(bench_ids)
               FROM ml_shadow.lineup_observations
               WHERE season_id = %s AND match_id = %s
               ORDER BY team_id, source_revision""",
            (sid, mid),
        ).fetchall()
        self.assertEqual(len(obs_rows), 4)
        self.assertEqual([r[1] for r in obs_rows], [1, 2, 1, 2])
        self.assertEqual([r[2] for r in obs_rows], ["unconfirmed", "confirmed", "unconfirmed", "confirmed"])
        self.assertTrue(all(r[3] == 11 and r[4] == 1 for r in obs_rows))

    def test_2_gate_b_prefix_invariance_immutability_archive_guard_and_explain(self):
        t_kickoff = datetime(2027, 1, 10, 18, 0, tzinfo=timezone.utc)
        t60 = t_kickoff - timedelta(minutes=60)
        sid, mid, home_tid, away_tid = 2026, 991001, 501, 502

        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            # Home team: probable at T-120, confirmed published at T-70 and received at T-65 (ADMISSIBLE at T-60!).
            ml_observations.record_lineup_observation(
                self.db,
                season_id=sid,
                match_id=mid,
                team_id=home_tid,
                confirmation_status="probable",
                starter_ids=list(range(1, 12)),
                bench_ids=[12, 13],
                observed_at=t_kickoff - timedelta(minutes=120),
                published_at=t_kickoff - timedelta(minutes=120),
                received_at=t_kickoff - timedelta(minutes=120),
            )
            ml_observations.record_lineup_observation(
                self.db,
                season_id=sid,
                match_id=mid,
                team_id=home_tid,
                confirmation_status="confirmed",
                starter_ids=list(range(1, 12)),
                bench_ids=[12, 13],
                observed_at=t_kickoff - timedelta(minutes=65),
                published_at=t_kickoff - timedelta(minutes=70),
                received_at=t_kickoff - timedelta(minutes=65),
            )
            # Away team: published at T-65, BUT received by Vega late at T-50 (INADMISSIBLE at T-60!).
            ml_observations.record_lineup_observation(
                self.db,
                season_id=sid,
                match_id=mid,
                team_id=away_tid,
                confirmation_status="confirmed",
                starter_ids=list(range(21, 32)),
                bench_ids=[32, 33],
                observed_at=t_kickoff - timedelta(minutes=50),
                published_at=t_kickoff - timedelta(minutes=65),
                received_at=t_kickoff - timedelta(minutes=50),
            )

        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_inference")
            home_before = ml_observations.get_admissible_lineup_as_of(
                self.db, season_id=sid, match_id=mid, team_id=home_tid, deadline_at=t60
            )
            away_before = ml_observations.get_admissible_lineup_as_of(
                self.db, season_id=sid, match_id=mid, team_id=away_tid, deadline_at=t60
            )
        self.assertTrue(home_before["admissible"])
        self.assertFalse(away_before["admissible"])
        self.assertEqual(away_before["reason"], "NO_OBSERVATION_BY_DEADLINE")

        # Gate B prefix-mutation check: a late injury swap arrives after T-60 (T-20).
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_writer")
            ml_observations.record_lineup_observation(
                self.db,
                season_id=sid,
                match_id=mid,
                team_id=home_tid,
                confirmation_status="confirmed",
                starter_ids=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12],
                bench_ids=[11, 13],
                observed_at=t_kickoff - timedelta(minutes=20),
                published_at=t_kickoff - timedelta(minutes=22),
                received_at=t_kickoff - timedelta(minutes=20),
            )

        # Querying at T-60 again MUST yield the exact byte-identical pre-deadline result!
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_ml_inference")
            home_after = ml_observations.get_admissible_lineup_as_of(
                self.db, season_id=sid, match_id=mid, team_id=home_tid, deadline_at=t60
            )
            away_after_late = ml_observations.get_admissible_lineup_as_of(
                self.db, season_id=sid, match_id=mid, team_id=away_tid, deadline_at=t_kickoff - timedelta(minutes=45)
            )
        self.assertEqual(home_after, home_before, "Gate B violated: late observation altered T-60 admissibility")
        self.assertTrue(away_after_late["admissible"], "away lineup becomes admissible only after received_at")

        # Immutability: UPDATE & DELETE blocked for both vega_ml_writer/vega_collect (role) and postgres (trigger).
        for role in ("vega_ml_writer", "vega_collect"):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                with self.db.transaction():
                    self.db.execute(f"SET LOCAL ROLE {role}")
                    self.db.execute("DELETE FROM ml_shadow.lineup_observations WHERE match_id = %s", (mid,))
        with self.assertRaises(psycopg.errors.RestrictViolation):
            with self.db.transaction():
                self.db.execute("DELETE FROM ml_shadow.lineup_observations WHERE match_id = %s", (mid,))

        # Archive removal guard rejects tombstoned match_id.
        self.db.execute(
            "INSERT INTO ops.archive_removals(kind, id, season_id) VALUES ('match', 888777, 2026) ON CONFLICT DO NOTHING"
        )
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            with self.db.transaction():
                self.db.execute("SET LOCAL ROLE vega_ml_writer")
                ml_observations.record_schedule_revision(
                    self.db,
                    season_id=2026,
                    match_id=888777,
                    competition_season_id=None,
                    source="pitchapi",
                    status="not_started",
                    match_date="2027-01-10",
                    scheduled_kickoff_at=t_kickoff,
                    home_team_id=home_tid,
                    away_team_id=away_tid,
                )

        # vega_read is denied both observation tables.
        for tbl in ("ml_shadow.fixture_schedule_revisions", "ml_shadow.lineup_observations"):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                with self.db.transaction():
                    self.db.execute("SET LOCAL ROLE vega_read")
                    self.db.execute(f"SELECT 1 FROM {tbl} LIMIT 1")

        # EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON): 0 Temp Written Blocks.
        plan = self.db.execute(
            """EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
               SELECT observation_id, source_revision, confirmation_status, lineup_hash
               FROM ml_shadow.lineup_observations
               WHERE season_id = %s AND match_id = %s AND team_id = %s
                 AND received_at <= %s AND published_at IS NOT NULL AND published_at <= %s
               ORDER BY source_revision DESC
               LIMIT 1""",
            (sid, mid, home_tid, t60, t60),
        ).fetchone()[0]
        self.assertEqual(plan[0]["Plan"].get("Temp Written Blocks", 0), 0)


if __name__ == "__main__":
    unittest.main()
