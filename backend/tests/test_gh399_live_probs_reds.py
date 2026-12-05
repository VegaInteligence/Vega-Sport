"""Tests-first suite for GH #399 / VI-208 (LP-01, LP-02):
- LP-01: Live ingestor persists home_red_cards / away_red_cards on StateTable & AppSync WS
         (active red_card events, VAR cancellation decrement, stats fallback only when no
         red_card event exists for that side, None while scheduled).
- LP-02: PitchAPI adapter strips redundant leading 'assist by ' from assist player names.
"""

from datetime import datetime, timedelta, timezone
import unittest

from backend.vega.live.broadcast import MemoryPublisher
from backend.vega.live.ingestor import Ingestor
from backend.vega.live.model import Event, Fixture, LiveAdapter, Snapshot, TeamStats
from backend.vega.live.pitchapi_adapter import normalize_live_snapshot
from backend.vega.live.store import MemoryStore


KICKOFF = datetime(2026, 12, 5, 12, 30, 0, tzinfo=timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class _StubAdapter(LiveAdapter):
    name = "stub"
    provider = "pitchapi"
    explicit_cancellations = True

    def __init__(self, fixture, snapshots):
        self._fixture = fixture
        self._snapshots = list(snapshots)

    def fixtures(self, start, end):
        return [self._fixture]

    def poll(self, fixture):
        return self._snapshots.pop(0) if self._snapshots else Snapshot(status="scheduled")


class _FakeConn:
    """Minimal read-only DB stub for LiveIngestor tests (no real Postgres needed)."""

    def execute(self, sql, params=None):
        class _Cur:
            def fetchall(self_inner):
                return []

            def fetchone(self_inner):
                return None

        return _Cur()


class TestGH399LiveRedCardsAndAssist(unittest.TestCase):
    def _fixture(self):
        return Fixture(
            key="m_2nz4Kg",
            kickoff_at=KICKOFF,
            home="Chelsea FC",
            away="Liverpool FC",
            home_key="t_4R934X",
            away_key="t_0BrMnM",
            match_id=9001,
            home_canon_id=101,
            away_canon_id=102,
            core_source="pitchapi",
            core_status="not_started",
        )

    def test_lp01_red_cards_persisted_broadcast_var_cancelled_and_stats_fallback(self):
        fx = self._fixture()
        t0 = KICKOFF + timedelta(minutes=10)
        t1 = KICKOFF + timedelta(minutes=25)
        t2 = KICKOFF + timedelta(minutes=27)
        t3 = KICKOFF + timedelta(minutes=30)

        snaps = [
            # Tick 1: 1-0, 0 reds, clean start
            Snapshot(
                status="in_play",
                minute=10,
                period="first_half",
                home_score=1,
                away_score=0,
                events=(
                    Event(provider_event_id="g1", event_type="goal", minute=9, period="first_half", side="home", player_name="Caicedo"),
                ),
                stats=(
                    TeamStats(side="home", values={"red_cards": 0}),
                    TeamStats(side="away", values={"red_cards": 0}),
                ),
                fetched_at=t0,
            ),
            # Tick 2: away gets a red card (event) -> away_red_cards=1
            Snapshot(
                status="in_play",
                minute=25,
                period="first_half",
                home_score=1,
                away_score=0,
                events=(
                    Event(provider_event_id="g1", event_type="goal", minute=9, period="first_half", side="home", player_name="Caicedo"),
                    Event(provider_event_id="r1", event_type="red_card", minute=24, period="first_half", side="away", player_name="Araujo"),
                ),
                stats=(
                    TeamStats(side="home", values={"red_cards": 0}),
                    TeamStats(side="away", values={"red_cards": 1}),
                ),
                fetched_at=t1,
            ),
            # Tick 3: VAR cancels r1 while lagging stats STILL report red_cards=1 -> away_red_cards MUST drop to 0!
            Snapshot(
                status="in_play",
                minute=27,
                period="first_half",
                home_score=1,
                away_score=0,
                events=(
                    Event(provider_event_id="g1", event_type="goal", minute=9, period="first_half", side="home", player_name="Caicedo"),
                    Event(provider_event_id="r1", event_type="red_card", minute=24, period="first_half", side="away", player_name="Araujo", is_cancelled=True),
                ),
                stats=(
                    TeamStats(side="home", values={"red_cards": 0}),
                    TeamStats(side="away", values={"red_cards": 1}),
                ),
                fetched_at=t2,
            ),
            # Tick 4: home has NO red_card event at all, but team stats report red_cards=1 -> fallback sets home_red_cards=1
            Snapshot(
                status="in_play",
                minute=30,
                period="first_half",
                home_score=1,
                away_score=0,
                events=(
                    Event(provider_event_id="g1", event_type="goal", minute=9, period="first_half", side="home", player_name="Caicedo"),
                    Event(provider_event_id="r1", event_type="red_card", minute=24, period="first_half", side="away", player_name="Araujo", is_cancelled=True),
                ),
                stats=(
                    TeamStats(side="home", values={"red_cards": 1}),
                    TeamStats(side="away", values={"red_cards": 1}),
                ),
                fetched_at=t3,
            ),
        ]

        store = MemoryStore()
        pub = MemoryPublisher()
        now_box = [t0]
        adapter = _StubAdapter(fx, snaps)
        ingestor = Ingestor(
            _FakeConn(),
            adapter,
            store,
            pub,
            clock=lambda: now_box[0],
            log=lambda _m: None,
        )
        # Seed tracked match state directly in store (as discovery does)
        state = {
            "match": "m_2nz4Kg",
            "revision": 0,
            "generation": 1,
            "status": "scheduled",
            "kickoff_at": _iso(KICKOFF),
            "home_team": "t_4R934X",
            "away_team": "t_0BrMnM",
            "provider": "pitchapi",
            "provider_key": "m_2nz4Kg",
            "core_families": [],
            "next_seq": 1,
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        }
        store.put_state(state)
        ingestor._states_cache["m_2nz4Kg"] = dict(state)

        # Tick 1
        ingestor._apply_snapshot(state, snaps[0], t0)
        s1 = store.get_state("m_2nz4Kg")
        self.assertEqual(s1.get("home_red_cards"), 0)
        self.assertEqual(s1.get("away_red_cards"), 0)
        msg1 = pub.sent[-1][1][0]
        self.assertEqual(msg1["state"].get("home_red_cards"), 0)
        self.assertEqual(msg1["state"].get("away_red_cards"), 0)

        # Tick 2: away red card recorded
        now_box[0] = t1
        ingestor._apply_snapshot(s1, snaps[1], t1)
        s2 = store.get_state("m_2nz4Kg")
        self.assertEqual(s2.get("home_red_cards"), 0)
        self.assertEqual(s2.get("away_red_cards"), 1)
        msg2 = pub.sent[-1][1][0]
        self.assertEqual(msg2["state"].get("away_red_cards"), 1)

        # Tick 3: VAR cancels away red card (stats still lagged at 1 -> MUST be 0!)
        now_box[0] = t2
        ingestor._apply_snapshot(s2, snaps[2], t2)
        s3 = store.get_state("m_2nz4Kg")
        self.assertEqual(s3.get("home_red_cards"), 0)
        self.assertEqual(s3.get("away_red_cards"), 0)
        msg3 = pub.sent[-1][1][0]
        self.assertEqual(msg3["state"].get("away_red_cards"), 0)

        # Tick 4: home has no red_card event -> stats red_cards=1 fallback works; away still 0 (cancelled event wins)
        now_box[0] = t3
        ingestor._apply_snapshot(s3, snaps[3], t3)
        s4 = store.get_state("m_2nz4Kg")
        self.assertEqual(s4.get("home_red_cards"), 1)
        self.assertEqual(s4.get("away_red_cards"), 0)
        msg4 = pub.sent[-1][1][0]
        self.assertEqual(msg4["state"].get("home_red_cards"), 1)
        self.assertEqual(msg4["state"].get("away_red_cards"), 0)

    def test_lp02_pitchapi_assist_prefix_stripped(self):
        fx = self._fixture()
        payload = {
            "match_id": "m_2nz4Kg",
            "status": "started",
            "live": True,
            "stale": False,
            "score_home": 1,
            "score_away": 0,
            "home_team": {"id": "t_4R934X", "name": "Chelsea FC"},
            "away_team": {"id": "t_0BrMnM", "name": "Liverpool FC"},
            "clock": {"minute": 18, "period": "1H"},
            "events": [
                {
                    "type": "goal",
                    "minute": 17,
                    "period": "1H",
                    "team_id": "t_4R934X",
                    "player": {"id": "p_3Q0HgU", "name": "Moisés Caicedo"},
                    "assist": {"id": "p_1hk9Kg", "name": "assist by Pedro Neto"},
                },
                {
                    "type": "goal",
                    "minute": 20,
                    "period": "1H",
                    "team_id": "t_4R934X",
                    "player": {"id": "p_3Q0HgU", "name": "Moisés Caicedo"},
                    "assist": "Assist by Cole Palmer",
                },
            ],
            "stats": [],
            "fetched_at": _iso(KICKOFF + timedelta(minutes=18)),
        }
        snap = normalize_live_snapshot(payload, fx)
        self.assertEqual(len(snap.events), 2)
        self.assertEqual(snap.events[0].related_player_name, "Pedro Neto")
        self.assertEqual(snap.events[1].related_player_name, "Cole Palmer")

    def test_lp01_durable_disappearance_var_overturn_partial_events_and_shootout_exclusion(self):
        """Production PitchAPI path (explicit_cancellations=False):
        - Disappearance soft-removal drops home_red_cards 1 -> 0 AND keeps it 0 on subsequent frames
          even when stats.red_cards stays lagged at 1.
        - Partial events (1 red event while stats=2, zero retractions) keeps 2 (no 2 -> 1 drop).
        - Shootout red card in period='penalties' is subtracted from whole-match stats.red_cards.
        """
        class _DurableAdapter(_StubAdapter):
            explicit_cancellations = False

        fx = self._fixture()
        t0 = KICKOFF + timedelta(minutes=20)
        t1 = KICKOFF + timedelta(minutes=22)
        t2 = KICKOFF + timedelta(minutes=24)
        t3 = KICKOFF + timedelta(minutes=26)
        t4 = KICKOFF + timedelta(minutes=60)
        t5 = KICKOFF + timedelta(minutes=120)

        snaps = [
            Snapshot(
                status="in_play", minute=20, period="first_half", home_score=0, away_score=0,
                events=(
                    Event(provider_event_id="r_h1", event_type="red_card", minute=19, period="first_half", side="home", player_name="James"),
                    Event(provider_event_id="y_a1", event_type="yellow_card", minute=15, period="first_half", side="away", player_name="Araujo"),
                ),
                stats=(TeamStats(side="home", values={"red_cards": 1}), TeamStats(side="away", values={"red_cards": 0})),
                fetched_at=t0,
            ),
            Snapshot(
                status="in_play", minute=22, period="first_half", home_score=0, away_score=0,
                events=(Event(provider_event_id="y_a1", event_type="yellow_card", minute=15, period="first_half", side="away", player_name="Araujo"),),
                stats=(), fetched_at=t1,
            ),
            Snapshot(
                status="in_play", minute=24, period="first_half", home_score=0, away_score=0,
                events=(Event(provider_event_id="y_a1", event_type="yellow_card", minute=15, period="first_half", side="away", player_name="Araujo"),),
                stats=(), fetched_at=t2,
            ),
            Snapshot(
                status="in_play", minute=26, period="first_half", home_score=0, away_score=0,
                events=(Event(provider_event_id="y_a1", event_type="yellow_card", minute=15, period="first_half", side="away", player_name="Araujo"),),
                stats=(), fetched_at=t3,
            ),
            Snapshot(
                status="in_play", minute=60, period="second_half", home_score=0, away_score=0,
                events=(
                    Event(provider_event_id="y_a1", event_type="yellow_card", minute=15, period="first_half", side="away", player_name="Araujo"),
                    Event(provider_event_id="r_a1", event_type="red_card", minute=55, period="second_half", side="away", player_name="Van Dijk"),
                ),
                stats=(TeamStats(side="away", values={"red_cards": 2}),),
                fetched_at=t4,
            ),
            Snapshot(
                status="in_play", minute=120, period="penalties", home_score=0, away_score=0,
                events=(
                    Event(provider_event_id="y_a1", event_type="yellow_card", minute=15, period="first_half", side="away", player_name="Araujo"),
                    Event(provider_event_id="r_a1", event_type="red_card", minute=55, period="second_half", side="away", player_name="Van Dijk"),
                    Event(provider_event_id="r_pen", event_type="red_card", minute=120, period="penalties", side="away", player_name="Alisson"),
                ),
                stats=(TeamStats(side="away", values={"red_cards": 3}),),
                fetched_at=t5,
            ),
        ]

        store = MemoryStore()
        pub = MemoryPublisher()
        ingestor = Ingestor(_FakeConn(), _DurableAdapter(fx, snaps), store, pub, clock=lambda: t0, log=lambda _m: None)
        state = {
            "match": "m_2nz4Kg", "revision": 0, "generation": 1, "status": "scheduled",
            "kickoff_at": _iso(KICKOFF), "home_team": "t_4R934X", "away_team": "t_0BrMnM",
            "provider": "pitchapi", "provider_key": "m_2nz4Kg", "core_families": [],
            "next_seq": 1, "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        }
        store.put_state(state)
        ingestor._states_cache["m_2nz4Kg"] = dict(state)

        for idx, (snap, ts) in enumerate(zip(snaps, [t0, t1, t2, t3, t4, t5]), start=1):
            cur = store.get_state("m_2nz4Kg")
            ingestor._apply_snapshot(cur, snap, ts)
            st = store.get_state("m_2nz4Kg")
            if idx == 1:
                self.assertEqual(st.get("home_red_cards"), 1)
            elif idx in (3, 4):
                self.assertEqual(st.get("home_red_cards"), 0, f"frame {idx} must stay 0 after durable VAR soft-removal")
            elif idx == 5:
                self.assertEqual(st.get("away_red_cards"), 2, "partial event list must not downgrade stats red_cards 2 -> 1")
            elif idx == 6:
                self.assertEqual(st.get("away_red_cards"), 2, "shootout red card must not inflate regulation/ET red count")

    def test_lp02_prefix_only_assist_and_non_assist_string_rejected(self):
        from backend.vega.live.pitchapi_adapter import _extract_player_ref
        self.assertEqual(_extract_player_ref("assist by  ", strip_assist_prefix=True), (None, None))
        self.assertEqual(_extract_player_ref({"id": "p_1", "name": "assist by "}, strip_assist_prefix=True), ("p_1", None))
        self.assertEqual(_extract_player_ref("Pedro Neto", strip_assist_prefix=False), (None, None))


if __name__ == "__main__":
    unittest.main()
