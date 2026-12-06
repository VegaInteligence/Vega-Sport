"""Red-before-code tests for GH #417 / VI-217 (PL-79, PL-80, PL-81, PL-82)."""

from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from vega.live import handoff
from vega.live.broadcast import MemoryPublisher
from vega.live.ingestor import Ingestor
from vega.live.model import Event, Fixture, LiveAdapter, Snapshot
from vega.live.pitchapi_adapter import normalize_live_snapshot
from vega.live.store import MemoryStore


def _dt(minute_offset=0):
    return datetime(2026, 12, 5, 19, 0, tzinfo=timezone.utc) + timedelta(minutes=minute_offset)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class _ScriptedAdapter(LiveAdapter):
    name = "pitchapi"
    provider = "pitchapi"
    explicit_cancellations = False

    def __init__(self, polls, tracked_rows=None):
        self._polls = list(polls)
        self._tracked_rows = tracked_rows or {}

    def fixtures(self, start, end):
        return []

    def poll(self, fixture):
        if self._polls:
            return self._polls.pop(0)
        return Snapshot(status="in_play", minute=57, home_score=1, away_score=1, fetched_at=_dt(60))

    def refresh_tracked(self, conn, match_ids):
        return {mid: dict(self._tracked_rows[mid]) for mid in match_ids if mid in self._tracked_rows}


class _FakeClock:
    def __init__(self, current):
        self.current = current

    def __call__(self):
        return self.current


