"""Tests-first suite for GH #394 / VI-207 (SP-1, SP-2, SP-3): DB migration 202, probable.py incremental/batched refresh, power.partial_years."""
from __future__ import annotations

import datetime as dt
import os
import pathlib
import sys
import unittest

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))
SQL_DIR = ROOT / "sql"
MIGRATION_202 = SQL_DIR / "202_speed_and_worker_fixes.sql"
DSN = os.environ.get("VEGA_V2_SPEED_TEST_DSN") or os.environ.get("VEGA_V2_TEST_DSN")


def _skip_no_db():
    return not (DSN and psycopg)


class Migration202ContractTest(unittest.TestCase):
    """SP-1: static contract checks on 202_speed_and_worker_fixes.sql."""

    def test_migration_file_exists_offline_and_contains_index_and_grant(self):
        self.assertTrue(MIGRATION_202.exists(), f"Missing {MIGRATION_202}")
        sql = MIGRATION_202.read_text(encoding="utf-8")
        # Creating an index on core.matches takes a SHARE lock: MUST NOT carry -- vega:online
        self.assertNotRegex(sql, r"(?m)^\s*--\s*vega:online\b")
        self.assertRegex(sql, r"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+matches_revision_idx\s+ON\s+core\.matches\s*\(\s*revision\s+DESC\s*\)")
        self.assertRegex(sql, r"GRANT\s+SELECT,\s*INSERT,\s*UPDATE,\s*DELETE\s+ON\s+ops\.daily_steps\s+TO\s+vega_calc")


