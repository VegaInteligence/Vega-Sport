"""The leagues' matchweeks (vega/rounds.py): when a round closes, its Team of the Round and
the Player of the Season race, without a database. The pass over a database is in
test_models.py."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import itertools
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vega import forecast, rounds

T0 = datetime(2026, 11, 6, 19, 0, tzinfo=timezone.utc)  # a Friday


class RoundStateTest(unittest.TestCase):
    def test_a_round_closes_once_its_matches_are_over_and_ranked(self):
        matches = [("finished", T0), ("finished", T0 + timedelta(days=1)), ("finished", T0 + timedelta(days=2))]
        end = T0 + timedelta(days=2, hours=2)
        # Six hours after the end of its last match, once the ranking ran after it.
        self.assertEqual(rounds.round_state(matches, end + timedelta(hours=5), end)[0], "open")
        self.assertEqual(rounds.round_state(matches, end + timedelta(hours=6), end - timedelta(minutes=1))[0], "open")
        self.assertEqual(rounds.round_state(matches, end + timedelta(hours=6), end), ("closed", 3, 0, end))
        # A match still to play keeps it open.
        waiting = matches + [("not_started", T0 + timedelta(days=3))]
        self.assertEqual(rounds.round_state(waiting, T0 + timedelta(days=3, hours=1), end)[0], "open")

    def test_a_postponed_or_late_match_never_blocks_its_round(self):
        end = T0 + timedelta(days=1, hours=2)
        postponed = [("finished", T0), ("finished", T0 + timedelta(days=1)), ("postponed", T0 + timedelta(days=1))]
        self.assertEqual(rounds.round_state(postponed, end + timedelta(hours=6), end), ("closed", 2, 1, end))
        # Moved weeks later: not on time, it does not count.
        moved = [("finished", T0), ("finished", T0 + timedelta(days=1)), ("not_started", T0 + timedelta(days=30))]
        self.assertEqual(rounds.round_state(moved, end + timedelta(hours=6), end)[0], "closed")
        # A status the source never updated, 72 hours after its kick-off.
        stale = [("finished", T0), ("finished", T0 + timedelta(days=1)), ("not_started", T0 + timedelta(days=1))]
        self.assertEqual(rounds.round_state(stale, end + timedelta(hours=6), end)[0], "open")
        self.assertEqual(rounds.round_state(stale, T0 + timedelta(days=4, hours=1), end)[0], "closed")
        # In any case, seven days after the median kick-off; a round nothing was played in has no state.
        waiting = [("finished", T0), ("in_play", T0 + timedelta(days=1))]
        self.assertEqual(rounds.round_state(waiting, T0 + timedelta(days=7), None)[0], "closed")
        self.assertIsNone(rounds.round_state([("not_started", T0)], T0 + timedelta(days=9), None))

    def test_a_week_starts_on_tuesday_noon_utc(self):
        self.assertEqual(rounds.week_key(datetime(2026, 11, 10, 2, 0, tzinfo=timezone.utc)), datetime(2026, 11, 3, 12, tzinfo=timezone.utc))  # Monday night
        self.assertEqual(rounds.week_key(datetime(2026, 11, 10, 19, 0, tzinfo=timezone.utc)), datetime(2026, 11, 10, 12, tzinfo=timezone.utc))  # Tuesday evening
        self.assertEqual(rounds.week_key(datetime(2026, 11, 16, 1, 0, tzinfo=timezone.utc)), datetime(2026, 11, 10, 12, tzinfo=timezone.utc))  # a Sunday in America

    def test_rounds_by_id_or_by_week(self):
        rows = [
            (1, 10, 5, "5", "finished", T0), (1, 11, 5, "5", "finished", T0 + timedelta(days=1)),
            (1, 12, None, None, "not_started", T0 + timedelta(days=60)),  # not in a round yet: left out
            (2, 20, None, None, "finished", T0), (2, 21, None, None, "finished", T0 + timedelta(days=5)),
        ]
        out = rounds.season_rounds(rows)
        self.assertEqual(list(out[1]), ["r5"])
        self.assertEqual([m for m, _, _ in out[1]["r5"][2]], [10, 11])
        self.assertEqual(sorted(out[2]), ["w2026-11-03", "w2026-11-10"])


class AssignmentTest(unittest.TestCase):
    def test_the_assignment_is_exact(self):
        costs = [[4, 1, 3, 9], [2, 0, 5, 9], [3, 2, 2, 9]]
        best = min(itertools.permutations(range(4), 3), key=lambda p: sum(costs[i][j] for i, j in enumerate(p)))
        picked = rounds.assign(costs)
        self.assertEqual(len(set(picked)), 3)
        self.assertEqual(sum(costs[i][j] for i, j in enumerate(picked)), sum(costs[i][j] for i, j in enumerate(best)))

    def test_the_team_of_the_round_picks_its_formation(self):
        roles = (["goalkeeper"] * 2 + ["centre_back"] * 4 + ["full_back"] * 3 + ["defensive_midfielder"] * 3
                 + ["central_midfielder"] * 3 + ["winger"] * 2 + ["centre_forward"] * 3)
        candidates = [(i, role, 90, 0.1 * (i % 7)) for i, role in enumerate(roles)]
        # Three outstanding forwards and few wingers: two forwards up front pay more than wingers.
        candidates += [(100, "centre_forward", 90, 3.0), (101, "centre_forward", 90, 2.9)]
        formation, total, slots = rounds.team_of_round(candidates)
        self.assertEqual(len(slots), 11)
        self.assertEqual(len({s[3][0] for s in slots}), 11)
        self.assertTrue(all(s[3][1] in rounds.SLOT_ROLES[s[2]] for s in slots))
        self.assertIn(formation, ("4-4-2", "3-5-2"))
        self.assertIn(100, {s[3][0] for s in slots})
        self.assertIn(101, {s[3][0] for s in slots})
        # The best formation: no other one reaches its total.
        for other in rounds.FORMATIONS:
            pool = [c for c in candidates if c[2] >= 60]
            slots_other = rounds.formation_slots(other)
            costs = [[-c[3] if c[1] in rounds.SLOT_ROLES[slot] else 1e6 for c in pool] for _, _, slot in slots_other]
            picked = rounds.assign(costs)
            if all(costs[i][j] < 1e6 for i, j in enumerate(picked)):
                self.assertLessEqual(sum(pool[j][3] for j in picked), total + 1e-9)
        # Players of fewer than 60 minutes are left out unless nothing else fills a team.
        short = [(i, role, 30, z) for i, role, _, z in candidates]
        self.assertIsNone(rounds.team_of_round(short))
        half = [(i, role, 50, z) for i, role, _, z in candidates]
        self.assertIsNotNone(rounds.team_of_round(half))


class RaceTest(unittest.TestCase):
    def test_the_race_shrinks_the_mean_grade_and_asks_for_minutes(self):
        rows = [
            (1, 10, 90, 2.0), (1, 10, 90, 2.0), (1, 10, 90, 2.0),  # three full matches at z 2
            (2, 10, 90, 3.0), (2, 10, 90, 3.0),  # two matches: below the three asked
            (3, 11, 90, 1.0), (3, 11, 90, 1.0), (3, 11, 90, 1.0), (3, 11, 10, 9.0),  # a cameo of 10 minutes does not count
            (4, 11, 45, 1.5), (4, 11, 45, 1.5), (4, 11, 45, 1.5),  # half his club's minutes: eligible
        ]
        race = rounds.season_race(rows, {10: 3, 11: 3})
        self.assertEqual([r[0] for r in race], [1, 3, 4])
        self.assertAlmostEqual(race[0][2], 3 * 90 * 2.0 / (270 + 450))
        self.assertAlmostEqual(race[1][2], 270 / (270 + 450))
        self.assertEqual(race[1][3:], (3, 270))


class HeldMatchesTest(unittest.TestCase):
    def test_a_match_of_an_open_round_counts_as_still_to_play(self):
        rows = [(m, 7, h, a, False, "finished", 2, 0, True, True, T0) for m, (h, a) in enumerate(((1, 2), (3, 4), (5, 6), (7, 8)))]
        rows += [(10, 7, 1, 3, False, "not_started", None, None, True, True, T0)]
        table, games = forecast.league_state(rows)[7]
        self.assertEqual(table[1][0], 3)
        held = forecast.league_state(rows, {0})[7]
        self.assertEqual(held[0][1][0], 0)
        self.assertIn((1, 2), held[1])


class UnlabelledPeersAndAmendmentTest(unittest.TestCase):
    """Prevent premature round closure when PitchAPI leaves upcoming matchweek fixtures
    with round_id IS NULL, and ensure amended rounds refresh season projections."""

    def test_unlabelled_sunday_matches_hold_saturday_round_open(self):
        sat = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
        sat_late = datetime(2026, 12, 5, 20, 0, tzinfo=timezone.utc)
        sun_early = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        sun_late = datetime(2026, 12, 6, 16, 30, tzinfo=timezone.utc)
        # PL R14: 7 Saturday finished matches carry round_id=675804; 3 Sunday fixtures have round_id=None.
        rows = [
            (1, 100 + i, 675804, "14", "finished", sat if i < 6 else sat_late, 2 * i + 1, 2 * i + 2)
            for i in range(7)
        ] + [
            (1, 201, None, None, "not_started", sun_early, 15, 16),
            (1, 202, None, None, "not_started", sun_early, 17, 18),
            (1, 203, None, None, "not_started", sun_late, 19, 20),  # Tottenham vs Arsenal
        ]
        by_edition = rounds.season_rounds(rows)
        pending = rounds.pending_round_matches(rows, by_edition)
        self.assertEqual(len(pending[(1, "r675804")]), 3)

        # Sunday 04:01 UTC (6h after Saturday's last match ended, ranked_at after Saturday): MUST stay open!
        sun_morning = sat_late + timedelta(hours=8, minutes=1)
        labelled = [(s, k) for _, s, k in by_edition[1]["r675804"][2]]
        state = rounds.round_state(labelled, sun_morning, sat_late + timedelta(hours=3), pending=pending[(1, "r675804")])
        self.assertEqual(state[0], "open")
        self.assertEqual(state[1], 7)
        self.assertEqual(state[2], 0)

        # Even if Tottenham-Arsenal just finished via score lane (status='finished', round_id=None), hold open!
        rows_score_only = rows[:-1] + [(1, 203, None, None, "finished", sun_late, 19, 20)]
        by_ed2 = rounds.season_rounds(rows_score_only)
        pending2 = rounds.pending_round_matches(rows_score_only, by_ed2)
        self.assertEqual(len(pending2[(1, "r675804")]), 3)
        state2 = rounds.round_state(
            [(s, k) for _, s, k in by_ed2[1]["r675804"][2]],
            sun_late + timedelta(hours=9),
            sun_late + timedelta(hours=3),
            pending=pending2[(1, "r675804")],
        )
        self.assertEqual(state2[0], "open")

        # Once all 3 Sunday matches finish and receive round_id=675804, pending is empty and round closes after 6h grace.
        rows_complete = rows[:7] + [
            (1, 201, 675804, "14", "finished", sun_early, 15, 16),
            (1, 202, 675804, "14", "finished", sun_early, 17, 18),
            (1, 203, 675804, "14", "finished", sun_late, 19, 20),
        ]
        by_ed3 = rounds.season_rounds(rows_complete)
        pending3 = rounds.pending_round_matches(rows_complete, by_ed3)
        self.assertEqual(pending3.get((1, "r675804"), []), [])
        sun_end = sun_late + timedelta(hours=2)
        state3 = rounds.round_state(
            [(s, k) for _, s, k in by_ed3[1]["r675804"][2]],
            sun_end + timedelta(hours=6),
            sun_end,
            pending=pending3.get((1, "r675804"), ()),
        )
        self.assertEqual(state3, ("closed", 10, 0, sun_end))

    def test_friday_match_alone_does_not_close_round_before_weekend(self):
        fri = datetime(2026, 12, 4, 19, 45, tzinfo=timezone.utc)
        sat = datetime(2026, 12, 5, 19, 45, tzinfo=timezone.utc)
        sun = datetime(2026, 12, 6, 19, 45, tzinfo=timezone.utc)
        # Ligue 1 R13: 1 Friday match (PSG vs Toulouse) finished with round_id, 8 Sat/Sun fixtures unlabelled.
        rows = [(1, 1, 675620, "13", "finished", fri, 1, 2)]
        for i in range(1, 9):
            rows.append((1, 1 + i, None, None, "not_started", sat if i <= 5 else sun, 2 * i + 1, 2 * i + 2))
        by_edition = rounds.season_rounds(rows)
        pending = rounds.pending_round_matches(rows, by_edition)
        self.assertEqual(len(pending[(1, "r675620")]), 8)
        sat_morning = fri + timedelta(hours=8, minutes=10)
        state = rounds.round_state(
            [(s, k) for _, s, k in by_edition[1]["r675620"][2]],
            sat_morning,
            fri + timedelta(hours=3),
            pending=pending[(1, "r675620")],
        )
        self.assertEqual(state[0], "open")
        self.assertEqual(state[1], 1)

    def test_midweek_to_weekend_disjoint_teams_postponed_canceled_and_stale(self):
        wed = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)
        sat = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)  # < 4 days after Wed!
        # Midweek R13: 4 finished matches (teams 1..8), 2 postponed unlabelled matches (9v10, 11v12),
        # plus weekend R14 unlabelled matches including 9v11 (both missing from finished R13!).
        rows = [
            (1, 1, 13, "13", "finished", wed, 1, 2),
            (1, 2, 13, "13", "finished", wed, 3, 4),
            (1, 3, 13, "13", "finished", wed, 5, 6),
            (1, 4, 13, "13", "finished", wed, 7, 8),
            # Postponed R13 matches claim teams 9..12 at gap=0 without blocking R13.
            (1, 5, None, None, "postponed", wed, 9, 10),
            (1, 6, None, None, "postponed", wed, 11, 12),
            # Weekend R14 fixtures (< 4d away): 1v3 excluded (teams in R13); 9v11 excluded (claimed by Wed postponed!).
            (1, 11, None, None, "not_started", sat, 1, 3),
            (1, 12, None, None, "not_started", sat, 9, 11),
            # Canceled duplicate on Wed must never shadow a real active match on Thu.
            (1, 13, None, None, "canceled", wed, 13, 14),
            (1, 14, None, None, "not_started", wed + timedelta(days=1), 13, 14),
        ]
        by_edition = rounds.season_rounds(rows)
        pending = rounds.pending_round_matches(rows, by_edition)
        # Only 13v14 (Thu) should remain pending; postponed 9v10/11v12 and Sat 1v3/9v11 must not block.
        self.assertEqual(pending[(1, "r13")], [("not_started", wed + timedelta(days=1))])

        # Stale unlabelled match (> 72h after kickoff) stops blocking closure.
        labelled = [(s, k) for _, s, k in by_edition[1]["r13"][2]]
        thu = wed + timedelta(days=1)
        self.assertEqual(rounds.round_state(labelled, thu + timedelta(hours=71), thu, pending=pending[(1, "r13")])[0], "open")
        self.assertEqual(rounds.round_state(labelled, thu + timedelta(hours=73), thu, pending=pending[(1, "r13")])[0], "closed")

    def test_closed_round_does_not_steal_pending_and_closer_round_wins(self):
        wed = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)
        fri = datetime(2026, 12, 4, 20, 0, tzinfo=timezone.utc)
        sun = datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc)
        # LaLiga R23 (Wed, 2 early matches) + R15 (Fri, 1 match finished) + unlabelled Sun match (teams 7 vs 8).
        rows = [
            (1, 1, 23, "23", "finished", wed, 1, 2),
            (1, 2, 23, "23", "finished", wed, 3, 4),
            (1, 3, 15, "15", "finished", fri, 5, 6),
            (1, 4, None, None, "not_started", sun, 7, 8),
        ]
        by_edition = rounds.season_rounds(rows)
        # Sun is 1d19h from Fri (R15) vs 3d19h from Wed (R23) -> assigned to R15, not R23.
        pending = rounds.pending_round_matches(rows, by_edition)
        self.assertEqual(pending.get((1, "r23"), []), [])
        self.assertEqual(pending[(1, "r15")], [("not_started", sun)])

        # An already-closed round in closed_keys never steals unlabelled matches even when closer in time.
        rows_closed = [
            (1, 1, 14, "14", "finished", fri, 1, 2),
            (1, 2, 15, "15", "finished", sun + timedelta(days=2), 3, 4),
            (1, 3, None, None, "not_started", sun, 5, 6),
        ]
        by_ed2 = rounds.season_rounds(rows_closed)
        pending_closed = rounds.pending_round_matches(rows_closed, by_ed2, closed_keys={(1, "r14")})
        self.assertEqual(pending_closed.get((1, "r14"), []), [])
        self.assertEqual(pending_closed[(1, "r15")], [("not_started", sun)])

    def test_refresh_returns_edition_and_updates_matches_when_closed_round_is_amended(self):
        import contextlib

        sat = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
        sun = datetime(2026, 12, 6, 16, 30, tzinfo=timezone.utc)
        # Round 675804 already closed at played=7, matches=7; now 3 Sunday matches finished (total 10).
        match_rows = [
            (42, 100 + i, 675804, "14", "finished", sat if i < 7 else sun, 2 * i + 1, 2 * i + 2)
            for i in range(10)
        ]
        known_row = [42, "r675804", "closed", 7, 7, 0, sat, "14", sat, sat]
        updates = []

        class FakeConn:
            @contextlib.contextmanager
            def transaction(self):
                yield

            def execute(self, sql, params=None):
                s = str(sql)
                if "FROM core.matches m" in s:
                    return type("C", (), {"fetchall": lambda _self: list(match_rows)})()
                if "FROM agg.power_runs" in s:
                    return type("C", (), {"fetchall": lambda _self: [(2026, sun + timedelta(hours=3))]})()
                if "FROM agg.league_rounds WHERE season_id" in s:
                    return type("C", (), {"fetchall": lambda _self: [tuple(known_row)]})()
                if "FROM agg.league_round_matches" in s or "FROM agg.round_season_race" in s:
                    return type("C", (), {"fetchall": lambda _self: []})()
                if "UPDATE agg.league_rounds" in s:
                    updates.append((s, params))
                    # Apply amendment to in-memory state so a second call verifies idempotency.
                    known_row[2] = "amended"
                    known_row[3] = params[1]
                    known_row[4] = max(known_row[4], params[0])
                return type("C", (), {"fetchall": lambda _self: []})()

        conn = FakeConn()
        changed = rounds.refresh(conn, 2026, sun + timedelta(hours=4))
        self.assertEqual(changed, {42})
        self.assertEqual(len(updates), 1)
        self.assertIn("matches = greatest(matches, %s)", updates[0][0])
        self.assertEqual(updates[0][1][:2], (10, 10))
        # Second pass with unchanged played=10 is a no-op (no spin).
        self.assertEqual(rounds.refresh(conn, 2026, sun + timedelta(hours=5)), set())

    def test_open_league_matches_query_covers_open_unregistered_and_unlabelled_matches(self):
        captured = []

        class FakeConn:
            def execute(self, sql, params=None):
                captured.append((str(sql), params))
                return type("C", (), {"fetchall": lambda _self: [(101,), (102,)]})()

        now = datetime(2026, 12, 6, 19, 0, tzinfo=timezone.utc)
        held = rounds.open_league_matches(FakeConn(), 2026, now=now)
        self.assertEqual(held, {101, 102})
        sql, params = captured[0]
        self.assertIn("agg.league_round_matches", sql)
        self.assertIn("r.round_key = 'r' || m.round_id", sql)
        self.assertIn("m.round_id IS NULL", sql)
        self.assertIn("interval '14 days'", sql)
        self.assertIn("interval '72 hours'", sql)
        self.assertEqual(params, {"season": 2026, "now": now})


if __name__ == "__main__":
    unittest.main()