class GH417LiveSuspendedShootoutTests(unittest.TestCase):
    def _fixture(self, *, is_neutral=False, core_source="pitchapi"):
        return Fixture(
            key="m_gh417a",
            kickoff_at=_dt(0),
            home="Home FC",
            away="Away FC",
            home_key="t_home01",
            away_key="t_away01",
            match_id=41701,
            home_canon_id=101,
            away_canon_id=202,
            core_source=core_source,
            is_neutral=is_neutral,
            core_status="in_play",
        )

    def _raw(self, *, status="in_play", period="2ND_HALF", minute=57, hs=1, as_=1, ph=None, pa=None, flipped=False, events=None):
        home_id, away_id = ("t_away01", "t_home01") if flipped else ("t_home01", "t_away01")
        doc = {
            "match_id": "m_gh417a",
            "status": status,
            "live": status not in ("finished", "postponed", "canceled", "cancelled", "abandoned", "awarded"),
            "clock": {"minute": minute, "period": period},
            "home_team": {"id": home_id, "name": "Home"},
            "away_team": {"id": away_id, "name": "Away"},
            "score_home": hs,
            "score_away": as_,
            "events": events or [],
            "stats": {},
        }
        if ph is not None:
            doc["score_penalty_home"] = ph
        if pa is not None:
            doc["score_penalty_away"] = pa
        return doc

    def _make_ingestor(self, adapter, clock):
        store = MemoryStore()
        store.put_state({
            "match": "m_gh417a",
            "match_id": 41701,
            "provider": "pitchapi",
            "provider_match": "m_gh417a",
            "home_name": "Home FC",
            "away_name": "Away FC",
            "home_team": "t_home01",
            "away_team": "t_away01",
            "kickoff_at": _iso(_dt(0)),
            "status": "scheduled",
            "revision": 0,
            "core_families": [],
            "expires_at": int((_dt(0) + timedelta(hours=72)).timestamp()),
        })
        pub = MemoryPublisher()
        ing = Ingestor(None, adapter, store, pub, clock=clock, owner="o1", state_refresh_interval=1.0)
        return ing, store, pub

    # --- PL-79: Live suspended indicator ---
    def test_pl79_adapter_preserves_suspended_flag_without_changing_status(self):
        fx = self._fixture()
        snap = normalize_live_snapshot(self._raw(status="suspended", period=None, minute=57, hs=1, as_=1), fx)
        self.assertEqual(snap.status, "in_play")
        self.assertIsNone(snap.period)
        self.assertTrue(snap.is_suspended)

        resumed = normalize_live_snapshot(self._raw(status="in_play", period="2ND_HALF", minute=58, hs=1, as_=1), fx)
        self.assertFalse(resumed.is_suspended)

    def test_pl79_ingestor_broadcasts_suspend_and_resume_and_silent_core_fallback(self):
        clock = _FakeClock(_dt(57))
        polls = [
            Snapshot(status="in_play", period="second_half", minute=57, home_score=1, away_score=1, fetched_at=_dt(57)),
            Snapshot(status="in_play", period=None, minute=57, home_score=1, away_score=1, is_suspended=True, fetched_at=_dt(58)),
            # Stale frame must NOT clear suspended!
            Snapshot(status="in_play", period="second_half", minute=57, home_score=1, away_score=1, is_suspended=False, is_stale=True, fetched_at=_dt(58) + timedelta(seconds=10)),
            # Fresh resume clears suspended and removes attribute
            Snapshot(status="in_play", period="second_half", minute=58, home_score=1, away_score=1, is_suspended=False, fetched_at=_dt(62)),
        ]
        adapter = _ScriptedAdapter(polls)
        ing, store, pub = self._make_ingestor(adapter, clock)

        ing.step()  # rev 1: in_play, not suspended
        st = store.get_state("m_gh417a")
        self.assertNotIn("suspended", st)

        clock.current = _dt(58)
        ing.step()  # rev 2: suspended=True
        st = store.get_state("m_gh417a")
        self.assertTrue(st.get("suspended"))
        self.assertEqual(st["revision"], 2)
        self.assertTrue(pub.sent[-1][1][0]["state"]["suspended"])

        clock.current = _dt(59)
        ing.step()  # stale frame must keep suspended=True
        st = store.get_state("m_gh417a")
        self.assertTrue(st.get("suspended"))
        self.assertEqual(st["revision"], 2)

        clock.current = _dt(62)
        ing.step()  # fresh resume -> suspended cleared
        st = store.get_state("m_gh417a")
        self.assertFalse(st.get("suspended", False))
        self.assertNotIn("suspended", st)
        self.assertEqual(st["revision"], 3)
        self.assertFalse(pub.sent[-1][1][0]["state"]["suspended"])

        # Silent feed (> 180s since last_fresh_at) + core_status="suspended" -> synced via _refresh_tracked
        ing.conn = object()
        adapter._tracked_rows = {
            41701: {"provider_key": "m_gh417a", "status": "suspended", "kickoff_at": _dt(0), "eligible": True}
        }
        clock.current = _dt(66)  # 4 minutes since last_fresh_at=_dt(62)
        ing._renew_ingestor_lease()
        ing._refresh_tracked(clock.current, [store.get_state("m_gh417a")])
        st = store.get_state("m_gh417a")
        self.assertTrue(st.get("suspended"))
        self.assertEqual(st["revision"], 4)
        self.assertTrue(pub.sent[-1][1][0]["state"]["suspended"])

    # --- PL-80: Live shootout penalties ---
    def test_pl80_adapter_parses_and_orients_penalty_scores(self):
        fx = self._fixture(is_neutral=True)
        resolver = lambda k: {"t_home01": 101, "t_away01": 202}.get(k)
        # Flipped neutral fixture: raw home=0, away=2 -> oriented home=2, away=0 (preserving 0!)
        snap = normalize_live_snapshot(
            self._raw(status="in_play", period="PEN", minute=120, hs=1, as_=1, ph=0, pa=2, flipped=True),
            fx,
            team_resolver=resolver,
        )
        self.assertEqual(snap.home_penalty_score, 2)
        self.assertEqual(snap.away_penalty_score, 0)

    def test_pl80_shootout_only_change_bumps_revision_and_handoff_propagates_penalties(self):
        clock = _FakeClock(_dt(120))
        polls = [
            Snapshot(
                status="in_play", period="penalties", minute=120,
                home_score=1, away_score=1,
                home_penalty_score=0, away_penalty_score=1,
                fetched_at=_dt(120),
            ),
            # Shootout-only update: 0-1 -> 0-2 (regulation score unchanged at 1-1!)
            Snapshot(
                status="in_play", period="penalties", minute=120,
                home_score=1, away_score=1,
                home_penalty_score=0, away_penalty_score=2,
                fetched_at=_dt(121),
            ),
            # Finished with event-derived shootout fallback (no explicit score_penalty_* on frame)
            Snapshot(
                status="finished", period="penalties", minute=120,
                home_score=1, away_score=1,
                is_live=False,
                events=(
                    Event("pk1", "penalty_goal", 120, "home", period="penalties"),
                    Event("pk2", "penalty_goal", 120, "away", period="penalties"),
                    Event("pk3", "penalty_goal", 120, "away", period="penalties"),
                    Event("pk4", "penalty_goal", 120, "away", period="penalties"),
                ),
                fetched_at=_dt(125),
            ),
        ]
        adapter = _ScriptedAdapter(polls)
        ing, store, pub = self._make_ingestor(adapter, clock)

        ing.step()  # rev 1: 0-1 pens
        st = store.get_state("m_gh417a")
        self.assertEqual((st.get("home_penalty_score"), st.get("away_penalty_score")), (0, 1))
        self.assertEqual(st["revision"], 1)
        self.assertEqual(pub.sent[-1][1][0]["state"]["home_penalty_score"], 0)
        self.assertEqual(pub.sent[-1][1][0]["state"]["away_penalty_score"], 1)

        clock.current = _dt(121)
        ing.step()  # rev 2: 0-2 pens -> MUST bump revision and broadcast!
        st = store.get_state("m_gh417a")
        self.assertEqual((st.get("home_penalty_score"), st.get("away_penalty_score")), (0, 2))
        self.assertEqual(st["revision"], 2)
        self.assertEqual(pub.sent[-1][1][0]["state"]["away_penalty_score"], 2)

        clock.current = _dt(125)
        ing.step()  # rev 3: event fallback 1-3 pens
        st = store.get_state("m_gh417a")
        self.assertEqual((st.get("home_penalty_score"), st.get("away_penalty_score")), (1, 3))

        # Core handoff with authoritative (4, 3) penalties propagates to live state + broadcast!
        core_view_val = {
            "status": "finished",
            "score": (1, 1),
            "events": True,
            "stats": True,
            "events_status": "ok",
            "stats_status": "ok",
            "goals": [],
            "core_revision": 5,
            "penalty_score": (4, 3),
        }
        clock.current = _dt(130)
        ing.conn = object()
        with patch.object(
            handoff,
            "reconcile_locked",
            return_value=(core_view_val, ["score", "events", "stats"], True, True, None, False, {}),
        ):
            ing.hand_over(store.get_state("m_gh417a"), clock.current)
        st = store.get_state("m_gh417a")
        self.assertEqual((st.get("home_penalty_score"), st.get("away_penalty_score")), (4, 3))
        self.assertEqual(pub.sent[-1][1][0]["state"]["home_penalty_score"], 4)
        self.assertEqual(pub.sent[-1][1][0]["state"]["away_penalty_score"], 3)

    def test_codex_partial_shootout_ledger_does_not_regress_authoritative_totals(self):
        clock = _FakeClock(_dt(120))
        polls = [
            # Frame 1: authoritative 3-2 shootout with only 1 recorded penalty goal in kick ledger
            Snapshot(
                status="in_play", period="penalties", minute=120, home_score=1, away_score=1,
                home_penalty_score=3, away_penalty_score=2, is_live=True,
                events=(Event("pk1", "penalty_goal", 120, "home", period="penalties"),),
                fetched_at=_dt(120),
            ),
            # Frame 2: fresh frame omits score_penalty_* while kick ledger still has only 1 home goal
            Snapshot(
                status="in_play", period="penalties", minute=120, home_score=1, away_score=1,
                home_penalty_score=None, away_penalty_score=None, is_live=True,
                events=(),
                fetched_at=_dt(121),
            ),
        ]
        adapter = _ScriptedAdapter(polls)
        ing, store, _pub = self._make_ingestor(adapter, clock)
        ing.step()
        self.assertEqual((store.get_state("m_gh417a")["home_penalty_score"], store.get_state("m_gh417a")["away_penalty_score"]), (3, 2))
        clock.current = _dt(121)
        ing.step()
        self.assertEqual((store.get_state("m_gh417a")["home_penalty_score"], store.get_state("m_gh417a")["away_penalty_score"]), (3, 2))

    def test_codex_ledger_derived_shootout_allows_kick_cancellation_decrease(self):
        clock = _FakeClock(_dt(120))
        polls = [
            # Frame 1: ledger-derived 1-1 shootout (explicit totals omitted)
            Snapshot(
                status="in_play", period="penalties", minute=120, home_score=1, away_score=1,
                home_penalty_score=None, away_penalty_score=None, is_live=True,
                events=(
                    Event("pk1", "penalty_goal", 120, "home", period="penalties"),
                    Event("pk2", "penalty_goal", 120, "away", period="penalties"),
                ),
                fetched_at=_dt(120),
            ),
            # Frame 2: fresh frame cancels the home kick (pk1) without supplying explicit totals -> must decrease 1-1 -> 0-1
            Snapshot(
                status="in_play", period="penalties", minute=120, home_score=1, away_score=1,
                home_penalty_score=None, away_penalty_score=None, is_live=True,
                events=(
                    Event("pk1", "penalty_goal", 120, "home", period="penalties", is_cancelled=True),
                    Event("pk2", "penalty_goal", 120, "away", period="penalties"),
                ),
                fetched_at=_dt(121),
            ),
        ]
        adapter = _ScriptedAdapter(polls)
        adapter.explicit_cancellations = True
        ing, store, _pub = self._make_ingestor(adapter, clock)
        ing.step()
        self.assertEqual((store.get_state("m_gh417a")["home_penalty_score"], store.get_state("m_gh417a")["away_penalty_score"]), (1, 1))
        self.assertFalse(store.get_state("m_gh417a").get("penalty_score_authoritative"))
        clock.current = _dt(121)
        ing.step()
        self.assertEqual((store.get_state("m_gh417a")["home_penalty_score"], store.get_state("m_gh417a")["away_penalty_score"]), (0, 1))

    # --- PL-81: L1 status_reason + L4 core-settled score family ---
    def test_pl81_status_reason_and_settled_score_family(self):
        fx = self._fixture()
        for raw_st, expected_reason in [
            ("postponed", "postponed"),
            ("cancelled", "canceled"),
            ("canceled", "canceled"),
            ("awarded", "awarded"),
            ("abandoned", "abandoned"),
        ]:
            snap = normalize_live_snapshot(self._raw(status=raw_st, period=None, minute=None, hs=None, as_=None), fx)
            self.assertEqual(snap.status, "abandoned")
            self.assertEqual(snap.status_reason, expected_reason)

        # L4: handoff.families() includes "score" when core status is settled terminal (postponed/canceled/awarded/abandoned)
        for settled in ("postponed", "canceled", "awarded", "abandoned"):
            view = {"status": settled, "score": None, "events": False, "stats": False}
            self.assertIn("score", handoff.families(view), f"settled status={settled} must mark score=core")

    # --- PL-82: L2 unstick finalized scoreless eventless abandoned row ---
    def test_pl82_unstick_rescheduled_abandoned_row_only_when_unplayed(self):
        clock = _FakeClock(_dt(5))
        polls = [
            Snapshot(
                status="abandoned", status_reason="postponed", is_live=False, fetched_at=_dt(5),
            ),
        ]
        adapter = _ScriptedAdapter(polls)
        ing, store, _pub = self._make_ingestor(adapter, clock)
        ing.step()
        st = store.get_state("m_gh417a")
        self.assertEqual(st["status"], "abandoned")
        self.assertEqual(st.get("status_reason"), "postponed")
        self.assertTrue(st.get("live_finalized"))

        # Core moves fixture back to not_started -> stale scoreless eventless abandoned row deleted!
        ing.conn = object()
        adapter._tracked_rows = {
            41701: {"provider_key": "m_gh417a", "status": "not_started", "kickoff_at": _dt(1440), "eligible": True}
        }
        clock.current = _dt(20)
        ing._renew_ingestor_lease()
        states = [store.get_state("m_gh417a")]
        ing._refresh_tracked(clock.current, states)
        self.assertIsNone(store.get_state("m_gh417a"))
        self.assertEqual(states, [])

        # Guard: if an abandoned match ALREADY had a score (e.g. 1-0 before weather abandonment), NEVER delete it!
        polls2 = [
            Snapshot(
                status="abandoned", status_reason="abandoned", home_score=1, away_score=0, is_live=False, fetched_at=_dt(30),
            ),
        ]
        adapter2 = _ScriptedAdapter(polls2)
        ing2, store2, _pub2 = self._make_ingestor(adapter2, clock)
        clock.current = _dt(30)
        ing2.step()
        ing2.conn = object()
        adapter2._tracked_rows = {
            41701: {"provider_key": "m_gh417a", "status": "suspended", "kickoff_at": _dt(0), "eligible": True}
        }
        clock.current = _dt(35)
        ing2._renew_ingestor_lease()
        states2 = [store2.get_state("m_gh417a")]
        ing2._refresh_tracked(_dt(35), states2)
        self.assertIsNotNone(store2.get_state("m_gh417a"))

    # --- Round-2 regression tests (Fable & Astra review findings) ---
    def test_pl82_no_delete_loop_when_kickoff_unchanged_and_older_gen_events_ignored(self):
        clock = _FakeClock(_dt(5))
        adapter = _ScriptedAdapter([
            Snapshot(status="abandoned", status_reason="postponed", is_live=False, fetched_at=_dt(5)),
        ])
        ing, store, _pub = self._make_ingestor(adapter, clock)
        ing.step()
        # Same kickoff_at + core still not_started (core hasn't caught up yet) -> MUST NOT delete (avoids delete/re-seed loop)!
        ing.conn = object()
        adapter._tracked_rows = {
            41701: {"provider_key": "m_gh417a", "status": "not_started", "kickoff_at": _dt(0), "eligible": True}
        }
        clock.current = _dt(10)
        ing._renew_ingestor_lease()
        states = [store.get_state("m_gh417a")]
        ing._refresh_tracked(clock.current, states)
        self.assertIsNotNone(store.get_state("m_gh417a"), "unchanged kickoff must NOT trigger PL-82 delete loop")

        # Older-generation event in store MUST NOT block PL-82 unstick once kickoff actually moves!
        from vega.live.store import EVENTS

        st = store.get_state("m_gh417a")
        st["generation"] = 2
        store.put_state(st)
        store.tables[EVENTS][("m_gh417a", 1)] = {
            "match": "m_gh417a",
            "seq": 1,
            "generation": 1,
            "event_type": "yellow_card",
            "expires_at": int((_dt(0) + timedelta(hours=72)).timestamp()),
        }
        adapter._tracked_rows = {
            41701: {"provider_key": "m_gh417a", "status": "not_started", "kickoff_at": _dt(2880), "eligible": True}
        }
        clock.current = _dt(15)
        ing._renew_ingestor_lease()
        states = [store.get_state("m_gh417a")]
        ing._refresh_tracked(clock.current, states)
        self.assertIsNone(store.get_state("m_gh417a"), "older-generation event must not block rescheduled PL-82 unstick")

    def test_pl79_silent_feed_precedence_stream_eligible_stale_scheduled_and_force_finish(self):
        from types import SimpleNamespace
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter

        clock = _FakeClock(_dt(57))
        polls = [
            Snapshot(status="in_play", period="second_half", minute=57, home_score=1, away_score=1, fetched_at=_dt(57)),
            Snapshot(status="in_play", period=None, minute=57, home_score=1, away_score=1, is_suspended=True, fetched_at=_dt(58)),
            # Stale scheduled frame MUST NOT clear suspended!
            Snapshot(status="scheduled", is_stale=True, fetched_at=_dt(59)),
        ]
        adapter = _ScriptedAdapter(polls)
        ing, store, pub = self._make_ingestor(adapter, clock)
        ing.step()
        clock.current = _dt(58)
        ing.step()
        st = store.get_state("m_gh417a")
        self.assertTrue(st.get("suspended"))
        dummy_pa = SimpleNamespace(_stream_ended=set())
        self.assertFalse(PitchApiLiveAdapter.stream_eligible(dummy_pa, st, clock.current), "suspended match must be excluded from live WS stream_eligible")

        # Stale scheduled poll keeps suspended=True
        clock.current = _dt(59)
        ing.step()
        self.assertTrue(store.get_state("m_gh417a").get("suspended"))

        # Provider suspended while core stays in_play -> silent _refresh_tracked MUST NOT clear provider suspension!
        ing.conn = object()
        adapter._tracked_rows = {
            41701: {"provider_key": "m_gh417a", "status": "in_play", "kickoff_at": _dt(0), "eligible": True}
        }
        clock.current = _dt(65)
        ing._renew_ingestor_lease()
        ing._refresh_tracked(clock.current, [store.get_state("m_gh417a")])
        self.assertTrue(store.get_state("m_gh417a").get("suspended"))

        # Core itself transitions to suspended, then back to in_play -> clears suspended & WS carries fresh_at/updated_at!
        adapter._tracked_rows = {
            41701: {"provider_key": "m_gh417a", "status": "suspended", "kickoff_at": _dt(0), "eligible": True}
        }
        clock.current = _dt(66)
        ing._renew_ingestor_lease()
        ing._refresh_tracked(clock.current, [store.get_state("m_gh417a")])
        adapter._tracked_rows = {
            41701: {"provider_key": "m_gh417a", "status": "in_play", "kickoff_at": _dt(0), "eligible": True}
        }
        clock.current = _dt(67)
        ing._renew_ingestor_lease()
        ing._refresh_tracked(clock.current, [store.get_state("m_gh417a")])
        st = store.get_state("m_gh417a")
        self.assertNotIn("suspended", st)
        last_ws_msg = pub.sent[-1][1][0]
        self.assertIn("updated_at", last_ws_msg)
        self.assertIn("fresh_at", last_ws_msg)

        # _force_finish clears suspended
        st["suspended"] = True
        store.put_state(st)
        clock.current = _dt(240)
        ing._renew_ingestor_lease()
        ing._force_finish(st, clock.current)
        self.assertNotIn("suspended", store.get_state("m_gh417a"))

    def test_pl80_omitted_shootout_pair_preserves_previous_and_rejects_unattributed_kicks(self):
        clock = _FakeClock(_dt(120))
        polls = [
            Snapshot(
                status="in_play", period="penalties", minute=120,
                home_score=1, away_score=1, home_penalty_score=3, away_penalty_score=2,
                fetched_at=_dt(120),
            ),
            # Next poll omits explicit score_penalty_* and has empty events -> MUST keep 3-2, NEVER reset to 0-0!
            Snapshot(
                status="in_play", period="penalties", minute=120,
                home_score=1, away_score=1, events=(), fetched_at=_dt(121),
            ),
            # Poll with unattributed shootout penalty_goal (side=None) -> MUST NOT fabricate partial count!
            Snapshot(
                status="in_play", period="penalties", minute=120,
                home_score=1, away_score=1,
                events=(Event("pk_bad", "penalty_goal", 120, None, period="penalties"),),
                fetched_at=_dt(122),
            ),
        ]
        adapter = _ScriptedAdapter(polls)
        ing, store, _pub = self._make_ingestor(adapter, clock)
        ing.step()
        self.assertEqual((store.get_state("m_gh417a").get("home_penalty_score"), store.get_state("m_gh417a").get("away_penalty_score")), (3, 2))
        clock.current = _dt(121)
        ing.step()
        self.assertEqual((store.get_state("m_gh417a").get("home_penalty_score"), store.get_state("m_gh417a").get("away_penalty_score")), (3, 2))
        clock.current = _dt(122)
        ing.step()
        self.assertEqual((store.get_state("m_gh417a").get("home_penalty_score"), store.get_state("m_gh417a").get("away_penalty_score")), (3, 2))

    def test_pl81_handoff_transfers_awarded_official_score(self):
        class _FakeCur:
            def fetchone(self):
                return ("awarded", 3, 0, "none", "none", 1, 5, None, None)

        class _FakeConn:
            def execute(self, *_args, **_kwargs):
                return _FakeCur()

        view = handoff._read_core_snapshot(_FakeConn(), 41701)
        self.assertEqual(view["status"], "awarded")
        self.assertEqual(view["score"], (3, 0))
        self.assertIn("score", handoff.families(view))


if __name__ == "__main__":
    unittest.main()