@unittest.skipIf(_skip_no_db(), "requires VEGA_V2_SPEED_TEST_DSN and psycopg")
class SpeedDbAndWorkerLiveTest(unittest.TestCase):
    """SP-1 / SP-2 / SP-3 live PostgreSQL 18.3 tests against migrated disposable DB."""

    @classmethod
    def setUpClass(cls):
        from template_base import fresh

        cls.conn = fresh(DSN)

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "conn", None):
            cls.conn.close()

    def test_sp1_matches_revision_index_and_vega_calc_daily_steps_grant(self):
        idx = self.conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname='core' AND tablename='matches' AND indexname='matches_revision_idx'"
        ).fetchone()
        self.assertIsNotNone(idx, "matches_revision_idx must exist on core.matches")
        self.assertIn("revision DESC", idx[0])

        # Verify vega_calc can SELECT, INSERT, UPDATE, DELETE on ops.daily_steps
        with self.conn.transaction():
            self.conn.execute("SET LOCAL ROLE vega_calc")
            self.conn.execute(
                "INSERT INTO ops.daily_steps(step, last_success_on, last_success_at) VALUES ('gh394_probe', '2026-12-05', now())"
            )
            row = self.conn.execute("SELECT step, last_success_on FROM ops.daily_steps WHERE step='gh394_probe'").fetchone()
            self.assertEqual(row, ("gh394_probe", dt.date(2026, 12, 5)))
            self.conn.execute("UPDATE ops.daily_steps SET retry_at = now() WHERE step='gh394_probe'")
            self.conn.execute("DELETE FROM ops.daily_steps WHERE step='gh394_probe'")

    def test_sp2_probable_refresh_incremental_skip_and_invalidation(self):
        from vega import probable

        # Seed minimal club league + 5 confirmed historical matches across 2 seasons + 1 upcoming match in 2 days
        now = dt.datetime(2026, 12, 5, 12, 0, tzinfo=dt.timezone.utc)
        with self.conn.transaction():
            self.conn.execute("DELETE FROM agg.match_probable_lineup_players")
            self.conn.execute("DELETE FROM agg.match_probable_lineups")
            self.conn.execute("INSERT INTO core.countries(code) VALUES ('FRA') ON CONFLICT DO NOTHING")
            self.conn.execute("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026'), (2026, '2026/2027') ON CONFLICT DO NOTHING")
            self.conn.execute("SELECT core.ensure_season_partitions(2025)")
            self.conn.execute("SELECT core.ensure_season_partitions(2026)")
            self.conn.execute("INSERT INTO core.competitions(id, name, country_code, kind) VALUES (9101, 'Speed League', 'FRA', 'league') ON CONFLICT DO NOTHING")
            self.conn.execute(
                "INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (9101, 9101, 2025, '2025/2026', false), (9102, 9101, 2026, '2026/2027', true) ON CONFLICT DO NOTHING"
            )
            self.conn.execute("INSERT INTO core.teams(id, name, is_national) VALUES (9201, 'Club Alpha', false), (9202, 'Club Beta', false) ON CONFLICT DO NOTHING")
            for pid in range(9301, 9325):
                self.conn.execute("INSERT INTO core.players(id, name) VALUES (%s, %s) ON CONFLICT DO NOTHING", (pid, f"Player {pid}"))
            # 5 finished matches across 2 seasons (2 in 2025, 3 in 2026) to satisfy MIN_RECENT=5 and exercise multi-season SHEETS batching!
            hist = [
                (9400, 9101, 2025, dt.date(2026, 5, 3), dt.datetime(2026, 5, 3, 18, 0, tzinfo=dt.timezone.utc)),
                (9401, 9101, 2025, dt.date(2026, 5, 10), dt.datetime(2026, 5, 10, 18, 0, tzinfo=dt.timezone.utc)),
                (9402, 9102, 2026, dt.date(2026, 11, 10), dt.datetime(2026, 11, 10, 18, 0, tzinfo=dt.timezone.utc)),
                (9403, 9102, 2026, dt.date(2026, 11, 20), dt.datetime(2026, 11, 20, 18, 0, tzinfo=dt.timezone.utc)),
                (9404, 9102, 2026, dt.date(2026, 11, 28), dt.datetime(2026, 11, 28, 18, 0, tzinfo=dt.timezone.utc)),
            ]
            for mid, csid, sid, mday, ko in hist:
                self.conn.execute(
                    """INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date, kickoff_at)
                       VALUES (%s, %s, %s, 'pitchapi', 'finished', 9201, 9202, 2, 1, %s, %s) ON CONFLICT DO NOTHING""",
                    (mid, csid, sid, mday, ko),
                )
                for tid, side, base_pid in ((9201, "home", 9301), (9202, "away", 9313)):
                    self.conn.execute(
                        """INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed, formation)
                           VALUES (%s, %s, %s, %s::core.side, true, '4-3-3') ON CONFLICT DO NOTHING""",
                        (sid, mid, tid, side),
                    )
                    for idx in range(11):
                        pid = base_pid + idx
                        pos = 11 if idx == 0 else (31 if idx <= 4 else (61 if idx <= 7 else 91))
                        self.conn.execute(
                            """INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, position_id, pitch_x, pitch_y, shirt_number)
                               VALUES (%s, %s, %s, %s, true, %s, 0.5, 0.5, %s) ON CONFLICT DO NOTHING""",
                            (sid, mid, tid, pid, pos, idx + 1),
                        )
                        self.conn.execute(
                            """INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played)
                               VALUES (%s, %s, %s, %s, 90) ON CONFLICT DO NOTHING""",
                            (sid, mid, tid, pid),
                        )
            # Upcoming match in 2 days
            self.conn.execute(
                """INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, match_date, kickoff_at)
                   VALUES (9499, 9102, 2026, 'pitchapi', 'not_started', 9201, 9202, '2026-12-07', '2026-12-07T19:00:00Z') ON CONFLICT DO NOTHING"""
            )

        probable.reset_refresh_cache()
        first = probable.refresh(self.conn, now)
        self.assertGreaterEqual(first["sides"], 2)
        self.assertFalse(first.get("skipped", False))

        # Parity check: chunked LATEST_CLUBS (chunk=3) matches default compute() bit-for-bit
        full_out = probable.compute(self.conn, now)
        chunked_out = probable.compute(self.conn, now, latest_clubs_chunk=3)
        self.assertEqual(
            [(t.match_id, t.team_id, r["formation"], r["starters"], r["absent"]) for t, _, r in full_out],
            [(t.match_id, t.team_id, r["formation"], r["starters"], r["absent"]) for t, _, r in chunked_out],
        )

        # Second call with unchanged DB state MUST skip recomputation!
        second = probable.refresh(self.conn, now)
        self.assertTrue(second.get("skipped", False), f"Expected unchanged tick to skip, got {second}")
        self.assertEqual(second["sides"], first["sides"])

        # Mutation 1: non-max match revision bump -> MUST recompute!
        with self.conn.transaction():
            self.conn.execute("UPDATE core.matches SET revision = 10 WHERE id = 9404 AND season_id = 2026")
        self.assertFalse(probable.refresh(self.conn, now).get("skipped", False))
        with self.conn.transaction():
            self.conn.execute("UPDATE core.matches SET revision = 2 WHERE id = 9403 AND season_id = 2026")
        third = probable.refresh(self.conn, now)
        self.assertFalse(third.get("skipped", False), "Non-max revision bump must invalidate probable cache")

        # Mutation 2: in-place shirt_number edit on core.lineup_players -> MUST recompute & persist new shirt!
        with self.conn.transaction():
            self.conn.execute(
                "UPDATE core.lineup_players SET shirt_number = 99 WHERE season_id = 2026 AND match_id = 9404 AND team_id = 9201 AND player_id = 9301"
            )
        shirt_res = probable.refresh(self.conn, now)
        self.assertFalse(shirt_res.get("skipped", False), "In-place shirt_number edit must invalidate probable cache")
        stored_shirt = self.conn.execute(
            "SELECT shirt_number FROM agg.match_probable_lineup_players WHERE match_id = 9499 AND team_id = 9201 AND player_id = 9301"
        ).fetchone()
        self.assertEqual(stored_shirt, (99,))

        # Mutation 3: add injury then edit its label in-place -> BOTH MUST recompute!
        with self.conn.transaction():
            self.conn.execute(
                """INSERT INTO core.player_injuries(player_id, source, kind, label, start_date, end_date, as_of)
                   VALUES (9302, 'transfermarkt', 'injury', 'Hamstring', '2026-12-01', '2026-12-20', '2026-12-05')"""
            )
        fourth = probable.refresh(self.conn, now)
        self.assertFalse(fourth.get("skipped", False), "Injury insert must invalidate probable cache")
        with self.conn.transaction():
            self.conn.execute(
                "UPDATE core.player_injuries SET label = 'Ankle sprain' WHERE player_id = 9302 AND source = 'transfermarkt'"
            )
        label_res = probable.refresh(self.conn, now)
        self.assertFalse(label_res.get("skipped", False), "In-place injury label edit must invalidate probable cache")

        # Mutation 4: deleting a single child starter row -> MUST recompute!
        with self.conn.transaction():
            self.conn.execute(
                "DELETE FROM agg.match_probable_lineup_players WHERE match_id = 9499 AND team_id = 9201 AND player_id = 9301"
            )
        child_res = probable.refresh(self.conn, now)
        self.assertFalse(child_res.get("skipped", False), "Missing child player row must force recompute")

        # Mutation 5: method switch probable-v3 -> probable-v2 -> probable-v3 MUST NOT skip!
        v2_res = probable.refresh(self.conn, now, method="probable-v2")
        self.assertFalse(v2_res.get("skipped", False))
        v3_again = probable.refresh(self.conn, now, method="probable-v3")
        self.assertFalse(v3_again.get("skipped", False), "Switching back to probable-v3 must overwrite probable-v2 output")
        methods = {r[0] for r in self.conn.execute("SELECT DISTINCT method FROM agg.match_probable_lineups").fetchall()}
        self.assertEqual(methods, {"probable-v3"})

        # Mutation 6: 400-day rolling cutoff crossing same-day without DB writes -> MUST recompute and drop ineligible side!
        cutoff_now = dt.datetime(2027, 6, 7, 17, 55, tzinfo=dt.timezone.utc)  # 9400 was 2026-05-03 18:00 -> 399d 23h 55m ago!
        with self.conn.transaction():
            self.conn.execute(
                "UPDATE core.matches SET kickoff_at = '2027-06-09T19:00:00Z', match_date = '2027-06-09' WHERE id = 9499 AND season_id = 2026"
            )
        probable.reset_refresh_cache()
        before_exp = probable.refresh(self.conn, cutoff_now)
        self.assertEqual(before_exp["sides"], 2)
        after_exp = probable.refresh(self.conn, cutoff_now + dt.timedelta(minutes=15))  # 400d 0h 10m -> 9400 drops out!
        self.assertFalse(after_exp.get("skipped", False), "Crossing 400-day rolling cutoff same-day must invalidate cache")
        self.assertEqual(after_exp["sides"], 0, "With only 4 qualifying matches left (< MIN_RECENT=5), sides must drop to 0")

        # Regression: WINDOWS away-side query preserves matches where home_team_id IS NULL (IS DISTINCT FROM)
        with self.conn.transaction():
            self.conn.execute("UPDATE core.matches SET home_team_id = NULL WHERE id = 9402 AND season_id = 2026")
            self.conn.execute(
                "UPDATE core.matches SET kickoff_at = '2026-12-07T19:00:00Z', match_date = '2026-12-07' WHERE id = 9499 AND season_id = 2026"
            )
        null_home_windows = probable._windows(self.conn, {9202}, now)
        self.assertIn(9202, null_home_windows, "Away team with NULL home_team_id on 1 of 5 matches must retain all 5 sheets")
        self.assertEqual(len(null_home_windows[9202]), 5)

    def test_sp3_power_partial_years_live_and_invalidation(self):
        from vega import power

        # Seed season 2025 with a Sept match that has stats, plus an existing eligible June 2025 match WITHOUT stats yet.
        with self.conn.transaction():
            self.conn.execute("INSERT INTO core.countries(code) VALUES ('FRA') ON CONFLICT DO NOTHING")
            self.conn.execute("INSERT INTO core.seasons(id, label) VALUES (2024, '2024/2025'), (2025, '2025/2026') ON CONFLICT DO NOTHING")
            self.conn.execute("SELECT core.ensure_season_partitions(2024)")
            self.conn.execute("SELECT core.ensure_season_partitions(2025)")
            self.conn.execute("INSERT INTO core.competitions(id, name, country_code, kind) VALUES (9101, 'Speed League', 'FRA', 'league') ON CONFLICT DO NOTHING")
            self.conn.execute(
                "INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (9101, 9101, 2025, '2025/2026', false) ON CONFLICT DO NOTHING"
            )
            self.conn.execute("INSERT INTO core.teams(id, name, is_national) VALUES (9201, 'Club Alpha', false), (9202, 'Club Beta', false) ON CONFLICT DO NOTHING")
            self.conn.execute("INSERT INTO core.players(id, name) VALUES (9301, 'Player 9301') ON CONFLICT DO NOTHING")
            self.conn.execute(
                """INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date, kickoff_at)
                   VALUES
                     (9411, 9101, 2025, 'pitchapi', 'finished', 9201, 9202, 1, 0, '2025-09-15', '2025-09-15T18:00:00Z'),
                     (9410, 9101, 2025, 'pitchapi', 'finished', 9201, 9202, 1, 0, '2025-06-15', '2025-06-15T18:00:00Z')
                   ON CONFLICT DO NOTHING"""
            )
            self.conn.execute(
                """INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played)
                   VALUES (2025, 9411, 9201, 9301, 90) ON CONFLICT DO NOTHING"""
            )
        # Before June match gets stats, 2024 is NOT a partial year even though season 2025 already has stats!
        self.assertNotIn(2024, power.partial_years(self.conn))

        # Backfilling stats on the June 2025 match (without changing match revision!) MUST immediately make 2024 partial!
        with self.conn.transaction():
            self.conn.execute(
                """INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played)
                   VALUES (2025, 9410, 9201, 9301, 90) ON CONFLICT DO NOTHING"""
            )
        self.assertIn(2024, power.partial_years(self.conn), "Adding stats on a pre-Aug-1 match inside an already-populated season must immediately flip partial_years()")

        # Adding stats directly into season 2024 must remove 2024 from partial_years!
        with self.conn.transaction():
            self.conn.execute(
                "INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (9100, 9101, 2024, '2024/2025', false) ON CONFLICT DO NOTHING"
            )
            self.conn.execute(
                """INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date, kickoff_at)
                   VALUES (9409, 9100, 2024, 'pitchapi', 'finished', 9201, 9202, 1, 0, '2025-03-10', '2025-03-10T18:00:00Z') ON CONFLICT DO NOTHING"""
            )
            self.conn.execute(
                """INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played)
                   VALUES (2024, 9409, 9201, 9301, 90) ON CONFLICT DO NOTHING"""
            )
        self.assertNotIn(2024, power.partial_years(self.conn), "Adding stats to season 2024 must remove it from partial_years")


if __name__ == "__main__":
    unittest.main()
