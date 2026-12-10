"""End-to-end & contract tests for PitchAPI Live Data integration (GH #348 / VI-191, PL-01..PL-30).

Failure modes documented FIRST in backend/vega/live/FAILURE_MODES.md.
Run with:
  VEGA_V2_LIVE_TEST_DSN="postgresql://..." PYTHONPATH=backend:backend/tests \\
    python3 -m unittest backend/tests/test_live_pitchapi_e2e.py
"""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import unittest
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from template_base import fresh  # noqa: E402

DSN = os.environ.get("VEGA_V2_LIVE_TEST_DSN")
NODE = shutil.which("node")
KICKOFF = datetime(2026, 12, 5, 19, 0, tzinfo=timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _snap_payload(
    match_id="m_live01",
    *,
    status="started",
    live=True,
    stale=False,
    score_home=0,
    score_away=0,
    home_id="t_lyon01",
    away_id="t_psg001",
    clock=None,
    events=None,
    stats=None,
    lineups=None,
    fetched_at=None,
    age_seconds=1,
):
    body = {
        "match_id": match_id,
        "status": status,
        "live": live,
        "stale": stale,
        "score_home": score_home,
        "score_away": score_away,
        "home_team": {"id": home_id, "name": "Olympique Lyonnais"} if home_id is not None else {"name": "Olympique Lyonnais"},
        "away_team": {"id": away_id, "name": "Paris Saint-Germain"} if away_id is not None else {"name": "Paris Saint-Germain"},
        "events": events if events is not None else [],
        "stats": stats if stats is not None else [],
        "fetched_at": _iso(fetched_at) if isinstance(fetched_at, datetime) else fetched_at,
        "age_seconds": age_seconds,
    }
    if clock is not None:
        body["clock"] = clock
    if lineups is not None:
        body["lineups"] = lineups
    return body


def _run_live_mjs(state, events, stats, *, path="/live/matches/m_live01", now_ms=None, config=None, race_states=None):
    """Run the real backend/api/src/live.mjs handler in Node against supplied DynamoDB rows."""
    script = r"""
import { createLiveHandler } from "./backend/api/src/live.mjs";
const input = JSON.parse(process.env.LIVE_INPUT);
let idx = 0;
const read = {
  state: async (id) => {
    if (input.race_states) {
      const s = input.race_states[Math.min(idx, input.race_states.length - 1)];
      idx++;
      return s;
    }
    return input.state && input.state.match === id ? input.state : null;
  },
  events: async (id) => (input.events || []).filter((e) => e.match === id),
  stats: async (id) => (input.stats || []).filter((s) => s.match === id),
};
const handle = createLiveHandler(read, {
  clock: () => input.now_ms,
  config: input.config || {},
  retryDelayMs: 1,
});
const res = await handle(new Request("https://api.test" + input.path));
const text = await res.text();
process.stdout.write(JSON.stringify({
  status: res.status,
  headers: Object.fromEntries(res.headers.entries()),
  text,
}));
"""
    payload = {
        "state": state,
        "events": events,
        "stats": stats,
        "path": path,
        "now_ms": now_ms or int((KICKOFF + timedelta(minutes=60)).timestamp() * 1000),
        "config": config or {},
        "race_states": race_states,
    }
    proc = subprocess.run(
        [NODE, "--input-type=module", "-e", script],
        cwd=REPO,
        env={**os.environ, "LIVE_INPUT": json.dumps(payload)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


class PitchApiLivePureContractTest(unittest.TestCase):
    """Pure contract tests (no PG required) covering PL-05, PL-09..PL-23, PL-28, PL-29."""

    def test_PL19_pitchclient_live_endpoint_quota_headers_and_explicit_errors(self):
        from vega.pitchapi import PitchClient, PitchError

        # 1. /matches/m_XXXXXX/live is accepted and parses X-Quota-* on 200.
        def ok_transport(req, timeout):
            return (
                200,
                {"X-Quota-Limit": "15000", "X-Quota-Remaining": "4200", "X-Quota-Reset": "3600"},
                json.dumps({"data": _snap_payload("m_2fkSwK")}).encode(),
            )

        client = PitchClient("pk_test_123456", interval=0, retries=0, transport=ok_transport)
        res = client.fetch("/matches/m_2fkSwK/live")
        self.assertEqual(res.data["match_id"], "m_2fkSwK")
        self.assertEqual(res.quota, {"limit": 15000, "remaining": 4200, "reset_seconds": 3600})

        # 2. 503 LIVE_UNAVAILABLE is NOT masked by generic HTTP_SERVER_ERROR.
        attempts = []

        def live_unavail(req, timeout):
            return (
                503,
                {"Retry-After": "12"},
                json.dumps({"error": {"code": "LIVE_UNAVAILABLE", "message": "upstream down"}}).encode(),
            )

        c503 = PitchClient("pk_test_123456", interval=0, retries=0, transport=live_unavail, on_attempt=attempts.append)
        with self.assertRaises(PitchError) as err:
            c503.fetch("/matches/m_2fkSwK/live")
        self.assertEqual((err.exception.code, err.exception.status), ("LIVE_UNAVAILABLE", 503))
        self.assertEqual(err.exception.retry_after, 12.0)
        self.assertEqual(attempts[-1]["error_code"], "LIVE_UNAVAILABLE")

        # 3. 429 DAILY_QUOTA_EXCEEDED NEVER retries in-process and keeps uncapped Retry-After + X-Quota-*.
        calls = [0]

        def daily_exceeded(req, timeout):
            calls[0] += 1
            return (
                429,
                {"Retry-After": "18000", "X-Quota-Limit": "15000", "X-Quota-Remaining": "0", "X-Quota-Reset": "18000"},
                json.dumps({"error": {"code": "DAILY_QUOTA_EXCEEDED", "message": "daily cap"}}).encode(),
            )

        waits = []
        c429 = PitchClient("pk_test_123456", interval=0, retries=3, transport=daily_exceeded, sleep=waits.append)
        with self.assertRaises(PitchError) as err:
            c429.fetch("/matches/m_2fkSwK/live")
        self.assertEqual(calls[0], 1, "DAILY_QUOTA_EXCEEDED must never retry in-process")
        self.assertEqual(waits, [])
        self.assertEqual((err.exception.code, err.exception.status), ("DAILY_QUOTA_EXCEEDED", 429))
        self.assertEqual(err.exception.retry_after, 18000.0)
        self.assertEqual(err.exception.quota["remaining"], 0)
        self.assertEqual(err.exception.quota["reset_seconds"], 18000)

        # 4. 403 SUBSCRIPTION_SUSPENDED is explicit (not HTTP_ACCESS_DENIED, not PROVIDER_ERROR).
        def suspended(req, timeout):
            return 403, {}, json.dumps({"error": {"code": "SUBSCRIPTION_SUSPENDED", "message": "billing"}}).encode()

        c403 = PitchClient("pk_test_123456", interval=0, retries=0, transport=suspended)
        with self.assertRaises(PitchError) as err:
            c403.fetch("/matches/m_2fkSwK/live")
        self.assertEqual((err.exception.code, err.exception.status), ("SUBSCRIPTION_SUSPENDED", 403))

        # 5. Unknown 403 preserves HTTP_ACCESS_DENIED and /players 403 PLAN_UPGRADE_REQUIRED stays unavailable.
        c_unk = PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (403, {}, b'{"message":"Forbidden"}'))
        with self.assertRaises(PitchError) as err:
            c_unk.fetch("/matches/m_2fkSwK/live")
        self.assertEqual(err.exception.code, "HTTP_ACCESS_DENIED")

        c_pl = PitchClient(
            "pk_test_123456",
            interval=0,
            retries=0,
            transport=lambda *_: (403, {}, b'{"error":{"code":"PLAN_UPGRADE_REQUIRED"}}'),
        )
        self.assertEqual(c_pl.fetch("/players/p_aaaaaa").coverage, "unavailable")

    def test_PL05_PL09_PL10_PL11_PL12_PL13_normalizer_edge_cases(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import normalize_live_snapshot

        fix = Fixture(
            key="m_2fkSwK",
            kickoff_at=KICKOFF,
            home="Olympique Lyonnais",
            away="Paris Saint-Germain",
            home_key="t_lyon01",
            away_key="t_psg001",
            home_canon_id=1,
            away_canon_id=2,
        )
        resolver = lambda key: {"t_lyon01": 1, "t_psg001": 2}.get(key)

        # PL-05: verbatim PitchAPI published example (2-1 with 1 goal, null optional $refs, unknown event type, absent clock).
        raw = {
            "match_id": "m_2fkSwK",
            "status": "started",
            "live": True,
            "stale": False,
            "score_home": 2,
            "score_away": 1,
            "home_team": {"id": "t_lyon01", "name": "Olympique Lyonnais"},
            "away_team": {"id": "t_psg001", "name": "Paris Saint-Germain"},
            "events": [
                {
                    "type": "goal",
                    "minute": 23,
                    "added": None,
                    "team_id": "t_lyon01",
                    "player": {"player_id": "p_aaaaa1", "name": "A. Striker", "rating": 8.7},
                    "assist": None,
                    "player_in": None,
                    "player_out": None,
                    "score_home": 1,
                    "score_away": 0,
                },
                {
                    "type": "substitution",
                    "minute": 61,
                    "team_id": "t_psg001",
                    "player": None,
                    "assist": None,
                    "player_in": {"player_id": "p_subin1", "name": "Sub In"},
                    "player_out": None,  # outgoing player absent/null -> degrades cleanly
                },
                {
                    "type": "unknown_future_event",
                    "minute": 64,
                    "team_id": "t_lyon01",
                },
            ],
            "stats": [
                {"key": "BallPossesion", "home": "56%", "away": "44%", "format": "integer"},
                {"key": "total_shots", "home": "12", "away": "bad_value", "format": "integer"},
                {"key": "ShotsOnTarget", "home": 5, "away": 3, "format": "integer"},
                {"key": "corners", "home": "6", "away": "4", "format": "integer"},
                {"key": "fouls", "home": "9", "away": "11", "format": "integer"},
                {"key": "player_rating", "home": "8.4", "away": "7.1"},
            ],
            "fetched_at": "2026-12-05T20:15:00Z",
            "age_seconds": 3,
        }
        snap = normalize_live_snapshot(raw, fix, team_resolver=resolver)
        self.assertEqual((snap.status, snap.home_score, snap.away_score, snap.is_live, snap.is_stale), ("in_play", 2, 1, True, False))
        self.assertEqual(len(snap.events), 2, "unknown event skipped while valid events survive")
        self.assertEqual(snap.events[1].event_type, "substitution")
        self.assertEqual((snap.events[1].player_key, snap.events[1].related_player_key), ("p_subin1", None))
        by_side = {s.side: s.values for s in snap.stats}
        # Bad stat value on away total_shots skipped while home total_shots & all other valid stats survive; rating ignored!
        self.assertEqual(by_side["home"], {"possession_pct": 56, "total_shots": 12, "shots_on_target": 5, "corners": 6, "fouls": 9})
        self.assertEqual(by_side["away"], {"possession_pct": 44, "shots_on_target": 3, "corners": 4, "fouls": 11})

        # PL-09: penalty scored ("in off the post" with non-null running score) vs missed penalty.
        pen_raw = _snap_payload(
            "m_2fkSwK",
            score_home=1,
            score_away=0,
            clock={"period": "2H", "minute": 70, "added": 0},
            events=[
                {
                    "type": "penalty",
                    "minute": 55,
                    "team_id": "t_lyon01",
                    "player": {"player_id": "p_aaaaa1", "name": "A. Striker"},
                    "detail": "Scored in off the post",
                    "score_home": 1,
                    "score_away": 0,
                },
                {
                    "type": "penalty",
                    "minute": 68,
                    "team_id": "t_psg001",
                    "player": {"player_id": "p_bbbbb1", "name": "B. Miss"},
                    "detail": "Penalty saved by keeper",
                    "score_home": None,
                    "score_away": None,
                },
            ],
            fetched_at=KICKOFF + timedelta(minutes=70),
        )
        pen_snap = normalize_live_snapshot(pen_raw, fix, team_resolver=resolver)
        self.assertEqual([e.event_type for e in pen_snap.events], ["penalty_goal", "missed_penalty"])

        # PL-10: own_goal polarity (Tier 1 lineups, Tier 2 single without lineups, two ambiguous without lineups).
        og_lineup = _snap_payload(
            "m_2fkSwK",
            score_home=0,
            score_away=1,
            events=[{"type": "own_goal", "minute": 30, "team_id": "t_lyon01", "player": {"player_id": "p_def001", "name": "Home Def"}}],
            lineups={
                "home": {"starters": [{"player_id": "p_def001", "name": "Home Def"}], "subs": []},
                "away": {"starters": [{"player_id": "p_away01", "name": "Away Fwd"}], "subs": []},
            },
            fetched_at=KICKOFF + timedelta(minutes=30),
        )
        self.assertEqual(normalize_live_snapshot(og_lineup, fix, team_resolver=resolver).events[0].side, "away")

        og_tier2 = _snap_payload(
            "m_2fkSwK",
            score_home=0,
            score_away=1,
            events=[{"type": "own_goal", "minute": 30, "team_id": "t_lyon01", "player": {"player_id": "p_def001", "name": "Home Def"}}],
            fetched_at=KICKOFF + timedelta(minutes=30),
        )
        self.assertEqual(normalize_live_snapshot(og_tier2, fix, team_resolver=resolver).events[0].side, "away")

        og_ambig = _snap_payload(
            "m_2fkSwK",
            score_home=1,
            score_away=1,
            events=[
                {"type": "own_goal", "minute": 20, "team_id": "t_lyon01", "player": {"player_id": "p_x1", "name": "X1"}},
                {"type": "own_goal", "minute": 40, "team_id": "t_psg001", "player": {"player_id": "p_x2", "name": "X2"}},
            ],
            fetched_at=KICKOFF + timedelta(minutes=40),
        )
        # Ambiguous multi-OG preserves provider team_id sides without guessing.
        self.assertEqual([e.side for e in normalize_live_snapshot(og_ambig, fix, team_resolver=resolver).events], ["home", "away"])

        # PL-11: ET_HT -> half_time/extra_time; 118' goal keeps extra_time when clock enters PEN.
        et_ht = _snap_payload(
            "m_2fkSwK",
            status="started",
            score_home=2,
            score_away=2,
            clock={"period": "ET_HT", "minute": 105, "added": 0},
            fetched_at=KICKOFF + timedelta(minutes=115),
        )
        et_ht_snap = normalize_live_snapshot(et_ht, fix, team_resolver=resolver)
        self.assertEqual((et_ht_snap.status, et_ht_snap.period), ("half_time", "extra_time"))

        pen_clock = _snap_payload(
            "m_2fkSwK",
            status="started",
            score_home=2,
            score_away=2,
            clock={"period": "PEN", "minute": 120, "added": 0},
            events=[
                {"type": "goal", "minute": 118, "team_id": "t_lyon01", "player": {"player_id": "p_aaaaa1", "name": "A. Striker"}},
                {"type": "penalty", "minute": 120, "team_id": "t_psg001", "detail": "Penalty shootout scored", "score_home": 0, "score_away": 1},
            ],
            fetched_at=KICKOFF + timedelta(minutes=130),
        )
        pen_clock_snap = normalize_live_snapshot(pen_clock, fix, team_resolver=resolver)
        self.assertEqual(pen_clock_snap.period, "penalties")
        self.assertEqual(pen_clock_snap.events[0].period, "extra_time", "118' goal must never flip to penalties when clock enters PEN")
        self.assertEqual(pen_clock_snap.events[1].period, "penalties")

        # PL-12: second_yellow + red_card dedup ONLY with identifiable player; two anonymous red cards NOT merged.
        cards_raw = _snap_payload(
            "m_2fkSwK",
            status="started",
            clock={"period": "2H", "minute": 80, "added": 0},
            events=[
                {"type": "second_yellow", "minute": 75, "team_id": "t_psg001", "player": {"player_id": "p_bad001", "name": "Bad Actor"}},
                {"type": "red_card", "minute": 75, "team_id": "t_psg001", "player": {"player_id": "p_bad001", "name": "Bad Actor"}},
                {"type": "red_card", "minute": 78, "team_id": "t_lyon01", "player": None},
                {"type": "red_card", "minute": 79, "team_id": "t_lyon01", "player": None},
            ],
            fetched_at=KICKOFF + timedelta(minutes=80),
        )
        cards_snap = normalize_live_snapshot(cards_raw, fix, team_resolver=resolver)
        self.assertEqual(len(cards_snap.events), 3, "identifiable pair deduplicated (1) + 2 anonymous red cards preserved (2)")
        self.assertEqual([e.event_type for e in cards_snap.events], ["red_card", "red_card", "red_card"])

    def test_PL15_appsync_failed_array_and_oversized_guard(self):
        from vega.live.broadcast import AppSyncPublisher
        from botocore.credentials import Credentials

        class Session:
            def get_credentials(self):
                return Credentials("AKID", "SECRET", "TOKEN")

        class JsonResp:
            def __init__(self, status, body):
                self.status = status
                self._body = body

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        # HTTP 200 with non-empty failed[] MUST raise RuntimeError.
        pub_fail = AppSyncPublisher(
            "abc.appsync-api.us-east-2.amazonaws.com",
            "us-east-2",
            session=Session(),
            opener=lambda req, timeout: JsonResp(200, b'{"failed":[{"index":0,"errorMessage":"denied"}]}'),
        )
        with self.assertRaises(RuntimeError):
            pub_fail.publish("m_live01", [{"match": "m_live01", "revision": 1}])

        # Oversized >200KB revision must be logged & skipped (zero HTTP calls).
        sent, logs = [], []
        pub_big = AppSyncPublisher(
            "abc.appsync-api.us-east-2.amazonaws.com",
            "us-east-2",
            session=Session(),
            opener=lambda req, timeout: sent.append(req) or JsonResp(200, b'{"failed":[]}'),
            log=logs.append,
        )
        pub_big.publish("m_live01", [{"match": "m_live01", "revision": 1, "blob": "x" * (205 * 1024)}])
        self.assertEqual(sent, [])
        self.assertTrue(any("outcome=broadcast_oversized" in line for line in logs), logs)

    def test_PL16_PL17_fenced_store_staging_and_owner_before_db(self):
        import boto3
        from botocore.stub import Stubber
        from vega.live import ingestor as ing_mod
        from vega.live.store import INGESTOR, DynamoStore, LeaseLostError, MemoryStore

        # 1. Duplicate (match, seq) rejected before touching DynamoDB.
        mem = MemoryStore()
        mem.lease(INGESTOR, "owner-1", 1000, 100)
        mem.put_state({"match": "m_dup001", "revision": 0, "lease_owner": "owner-1", "expires_at": 2000})
        with self.assertRaises(ValueError):
            mem.write_round(
                {"match": "m_dup001", "revision": 1, "lease_owner": "owner-1", "expires_at": 2000},
                [{"match": "m_dup001", "seq": 1}, {"match": "m_dup001", "seq": 1}],
                [],
                owner="owner-1",
                prev_revision=0,
                now=100,
            )

        # 2. >95-event cold start uses staged transactions (staging=True -> staging=False) never exceeding 100 tx actions.
        tx_sizes = []
        orig_write = mem.write_round
        big_events = [
            {"match": "m_dup001", "seq": i, "revision": 1, "event_type": "yellow_card", "expires_at": 2000}
            for i in range(1, 105)
        ]
        # Test DynamoStore with stubber verifying <=100 items per TransactWriteItems + ConditionCheck on INGESTOR.
        client = boto3.client("dynamodb", region_name="us-east-2", aws_access_key_id="x", aws_secret_access_key="y")
        dstore = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=client)
        recorded_tx = []

        def fake_tx(**kwargs):
            items = kwargs["TransactItems"]
            self.assertLessEqual(len(items), 100)
            self.assertIn("ConditionCheck", items[0])
            self.assertEqual(items[0]["ConditionCheck"]["Key"], {"match": {"S": INGESTOR}})
            recorded_tx.append(items)
            return {}

        client.transact_write_items = fake_tx
        dstore.write_round(
            {"match": "m_dup001", "revision": 1, "lease_owner": "owner-1", "expires_at": 2000},
            big_events,
            [{"match": "m_dup001", "team_id": "t_1", "revision": 1, "expires_at": 2000}],
            owner="owner-1",
            prev_revision=0,
            now=100,
        )
        self.assertGreaterEqual(len(recorded_tx), 2, "104 events + 1 stat + ConditionCheck + State must stage cleanly")
        # First tx marks staging=True, final tx clears staging=False!
        self.assertEqual(recorded_tx[0][-1]["Put"]["Item"]["staging"], {"BOOL": True})
        self.assertEqual(recorded_tx[-1][-1]["Put"]["Item"]["staging"], {"BOOL": False})

        # 3. Fenced write_round raises LeaseLostError when another owner holds INGESTOR lease.
        mem.lease(INGESTOR, "owner-2", 2000, 1001)
        with self.assertRaises(LeaseLostError):
            mem.write_round(
                {"match": "m_dup001", "revision": 1, "lease_owner": "owner-1", "expires_at": 2000},
                [],
                [],
                owner="owner-1",
                prev_revision=0,
                now=1005,
            )

        # 4. PL-17: main() acquires lease#ingestor BEFORE connecting to PostgreSQL (0 RDS connections on duplicate).
        db_connects = [0]
        fake_store = MemoryStore()
        fake_store.lease(INGESTOR, "already-running", int(time.time()) + 600, int(time.time()))

        rc = ing_mod.main(
            ["--once"],
            env={
                "V2_LIVE_PROVIDER": "pitchapi",
                "V2_DATABASE_URL": "postgresql://fake",
                "V2_LIVE_STATE_TABLE": "s",
                "V2_LIVE_EVENTS_TABLE": "e",
                "V2_LIVE_STATS_TABLE": "t",
                "V2_LIVE_EVENTS_HTTP": "abc.appsync-api.us-east-2.amazonaws.com",
                "PITCHAPI_API_KEY": "pk_test_123456",
            },
            store_factory=lambda *_: fake_store,
            connect_fn=lambda *a, **kw: db_connects.__setitem__(0, db_connects[0] + 1),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(db_connects[0], 0, "duplicate ingestor must exit 0 before opening any RDS connection")

        # 5. PL-16 Node live.mjs check: persistent race returns HTTP 503 no-store Retry-After: 1 (NEVER partial 200).
        if NODE:
            st = {"match": "m_live01", "revision": 5, "status": "in_play", "kickoff_at": _iso(KICKOFF), "expires_at": int((KICKOFF + timedelta(hours=4)).timestamp())}
            ev = [{"match": "m_live01", "seq": 1, "revision": 6, "event_type": "goal", "minute": 10, "expires_at": 0}]
            res = _run_live_mjs(st, ev, [], race_states=[st, st, st, st], config={"exposure": "public", "provider": "pitchapi"})
            self.assertEqual(res["status"], 503)
            self.assertEqual(res["headers"]["cache-control"], "no-store")
            self.assertEqual(res["headers"]["retry-after"], "1")

    def test_PL18_PL20_PL21_PL22_adapter_quota_rpm_503_429_401_403(self):
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import AuthFailedError, PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchClient

        now = {"t": datetime(2026, 12, 5, 19, 0, 0, tzinfo=timezone.utc)}

        def make_fix(idx):
            return Fixture(
                key=f"m_{idx:06d}",
                kickoff_at=now["t"],
                home=f"Home {idx}",
                away=f"Away {idx}",
                home_key="t_lyon01",
                away_key="t_psg001",
                home_canon_id=1,
                away_canon_id=2,
            )

        # PL-18: Durable Free-tier UTC-day counter across restarts + X-Quota-Remaining reserve pause.
        store = MemoryStore()
        calls = [0]

        def ok_no_headers(req, timeout):
            calls[0] += 1
            mid = req.full_url.split("/matches/")[1].split("/")[0]
            return 200, {}, json.dumps({"data": _snap_payload(mid, fetched_at=now["t"])}).encode()

        c1 = PitchClient("pk_test_123456", interval=0, retries=0, transport=ok_no_headers)
        a1 = PitchApiLiveAdapter(client=c1, store=store, clock=lambda: now["t"], daily_budget=2, quota_reserve=3000, max_rpm=50)
        a1._resolve_team = lambda k: {"t_lyon01": 1, "t_psg001": 2}.get(k)
        self.assertIsNotNone(a1.poll(make_fix(1)))
        self.assertIsNotNone(a1.poll(make_fix(2)))
        # Simulate restart with fresh adapter instance sharing the same DynamoDB store!
        c2 = PitchClient("pk_test_123456", interval=0, retries=0, transport=ok_no_headers)
        a2 = PitchApiLiveAdapter(client=c2, store=store, clock=lambda: now["t"], daily_budget=2, quota_reserve=3000, max_rpm=50)
        a2._resolve_team = lambda k: {"t_lyon01": 1, "t_psg001": 2}.get(k)
        self.assertIsNone(a2.poll(make_fix(3)), "durable UTC-day budget must persist across restarts")
        self.assertEqual(calls[0], 2)

        # X-Quota-Remaining <= reserve pauses until now + X-Quota-Reset (relative seconds crossing UTC midnight!).
        store2 = MemoryStore()
        now["t"] = datetime(2026, 12, 5, 23, 55, 0, tzinfo=timezone.utc)
        q_calls = [0]

        def low_quota(req, timeout):
            q_calls[0] += 1
            mid = req.full_url.split("/matches/")[1].split("/")[0]
            return (
                200,
                {"X-Quota-Limit": "15000", "X-Quota-Remaining": "2500", "X-Quota-Reset": "600"},
                json.dumps({"data": _snap_payload(mid, fetched_at=now["t"])}).encode(),
            )

        a_q = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=low_quota),
            store=store2,
            clock=lambda: now["t"],
            daily_budget=4000,
            quota_reserve=3000,
        )
        a_q._resolve_team = lambda k: {"t_lyon01": 1, "t_psg001": 2}.get(k)
        self.assertIsNotNone(a_q.poll(make_fix(1)))
        self.assertIsNone(a_q.poll(make_fix(2)), "remaining <= reserve must pause immediately")
        self.assertEqual(q_calls[0], 1)
        # Advance 11 minutes (past 600s reset, into next UTC day): resumes!
        now["t"] += timedelta(minutes=11)
        self.assertIsNotNone(a_q.poll(make_fix(2)))
        self.assertEqual(q_calls[0], 2)

        # PL-20: 503 LIVE_UNAVAILABLE storm across 30 matches at T-5m never trips global breaker; resets at kickoff!
        now["t"] = datetime(2026, 12, 5, 18, 55, 0, tzinfo=timezone.utc)
        kick = datetime(2026, 12, 5, 19, 0, 0, tzinfo=timezone.utc)

        def storm_transport(req, timeout):
            mid = req.full_url.split("/matches/")[1].split("/")[0]
            if mid.startswith("m_1"):
                return 200, {}, json.dumps({"data": _snap_payload(mid, fetched_at=now["t"])}).encode()
            return 503, {}, b'{"error":{"code":"LIVE_UNAVAILABLE"}}'

        a_503 = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=storm_transport),
            store=MemoryStore(),
            clock=lambda: now["t"],
            daily_budget=0,
            max_rpm=500,
        )
        a_503._resolve_team = lambda k: {"t_lyon01": 1, "t_psg001": 2}.get(k)
        for i in range(1, 31):
            f = Fixture(key=f"m_0000{i:02d}", kickoff_at=kick, home="H", away="A", home_key="t_lyon01", away_key="t_psg001", home_canon_id=1, away_canon_id=2)
            self.assertIsNone(a_503.poll(f))
        # Active in_play matches unaffected (global error breaker stayed closed!).
        active = Fixture(key="m_100001", kickoff_at=kick - timedelta(minutes=20), home="H", away="A", home_key="t_lyon01", away_key="t_psg001", home_canon_id=1, away_canon_id=2)
        self.assertIsNotNone(a_503.poll(active))
        # Backoff on m_000001 resets immediately at kickoff!
        st_pre = {"match": "m_000001", "provider_match": "m_000001", "status": "scheduled", "kickoff_at": _iso(kick), "last_polled_at": _iso(now["t"])}
        now["t"] = kick
        self.assertTrue(a_503.poll_due(st_pre, now["t"]))

        # PL-21: 429 RATE_LIMIT_EXCEEDED embargo + restart-safe 10s per-match floor + 4-worker pool.
        now["t"] = datetime(2026, 12, 5, 19, 20, 0, tzinfo=timezone.utc)
        st_recent = {"match": "m_000001", "provider_match": "m_000001", "status": "in_play", "kickoff_at": _iso(kick), "last_polled_at": _iso(now["t"] - timedelta(seconds=5)), "detail_viewed_at": now["t"].timestamp()}
        a_floor = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=ok_no_headers),
            store=MemoryStore(),
            clock=lambda: now["t"],
            daily_budget=0,
            max_rpm=50,
            poll_interval=10,
        )
        self.assertFalse(a_floor.poll_due(st_recent, now["t"]), "restart-safe 10s per-match floor must block <10s poll")
        self.assertTrue(a_floor.poll_due(st_recent, now["t"] + timedelta(seconds=6)))

        c_429 = PitchClient(
            "pk_test_123456",
            interval=0,
            retries=0,
            transport=lambda *_: (429, {"Retry-After": "20"}, b'{"error":{"code":"RATE_LIMIT_EXCEEDED"}}'),
        )
        a_429 = PitchApiLiveAdapter(client=c_429, store=MemoryStore(), clock=lambda: now["t"], daily_budget=0, max_rpm=50)
        self.assertIsNone(a_429.poll(make_fix(1)))
        self.assertGreaterEqual(a_429._embargo_until, now["t"] + timedelta(seconds=20))

        # PL-21 concurrent 4-worker HTTP pool + max_rpm rolling bucket on 40 matches (deterministic concurrency barrier, no flaky wall-clock threshold).
        import threading

        concurrent_calls = []
        inflight = {"cur": 0, "max": 0}
        inflight_lock = threading.Lock()
        first_wave_barrier = threading.Barrier(4, timeout=3.0)

        def concurrent_transport(req, timeout):
            mid = req.full_url.split("/matches/")[1].split("/")[0]
            with inflight_lock:
                inflight["cur"] += 1
                inflight["max"] = max(inflight["max"], inflight["cur"])
                idx_call = len(concurrent_calls)
            if idx_call < 4:
                try:
                    first_wave_barrier.wait()
                except threading.BrokenBarrierError:
                    pass
            try:
                with inflight_lock:
                    concurrent_calls.append(mid)
                return 200, {}, json.dumps({"data": _snap_payload(mid, fetched_at=now["t"])}).encode()
            finally:
                with inflight_lock:
                    inflight["cur"] -= 1

        a_pool = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=concurrent_transport, pool_maxsize=8),
            store=MemoryStore(),
            clock=lambda: now["t"],
            daily_budget=0,
            max_rpm=12,
            max_workers=4,
        )
        a_pool._resolve_team = lambda k: {"t_lyon01": 1, "t_psg001": 2}.get(k)
        forty = [({"match": f"m_{i:06d}", "provider_match": f"m_{i:06d}"}, make_fix(i)) for i in range(1, 41)]
        # PL-68: smooth token-bucket pacer caps instant burst at max(8, ceil(max_rpm/6)) = 8 at t=0,
        # then refills the remaining 4 tokens over 20 s to reach the exact 12/min ceiling (never > 12 in 60 s).
        batch_out = a_pool.poll_batch(forty, now["t"])
        self.assertEqual(len(batch_out), 8, "PL-68 smooth token bucket must cap instant burst at burst_cap=8")
        now["t"] += timedelta(seconds=20)
        batch_out2 = a_pool.poll_batch(forty[8:], now["t"])
        a_pool.close()
        self.assertEqual(len(batch_out) + len(batch_out2), 12, "rolling 60s RPM bucket must cap 40 matches at max_rpm=12")
        self.assertEqual(len(concurrent_calls), 12)
        self.assertGreaterEqual(inflight["max"], 2, "4-worker pool must dispatch concurrently")
        self.assertLessEqual(inflight["max"], 4, "4-worker pool must never exceed max_workers=4")

        # PL-22: 401 UNAUTHORIZED raises AuthFailedError; 403 PLAN_UPGRADE_REQUIRED opens global breaker at >=3 matches.
        a_401 = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (401, {}, b'{"error":{"code":"UNAUTHORIZED"}}')),
            store=MemoryStore(),
            clock=lambda: now["t"],
            daily_budget=0,
        )
        with self.assertRaises(AuthFailedError):
            a_401.poll(make_fix(1))
        self.assertTrue(a_401.auth_failed)

        logs_403 = []
        a_403 = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (403, {}, b'{"error":{"code":"PLAN_UPGRADE_REQUIRED"}}')),
            store=MemoryStore(),
            clock=lambda: now["t"],
            daily_budget=0,
            log=logs_403.append,
        )
        a_403.poll(make_fix(1))
        self.assertIsNone(a_403._plan_breaker_until)
        a_403.poll(make_fix(2))
        self.assertIsNone(a_403._plan_breaker_until)
        a_403.poll(make_fix(3))
        self.assertIsNotNone(a_403._plan_breaker_until)
        self.assertTrue(any("outcome=plan_upgrade_required scope=global" in l for l in logs_403), logs_403)

    def test_PL23_db_error_bubbles_out_of_follow_and_PL28_schedule_self_stop(self):
        import psycopg
        from vega.live.adapters import LiveAdapter
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor, ScheduleGuard
        from vega.live.model import Snapshot
        from vega.live.store import INGESTOR, MemoryStore

        # PL-23: psycopg.OperationalError must NOT be swallowed by per-match handling.
        class BoomDbAdapter(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            explicit_cancellations = False

            def fixtures(self, start, end):
                return []

            def poll(self, fixture):
                raise psycopg.OperationalError("connection reset")

        mem = MemoryStore()
        now = KICKOFF + timedelta(minutes=10)
        mem.put_state(
            {
                "match": "m_live01",
                "match_id": 10,
                "provider": "pitchapi",
                "provider_match": "m_live01",
                "home_name": "H",
                "away_name": "A",
                "home_team": "t_1",
                "away_team": "t_2",
                "kickoff_at": _iso(KICKOFF),
                "status": "in_play",
                "revision": 0,
                "core_families": [],
                "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
            }
        )
        ing = Ingestor(None, BoomDbAdapter(), mem, MemoryPublisher(), clock=lambda: now, owner="o1")
        with self.assertRaises(psycopg.OperationalError):
            ing.step()

        # PL-28: ScheduleGuard stops on State == DISABLED and on changed TaskDefinitionArn, releasing lease.
        responses = iter([
            {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:td:1"}}},
            {"State": "DISABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:td:1"}}},
        ])

        class FakeScheduler:
            def get_schedule(self, Name):
                return next(responses)

        guard = ScheduleGuard("vega-v2-live-ingestor", client=FakeScheduler(), interval=30.0)
        t0 = datetime(2026, 12, 5, 19, 0, tzinfo=timezone.utc)
        self.assertIsNone(guard.check(t0))
        self.assertEqual(guard.check(t0 + timedelta(seconds=31)), "schedule_disabled")

        td_responses = iter([
            {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:td:1"}}},
            {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:td:2"}}},
        ])

        class FakeTdScheduler:
            def get_schedule(self, Name):
                return next(td_responses)

        guard2 = ScheduleGuard("vega-v2-live-ingestor", client=FakeTdScheduler(), interval=30.0)
        self.assertIsNone(guard2.check(t0))
        self.assertEqual(guard2.check(t0 + timedelta(seconds=31)), "task_def_changed")

    def test_PL29_infra_live_yaml_deploy_components_and_alerts_contract(self):
        live_yaml = (REPO / "infra/aws/live.yaml").read_text()
        deploy_yml = (REPO / ".github/workflows/deploy.yml").read_text()
        sys.path.insert(0, str(REPO / "infra/aws"))
        import deploy_components

        # live.yaml strict AllowedValues & numeric bounds + valid IAM Resource list + scheduler:GetSchedule + ConditionCheckItem.
        self.assertIn("AllowedValues: ['', 'pitchapi']", live_yaml)
        self.assertIn("LiveExposure:", live_yaml)
        self.assertIn("AllowedValues: ['off', 'public']", live_yaml)
        self.assertIn("LivePollInterval:", live_yaml)
        self.assertIn("LiveMaxRpm:", live_yaml)
        self.assertIn("LiveDailyBudget:", live_yaml)
        self.assertIn("LiveQuotaReserve:", live_yaml)
        self.assertIn("IsPitchApi: !Equals [!Ref LiveProvider, 'pitchapi']", live_yaml)
        self.assertIn("IsExposed: !And [!Condition HasProvider, !Equals [!Ref LiveExposure, 'public']]", live_yaml)
        self.assertIn("dynamodb:ConditionCheckItem", live_yaml)
        self.assertIn("dynamodb:DeleteItem", live_yaml)
        self.assertIn("scheduler:GetSchedule", live_yaml)
        self.assertIn("V2_LIVE_EXPOSURE: !Ref LiveExposure", live_yaml)
        self.assertIn("V2_LIVE_SCHEDULE_NAME", live_yaml)
        self.assertIn("PITCHAPI_API_KEY", live_yaml)
        # deploy.yml wires live vars safely.
        for var in ("V2_LIVE_PROVIDER", "V2_LIVE_EXPOSURE", "V2_LIVE_POLL_INTERVAL", "V2_LIVE_MAX_RPM", "V2_LIVE_DAILY_BUDGET", "V2_LIVE_QUOTA_RESERVE"):
            self.assertIn(var, deploy_yml)
        # deploy_components.py routes shared live modules & live overrides to 'all'.
        patterns = deploy_components.worker_patterns(REPO)
        self.assertEqual(deploy_components.classify_path("backend/vega/pitchapi.py", patterns), {"all"})
        self.assertEqual(deploy_components.classify_path("backend/vega/scope.py", patterns), {"all"})
        # Evaluate live.yaml conditional IAM Resource & Secrets lists for BOTH LiveProvider='' and 'pitchapi'
        # WITHOUT importing cfnlint (which is not in backend/requirements.txt for Python CI shards — Fable P1-1)!
        exec_block = live_yaml.split("IngestorExecutionRole:", 1)[1].split("IngestorRole:", 1)[0]
        task_block = live_yaml.split("IngestorTask:", 1)[1].split("SchedulerRole:", 1)[0]
        res_section = exec_block.split("Resource:\n", 1)[1].split("\n  #", 1)[0]
        sec_section = task_block.split("Secrets:\n", 1)[1].split("LogConfiguration:", 1)[0]
        res_items = [line.strip()[2:].strip() for line in res_section.splitlines() if line.strip().startswith("- ")]
        sec_items = [line.strip()[2:].strip() for line in sec_section.splitlines() if line.strip().startswith("- ")]
        self.assertEqual(len(res_items), 2, f"expected 2 Resource entries (unconditional + !If IsPitchApi): {res_items}")
        self.assertEqual(len(sec_items), 2, f"expected 2 Secrets entries (unconditional + !If IsPitchApi): {sec_items}")
        self.assertIn("!Sub", res_items[0])
        self.assertIn("CollectUrlParameter", res_items[0])
        self.assertIn("!If [IsPitchApi,", res_items[1])
        self.assertIn("!Ref 'AWS::NoValue'", res_items[1])
        self.assertIn("V2_DATABASE_URL", sec_items[0])
        self.assertIn("!If [IsPitchApi,", sec_items[1])
        self.assertIn("!Ref 'AWS::NoValue'", sec_items[1])
        # Shadow mode AppSync gating on IngestorTask (Astra P1-17): V2_LIVE_EXPOSURE passed & V2_LIVE_EVENTS_HTTP gated on IsExposed.
        self.assertIn("{Name: V2_LIVE_EXPOSURE, Value: !Ref LiveExposure}", task_block)
        self.assertIn("{Name: V2_LIVE_EVENTS_HTTP, Value: !If [IsExposed, !GetAtt EventsApi.Dns.Http, '']}", task_block)

        # Bidirectional live config routing in deploy_components.decide() (Fable P1-5, Astra P1-02).
        base_args = {
            "inherited": False, "import_archives": "false", "worker_count": "keep", "backfill_count": "",
            "deployed_all": "abc", "deployed_api": "", "deployed_worker": "", "deployed_alerts": "",
            "git_dir": "", "target": "abc", "waf_mode": "", "deploy_grants": "3",
            "live_provider": "", "live_exposure": "", "live_poll_interval": "",
            "live_max_rpm": "", "live_daily_budget": "", "live_quota_reserve": "",
            "deployed_live_provider": "", "deployed_live_exposure": "off", "deployed_live_poll_interval": "10",
            "deployed_live_max_rpm": "50", "deployed_live_daily_budget": "4000", "deployed_live_quota_reserve": "3000",
        }
        # 1. Enabling pitchapi (deployed='' -> desired='pitchapi') routes to 'all'.
        comp_on, reason_on = deploy_components.decide(type("Args", (), {**base_args, "live_provider": "pitchapi"})())
        self.assertEqual(comp_on, "all", reason_on)
        # 2. Clearing pitchapi kill-switch (deployed='pitchapi' -> desired='') routes to 'all'!
        comp_off, reason_off = deploy_components.decide(type("Args", (), {**base_args, "live_provider": "", "deployed_live_provider": "pitchapi"})())
        self.assertEqual(comp_off, "all", reason_off)
        # 3. Clearing exposure (deployed='public' -> desired='off' or '') routes to 'all'!
        comp_shadow, reason_shadow = deploy_components.decide(type("Args", (), {**base_args, "live_provider": "pitchapi", "deployed_live_provider": "pitchapi", "live_exposure": "", "deployed_live_exposure": "public"})())
        self.assertEqual(comp_shadow, "all", reason_shadow)

    def test_R2_P0_default_connect_factory_startup_reconnect_query_canceled_and_shadow_appsync(self):
        import psycopg
        from unittest.mock import patch
        from vega.live import ingestor as ing_mod
        from vega.live.adapters import LiveAdapter
        from vega.live.broadcast import MemoryPublisher
        from vega.live.store import INGESTOR, MemoryStore

        # P0-01: Default _connect_live_db() calls worker.connect(..., connect_timeout=5, options="-c statement_timeout=5000") cleanly!
        captured = []

        class FakeConn:
            closed = False

            def execute(self, *a, **kw):
                class Cur:
                    def fetchall(self): return []
                    def fetchone(self): return None
                return Cur()

            def close(self):
                self.closed = True

        def fake_psycopg_connect(dsn, **kwargs):
            captured.append((dsn, kwargs))
            return FakeConn()

        with patch("psycopg.connect", side_effect=fake_psycopg_connect):
            conn = ing_mod._connect_live_db("postgresql://u:p@127.0.0.1:5432/vega_v2_test")
            conn.close()
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][1]["connect_timeout"], 5)
        self.assertIn("statement_timeout=5000", captured[0][1]["options"])
        self.assertTrue(captured[0][1]["autocommit"])

        # P2-01 & P2-09: Startup OperationalError retries inside bounded reconnect loop; invalid numeric env still releases lease!
        attempts = [0]
        fake_store = MemoryStore()

        def flaky_connect(url):
            attempts[0] += 1
            if attempts[0] == 1:
                raise psycopg.OperationalError("startup db down")
            return FakeConn()

        with patch("time.sleep", return_value=None):
            rc = ing_mod.main(
                ["--once"],
                env={
                    "V2_LIVE_PROVIDER": "pitchapi",
                    "V2_LIVE_EXPOSURE": "off",
                    "V2_DATABASE_URL": "postgresql://fake",
                    "V2_LIVE_STATE_TABLE": "s",
                    "V2_LIVE_EVENTS_TABLE": "e",
                    "V2_LIVE_STATS_TABLE": "t",
                    "V2_LIVE_EVENTS_HTTP": "abc.appsync-api.us-east-2.amazonaws.com",
                    "PITCHAPI_API_KEY": "pk_test_123456",
                },
                store_factory=lambda *_: fake_store,
                connect_fn=flaky_connect,
            )
        self.assertEqual(rc, 0)
        self.assertEqual(attempts[0], 2, "startup DB outage must retry inside bounded reconnect loop")
        self.assertEqual(fake_store.get_state(INGESTOR)["lease_until"], 0, "lease must be released on exit")

        # P2-09: Invalid fractional V2_LIVE_MAX_RPM raises cleanly AND releases lease#ingestor!
        bad_store = MemoryStore()
        with self.assertRaises(ValueError):
            ing_mod.main(
                ["--once"],
                env={
                    "V2_LIVE_PROVIDER": "pitchapi",
                    "V2_LIVE_EXPOSURE": "off",
                    "V2_LIVE_MAX_RPM": "12.5",
                    "V2_DATABASE_URL": "postgresql://fake",
                    "V2_LIVE_STATE_TABLE": "s",
                    "V2_LIVE_EVENTS_TABLE": "e",
                    "V2_LIVE_STATS_TABLE": "t",
                    "V2_LIVE_EVENTS_HTTP": "",
                    "PITCHAPI_API_KEY": "pk_test_123456",
                },
                store_factory=lambda *_: bad_store,
                connect_fn=lambda *_: FakeConn(),
            )
        self.assertEqual(bad_store.get_state(INGESTOR)["lease_until"], 0, "lease must be released even when adapter init fails")

        # P1-17: Shadow mode (V2_LIVE_EXPOSURE=off) NEVER publishes to AppSync even if V2_LIVE_EVENTS_HTTP is set!
        shadow_store = MemoryStore()
        shadow_store.put_state({
            "match": "m_shad01", "match_id": 1, "provider": "pitchapi", "provider_match": "m_shad01",
            "home_name": "H", "away_name": "A", "home_team": "t_1", "away_team": "t_2",
            "kickoff_at": _iso(datetime.now(timezone.utc) - timedelta(minutes=10)),
            "status": "in_play", "revision": 0, "core_families": [],
            "expires_at": int((datetime.now(timezone.utc) + timedelta(hours=4)).timestamp()),
        })
        appsync_calls = []

        class RecordingAppSync:
            def __init__(self, *a, **kw):
                pass
            def publish(self, match, messages):
                appsync_calls.append((match, messages))

        from vega.live.model import Snapshot

        class OneShotAdapter(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            def fixtures(self, start, end): return []
            def poll(self, fixture):
                return Snapshot(status="in_play", minute=15, home_score=1, away_score=0, is_live=True, is_stale=False, fetched_at=datetime.now(timezone.utc))

        with patch.object(ing_mod, "AppSyncPublisher", RecordingAppSync), \
             patch.dict(ing_mod.ADAPTERS, {"pitchapi": lambda **kw: OneShotAdapter()}):
            rc_shadow = ing_mod.main(
                ["--once"],
                env={
                    "V2_LIVE_PROVIDER": "pitchapi",
                    "V2_LIVE_EXPOSURE": "off",
                    "V2_DATABASE_URL": "postgresql://fake",
                    "V2_LIVE_STATE_TABLE": "s",
                    "V2_LIVE_EVENTS_TABLE": "e",
                    "V2_LIVE_STATS_TABLE": "t",
                    "V2_LIVE_EVENTS_HTTP": "abc.appsync-api.us-east-2.amazonaws.com",
                    "PITCHAPI_API_KEY": "pk_test_123456",
                },
                store_factory=lambda *_: shadow_store,
                connect_fn=lambda *_: FakeConn(),
            )
        self.assertEqual(rc_shadow, 0)
        self.assertEqual(shadow_store.get_state("m_shad01")["revision"], 1, "shadow mode must still write DynamoDB")
        self.assertEqual(appsync_calls, [], "shadow mode (V2_LIVE_EXPOSURE=off) must NEVER publish to AppSync")

        # Fable P0-1: QueryCanceled (5s statement_timeout) must NOT close a healthy DB connection!
        q_store = MemoryStore()
        q_conn = FakeConn()
        step_calls = [0]

        class TimeoutThenOkAdapter(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            def fixtures(self, start, end):
                step_calls[0] += 1
                if step_calls[0] == 1:
                    raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")
                return []

        with patch("time.sleep", return_value=None), \
             patch.dict(ing_mod.ADAPTERS, {"pitchapi": lambda **kw: TimeoutThenOkAdapter()}):
            rc_q = ing_mod.main(
                ["--until-idle"],
                env={
                    "V2_LIVE_PROVIDER": "pitchapi",
                    "V2_LIVE_EXPOSURE": "off",
                    "V2_DATABASE_URL": "postgresql://fake",
                    "V2_LIVE_STATE_TABLE": "s",
                    "V2_LIVE_EVENTS_TABLE": "e",
                    "V2_LIVE_STATS_TABLE": "t",
                    "PITCHAPI_API_KEY": "pk_test_123456",
                },
                store_factory=lambda *_: q_store,
                connect_fn=lambda *_: q_conn,
            )
        self.assertEqual(rc_q, 0)
        self.assertEqual(step_calls[0], 2)

    def test_R2_P1_watermarks_emf_provisional_finish_and_suspended(self):
        from vega.live.adapters import LiveAdapter
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor
        from vega.live.model import Event, Fixture, Snapshot
        from vega.live.pitchapi_adapter import normalize_live_snapshot
        from vega.live.store import MemoryStore

        # P2-8: suspended status maps non-terminally to in_play (period=None).
        fix = Fixture("m_susp01", KICKOFF, "H", "A", "t_1", "t_2", home_canon_id=1, away_canon_id=2)
        susp = normalize_live_snapshot(_snap_payload("m_susp01", status="suspended", live=True, fetched_at=KICKOFF), fix)
        self.assertEqual((susp.status, susp.period), ("in_play", None))

        # P1-07 / Fable P1-2: Unchanged polls persist last_fetched_at, last_live_contact_at, last_polled_at durably!
        # Frames (fetched_s, home_score) = (0, 1), (20, 1), (10, 0) MUST NOT roll back score to 0!
        t = {"now": KICKOFF + timedelta(minutes=10)}
        snaps = iter([
            Snapshot(status="in_play", minute=10, home_score=1, away_score=0,
                     events=(Event("e1", "yellow_card", 8, "home", player_name="A"),),
                     is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=10, seconds=0)),
            Snapshot(status="in_play", minute=10, home_score=1, away_score=0,
                     events=(Event("e1", "yellow_card", 8, "home", player_name="A"),),
                     is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=10, seconds=20)),
            Snapshot(status="in_play", minute=10, home_score=0, away_score=0,
                     events=(), is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=10, seconds=10)),
            # Same card omission frame served twice (identical fetched_at) MUST NOT remove card!
            Snapshot(status="in_play", minute=11, home_score=1, away_score=0,
                     events=(Event("e2", "goal", 10, "home", player_name="A"),),
                     is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=11, seconds=0)),
            Snapshot(status="in_play", minute=11, home_score=1, away_score=0,
                     events=(Event("e2", "goal", 10, "home", player_name="A"),),
                     is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=11, seconds=0)),
        ])

        class SeqAdapter(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            explicit_cancellations = False
            def fixtures(self, start, end): return []
            def poll(self, fixture): return next(snaps)

        store = MemoryStore()
        store.put_state({
            "match": "m_wm0001", "match_id": 1, "provider": "pitchapi", "provider_match": "m_wm0001",
            "home_name": "H", "away_name": "A", "home_team": "t_1", "away_team": "t_2",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "revision": 0, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        ing = Ingestor(None, SeqAdapter(), store, MemoryPublisher(), clock=lambda: t["now"], owner="o1", state_refresh_interval=1.0)
        ing.step()  # (0, 1) -> rev 1
        t["now"] += timedelta(seconds=20)
        ing.step()  # (20, 1) unchanged -> rev stays 1, last_fetched_at durably becomes +20s!
        self.assertEqual(store.get_state("m_wm0001")["revision"], 1)
        self.assertEqual(store.get_state("m_wm0001")["last_fetched_at"], _iso(KICKOFF + timedelta(minutes=10, seconds=20)))
        t["now"] += timedelta(seconds=20)
        ing.step()  # (10, 0) older than durable +20s -> MUST be rejected!
        self.assertEqual(store.get_state("m_wm0001")["home_score"], 1)
        self.assertEqual(store.get_state("m_wm0001")["revision"], 1)
        # Same omission frame served twice (same fetched_at) -> card NOT removed!
        t["now"] += timedelta(seconds=20)
        ing.step()
        t["now"] += timedelta(seconds=20)
        ing.step()
        cards = [e for e in store.events("m_wm0001") if e["event_type"] == "yellow_card" and not e.get("removed")]
        self.assertEqual(len(cards), 1, "repeated fetched_at must never count as 2 distinct omission frames")

        # Weather delay with unchanged live=True polls past T+3h00 MUST stay alive (NOT force-finished at T+3h00)!
        t_wx = {"now": KICKOFF + timedelta(hours=2, minutes=55)}
        class UnchangedLiveAdapter(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            explicit_cancellations = False
            def fixtures(self, start, end): return []
            def poll(self, fixture):
                return Snapshot(status="in_play", minute=60, home_score=1, away_score=0, is_live=True, is_stale=False, fetched_at=t_wx["now"])

        wx_store = MemoryStore()
        wx_store.put_state({
            "match": "m_wx0002", "match_id": 2, "provider": "pitchapi", "provider_match": "m_wx0002",
            "home_name": "H", "away_name": "A", "home_team": "t_1", "away_team": "t_2",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "minute": 60, "home_score": 1, "away_score": 0,
            "revision": 3, "core_families": [], "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        wx_ing = Ingestor(None, UnchangedLiveAdapter(), wx_store, MemoryPublisher(), clock=lambda: t_wx["now"], owner="o1", state_refresh_interval=1.0)
        wx_ing.step()  # unchanged poll at T+2h55 updates last_live_contact_at durably!
        t_wx["now"] = KICKOFF + timedelta(hours=3, minutes=1)
        wx_ing.step()  # T+3h01 with fresh contact 6m ago -> MUST NOT force-finish!
        self.assertEqual(wx_store.get_state("m_wx0002")["status"], "in_play")
        self.assertFalse(wx_store.get_state("m_wx0002").get("forced_finish", False))

        # P2-11: Consecutive stale-only in_play frames with advancing minutes emit increasing MaxFreshnessAgeSeconds (NOT 0)!
        emf_logs = []
        t_stale = {"now": KICKOFF + timedelta(minutes=5)}
        stale_min = [5]
        class StaleAdvancingAdapter(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            explicit_cancellations = False
            def fixtures(self, start, end): return []
            def poll(self, fixture):
                stale_min[0] += 1
                return Snapshot(status="in_play", minute=stale_min[0], home_score=0, away_score=0, is_live=True, is_stale=True, fetched_at=t_stale["now"])

        st_store = MemoryStore()
        st_store.put_state({
            "match": "m_stl001", "match_id": 3, "provider": "pitchapi", "provider_match": "m_stl001",
            "home_name": "H", "away_name": "A", "home_team": "t_1", "away_team": "t_2",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "revision": 0, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_ing = Ingestor(None, StaleAdvancingAdapter(), st_store, MemoryPublisher(), clock=lambda: t_stale["now"], log=emf_logs.append, owner="o1")
        ages = []
        old_emf = os.environ.get("VEGA_EMF_METRICS")
        os.environ["VEGA_EMF_METRICS"] = "1"
        try:
            for step_i in range(5):
                emf_logs.clear()
                st_ing.step()
                emf_lines = [json.loads(l) for l in emf_logs if l.startswith("{") and "MaxFreshnessAgeSeconds" in l]
                self.assertEqual(len(emf_lines), 1)
                ages.append(emf_lines[0]["MaxFreshnessAgeSeconds"])
                t_stale["now"] += timedelta(seconds=60)
        finally:
            if old_emf is None:
                os.environ.pop("VEGA_EMF_METRICS", None)
            else:
                os.environ["VEGA_EMF_METRICS"] = old_emf
        self.assertEqual(ages, [0, 60, 120, 180, 240], f"stale outage age must climb, got {ages}")

        # P1-08: Cold undated finished/live=False at rev 0 is clamped; resumed play clears provisional_finished_since!
        t_prov = {"now": KICKOFF + timedelta(minutes=90)}
        prov_snaps = iter([
            # Cold undated finished at rev 0 -> must NOT be accepted as finished!
            Snapshot(status="finished", minute=90, home_score=1, away_score=0, is_live=False, is_stale=False, fetched_at=None),
            # Real dated provisional finish (live=True) at t=0.
            Snapshot(status="finished", minute=90, home_score=1, away_score=0, is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=91)),
            # Play resumes at t+30s -> clears provisional_finished_since!
            Snapshot(status="in_play", minute=92, home_score=1, away_score=0, is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=91, seconds=30)),
            # Second provisional finish at t+190s -> starts a FRESH 180s timer (must NOT finalize at t+200s!).
            Snapshot(status="finished", minute=95, home_score=1, away_score=0, is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=94, seconds=10)),
        ])

        class ProvAdapter(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            explicit_cancellations = False
            def fixtures(self, start, end): return []
            def poll(self, fixture): return next(prov_snaps)

        p_store = MemoryStore()
        p_store.put_state({
            "match": "m_prv001", "match_id": 4, "provider": "pitchapi", "provider_match": "m_prv001",
            "home_name": "H", "away_name": "A", "home_team": "t_1", "away_team": "t_2",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "revision": 0, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        p_ing = Ingestor(None, ProvAdapter(), p_store, MemoryPublisher(), clock=lambda: t_prov["now"], owner="o1")
        p_ing.step()
        self.assertNotEqual(p_store.get_state("m_prv001")["status"], "finished", "cold undated terminal frame at rev 0 must be clamped")
        t_prov["now"] = KICKOFF + timedelta(minutes=91)
        p_ing.step()
        self.assertEqual(p_store.get_state("m_prv001")["status"], "finished")
        self.assertIsNotNone(p_store.get_state("m_prv001").get("provisional_finished_since"))
        t_prov["now"] = KICKOFF + timedelta(minutes=91, seconds=30)
        p_ing.step()
        self.assertEqual(p_store.get_state("m_prv001")["status"], "in_play")
        self.assertIsNone(p_store.get_state("m_prv001").get("provisional_finished_since"))
        t_prov["now"] = KICKOFF + timedelta(minutes=94, seconds=10)
        p_ing.step()
        self.assertEqual(p_store.get_state("m_prv001")["provisional_finished_since"], _iso(t_prov["now"]))
        # 10s later (200s after FIRST provisional whistle, only 10s after SECOND): MUST still need polling (NOT finalized!).
        self.assertTrue(p_ing._needs_polling(p_store.get_state("m_prv001"), t_prov["now"] + timedelta(seconds=10)))

    def test_R2_P1_event_reconciliation_var_and_phantom_goals(self):
        from vega.live.adapters import LiveAdapter
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor
        from vega.live.model import Event, Snapshot
        from vega.live.store import MemoryStore

        def mk_ing(snaps_list, now_box):
            it = iter(snaps_list)
            class Ad(LiveAdapter):
                name = "pitchapi"
                provider = "pitchapi"
                explicit_cancellations = False
                def fixtures(self, start, end): return []
                def poll(self, fixture): return next(it)
            st = MemoryStore()
            st.put_state({
                "match": "m_ev0001", "match_id": 1, "provider": "pitchapi", "provider_match": "m_ev0001",
                "home_name": "H", "away_name": "A", "home_team": "t_1", "away_team": "t_2",
                "kickoff_at": _iso(KICKOFF), "status": "scheduled", "revision": 0, "core_families": [],
                "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
            })
            return st, Ingestor(None, Ad(), st, MemoryPublisher(), clock=lambda: now_box["t"], owner="o1")

        # P1-09a: Partial 2-0 frame listing only 80' goal must NOT hijack 10' goal's seq=1; yellow 20' must NOT become red 78'; explicit saved 75' pen must NOT become 10' penalty_goal!
        now_box = {"t": KICKOFF + timedelta(minutes=10)}
        st1, ing1 = mk_ing([
            Snapshot(status="in_play", minute=20, home_score=1, away_score=0,
                     events=(
                         Event("r1", "penalty_goal", 10, "home", player_name="A. Striker"),
                         Event("r2", "yellow_card", 20, "home", player_name="A. Striker"),
                     ), is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=20)),
            Snapshot(status="in_play", minute=80, home_score=2, away_score=0,
                     events=(
                         Event("r3", "goal", 80, "home", player_name="A. Striker"),
                         Event("r4", "red_card", 78, "home", player_name="A. Striker"),
                         Event("r5", "missed_penalty", 75, "home", player_name="A. Striker", unclassified_penalty=False),
                     ), is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=80)),
        ], now_box)
        ing1.step()
        now_box["t"] = KICKOFF + timedelta(minutes=80)
        ing1.step()
        evs1 = {e["seq"]: e for e in st1.events("m_ev0001")}
        self.assertEqual((evs1[1]["event_type"], evs1[1]["minute"]), ("penalty_goal", 10), "seq 1 must NOT be hijacked to 80'")
        self.assertEqual((evs1[2]["event_type"], evs1[2]["minute"]), ("yellow_card", 20), "yellow 20' must NEVER become red 78'")
        self.assertTrue(any(e["event_type"] == "missed_penalty" and e["minute"] == 75 for e in evs1.values()), "explicit missed penalty must stay missed_penalty")
        self.assertTrue(any(e["event_type"] == "goal" and e["minute"] == 80 and e["seq"] != 1 for e in evs1.values()))

        # P1-10a: Score drops 2-1 -> 1-1 with card-only partial frame -> MUST NOT cancel known goal; later frame with full 1-1 goals cancels only the vanished one!
        now2 = {"t": KICKOFF + timedelta(minutes=30)}
        st2, ing2 = mk_ing([
            Snapshot(status="in_play", minute=30, home_score=2, away_score=1,
                     events=(Event("r1", "goal", 10, "home", player_name="A"),),
                     is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=30)),
            Snapshot(status="in_play", minute=35, home_score=1, away_score=1,
                     events=(Event("r2", "yellow_card", 34, "away", player_name="B"),),
                     is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=35)),
        ], now2)
        ing2.step()
        now2["t"] = KICKOFF + timedelta(minutes=35)
        ing2.step()
        evs2 = {e["seq"]: e for e in st2.events("m_ev0001")}
        self.assertFalse(evs2[1]["is_cancelled"], "partial card-only frame must NOT cancel known goal at 1-1")

        # P1-10b: Score drops 2-0 -> 1-0 BEFORE 2nd goal vanishes, then 2nd goal vanishes next frame -> cancels 2nd goal cleanly!
        now3 = {"t": KICKOFF + timedelta(minutes=40)}
        st3, ing3 = mk_ing([
            Snapshot(status="in_play", minute=40, home_score=2, away_score=0,
                     events=(Event("r1", "goal", 10, "home", player_name="A"), Event("r2", "goal", 39, "home", player_name="B")),
                     is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=40)),
            Snapshot(status="in_play", minute=41, home_score=1, away_score=0,
                     events=(Event("r1", "goal", 10, "home", player_name="A"), Event("r2", "goal", 39, "home", player_name="B")),
                     is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=41)),
            Snapshot(status="in_play", minute=42, home_score=1, away_score=0,
                     events=(Event("r1", "goal", 10, "home", player_name="A"),),
                     is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=42)),
        ], now3)
        ing3.step()
        now3["t"] = KICKOFF + timedelta(minutes=41)
        ing3.step()
        now3["t"] = KICKOFF + timedelta(minutes=42)
        ing3.step()
        evs3 = {e["seq"]: e for e in st3.events("m_ev0001")}
        self.assertFalse(evs3[1]["is_cancelled"])
        self.assertTrue(evs3[2]["is_cancelled"], "deferred score drop must cancel vanished 2nd goal on next authoritative frame")

        # Fable P2-1: Phantom excess goal on authoritative frame (anonymous 48' later rewritten as named 45+3' for 1-0) -> soft-removed, NOT VAR-cancelled!
        now4 = {"t": KICKOFF + timedelta(minutes=48)}
        st4, ing4 = mk_ing([
            Snapshot(status="in_play", minute=48, home_score=1, away_score=0,
                     events=(Event("r1", "goal", 48, "home"),),
                     is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=48)),
            Snapshot(status="in_play", minute=50, home_score=1, away_score=0,
                     events=(Event("r2", "goal", 45, "home", minute_added=3, player_name="A. Striker"),),
                     is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=50)),
        ], now4)
        ing4.step()
        now4["t"] = KICKOFF + timedelta(minutes=50)
        ing4.step()
        active_goals = [e for e in st4.events("m_ev0001") if e["event_type"] == "goal" and not e.get("removed") and not e.get("is_cancelled")]
        self.assertEqual(len(active_goals), 1, f"authoritative 1-0 frame must not leave phantom duplicate goal: {st4.events('m_ev0001')}")
        self.assertEqual((active_goals[0]["minute"], active_goals[0]["minute_added"]), (45, 3))
        self.assertFalse(any(e.get("is_cancelled") for e in st4.events("m_ev0001")), "phantom cleanup must soft-remove, never fabricate VAR cancellation")

    def test_R2_P1_wave_admission_quota_account_plan_breaker_429_503_and_fault_isolation(self):
        from vega.live.model import Fixture, LiveError
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter, normalize_live_snapshot
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchClient, _retry_delay

        # Fable P2-5: huge Retry-After clamps cleanly to 86400s (no OverflowError).
        self.assertEqual(_retry_delay("99999999999999999999", cap=None), 86400.0)

        # Fable P2-2: neutral/Opta fixture with BOTH team ids absent/unmapped MUST be rejected!
        neut_fix = Fixture("m_neut99", KICKOFF, "OL", "PSG", "t_1", "t_2", home_canon_id=1, away_canon_id=2, core_source="opta", is_neutral=True)
        no_ids_raw = _snap_payload("m_neut99", home_id=None, away_id=None, score_home=2, score_away=0, fetched_at=KICKOFF)
        no_ids_raw["home_team"] = {}
        no_ids_raw["away_team"] = {}
        with self.assertRaises(LiveError):
            normalize_live_snapshot(no_ids_raw, neut_fix, team_resolver=lambda k: None)

        # P1-16 / Fable P2-7: non-string stat key & non-bool live flag isolated per fixture so healthy sibling commits!
        bad_raw = _snap_payload("m_bad001", stats=[{"key": ["corners"], "home": 2, "away": 1}], fetched_at=KICKOFF)
        good_raw = _snap_payload("m_gud001", score_home=1, score_away=0, fetched_at=KICKOFF)
        bad_bool_raw = _snap_payload("m_bad002", fetched_at=KICKOFF)
        bad_bool_raw["live"] = "false"
        fix_bad = Fixture("m_bad001", KICKOFF, "H", "A")
        fix_bad_bool = Fixture("m_bad002", KICKOFF, "H", "A")
        fix_good = Fixture("m_gud001", KICKOFF, "H", "A")
        snap_bad_stat = normalize_live_snapshot(bad_raw, fix_bad)
        self.assertEqual(snap_bad_stat.stats, (), "non-string stat key must be skipped, not raise TypeError")
        with self.assertRaises(LiveError):
            normalize_live_snapshot(bad_bool_raw, fix_bad_bool)

        def mixed_transport(req, timeout):
            mid = req.full_url.split("/matches/")[1].split("/")[0]
            body = {"m_bad002": bad_bool_raw, "m_gud001": good_raw}[mid]
            return 200, {}, json.dumps({"data": body}).encode()

        a_mix = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=mixed_transport), store=MemoryStore(), clock=lambda: KICKOFF, daily_budget=0)
        res_mix = a_mix.poll_batch([({"match": "m_bad002", "provider_match": "m_bad002"}, fix_bad_bool), ({"match": "m_gud001", "provider_match": "m_gud001"}, fix_good)], KICKOFF)
        a_mix.close()
        ok_snaps = [s for _, s, e in res_mix if s is not None and e is None]
        self.assertEqual(len(ok_snaps), 1)
        self.assertEqual(ok_snaps[0].home_score, 1)

        # P1-04 & Fable P2-4: Wave-by-wave admission — first-wave 429 stops wave 2, undispatched fixtures NOT charged or stamped,
        # _adaptive_mult widens ONCE per embargo (1.5, not 4.0), and live PitchClient.interval stays 0.0!
        now = {"t": datetime(2026, 12, 5, 19, 0, 0, tzinfo=timezone.utc)}
        sent = []
        def all_429(req, timeout):
            mid = req.full_url.split("/matches/")[1].split("/")[0]
            sent.append(mid)
            return 429, {"Retry-After": "60"}, b'{"error":{"code":"RATE_LIMIT_EXCEEDED"}}'

        c429 = PitchClient("pk_test_123456", interval=0.0, retries=0, transport=all_429)
        qstore = MemoryStore()
        a_wave = PitchApiLiveAdapter(client=c429, store=qstore, clock=lambda: now["t"], daily_budget=100, max_rpm=50, max_workers=4)
        twelve = [({"match": f"m_{i:06d}", "provider_match": f"m_{i:06d}"}, Fixture(f"m_{i:06d}", now["t"], "H", "A")) for i in range(1, 13)]
        a_wave.poll_batch(twelve, now["t"])
        a_wave.close()
        self.assertEqual(len(sent), 4, "first-wave 429 must stop wave 2 immediately")
        self.assertEqual(qstore.get_daily_quota("2026-12-05")["live_calls"], 4, "undispatched fixtures must NOT be charged")
        self.assertEqual(len(a_wave._match_last_poll), 4, "undispatched fixtures must NOT be stamped polled")
        self.assertEqual(a_wave._adaptive_mult, 1.5, "simultaneous 429 wave must widen adaptive_mult ONCE per embargo")
        self.assertEqual(c429.interval, 0.0, "live client with interval=0 must NEVER mutate interval to 1.0 on 429")

        # P1-05: quota#account embargo survives UTC midnight AND restarts for BOTH low remaining AND headerless DAILY_QUOTA_EXCEEDED!
        acct_store = MemoryStore()
        now["t"] = datetime(2026, 12, 5, 23, 55, 0, tzinfo=timezone.utc)
        acct_calls = [0]
        def low_rem_transport(req, timeout):
            acct_calls[0] += 1
            return 200, {"X-Quota-Limit": "15000", "X-Quota-Remaining": "1", "X-Quota-Reset": "600"}, json.dumps({"data": _snap_payload("m_000001", fetched_at=now["t"])}).encode()

        a_q1 = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=low_rem_transport), store=acct_store, clock=lambda: now["t"], daily_budget=4000, quota_reserve=3000)
        self.assertIsNotNone(a_q1.poll(Fixture("m_000001", now["t"], "H", "A")))
        a_q1.close()
        # Cross UTC midnight (00:01 — STILL 4 minutes before 00:05 reset) with a RESTARTED adapter!
        now["t"] = datetime(2026, 12, 6, 0, 1, 0, tzinfo=timezone.utc)
        a_q2 = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=low_rem_transport), store=acct_store, clock=lambda: now["t"], daily_budget=4000, quota_reserve=3000)
        self.assertIsNone(a_q2.poll(Fixture("m_000002", now["t"], "H", "A")), "account embargo must survive UTC midnight and restart")
        self.assertEqual(acct_calls[0], 1)
        a_q2.close()
        # Headerless DAILY_QUOTA_EXCEEDED with Retry-After: 7200 must ALSO survive restart!
        hl_store = MemoryStore()
        hl_calls = [0]
        def hl_transport(req, timeout):
            hl_calls[0] += 1
            return 429, {"Retry-After": "7200"}, b'{"error":{"code":"DAILY_QUOTA_EXCEEDED"}}'
        a_h1 = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=hl_transport), store=hl_store, clock=lambda: now["t"], daily_budget=4000)
        a_h1.poll(Fixture("m_000001", now["t"], "H", "A"))
        a_h1.close()
        now["t"] += timedelta(seconds=10)
        a_h2 = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=hl_transport), store=hl_store, clock=lambda: now["t"], daily_budget=4000)
        self.assertIsNone(a_h2.poll(Fixture("m_000002", now["t"], "H", "A")), "headerless DAILY_QUOTA_EXCEEDED embargo must survive restart")
        self.assertEqual(hl_calls[0], 1)
        a_h2.close()

        # P1-06 / Fable P1-3: Plan breaker uses sliding 15m window, ignores non-current-season matches, clears on 200!
        t_plan = {"t": datetime(2026, 12, 5, 19, 0, 0, tzinfo=timezone.utc)}
        plan_mode = {"code": 403}
        def plan_transport(req, timeout):
            mid = req.full_url.split("/matches/")[1].split("/")[0]
            if plan_mode["code"] == 200 or mid == "m_ok0001":
                return 200, {}, json.dumps({"data": _snap_payload(mid, fetched_at=t_plan["t"])}).encode()
            return 403, {}, b'{"error":{"code":"PLAN_UPGRADE_REQUIRED"}}'

        a_pl = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=plan_transport), store=MemoryStore(), clock=lambda: t_plan["t"], daily_budget=0)
        # 3 isolated 403s spaced 2h apart -> MUST NOT trip global breaker!
        for idx_p in (1, 2, 3):
            a_pl.poll(Fixture(f"m_p0000{idx_p}", t_plan["t"], "H", "A", match_id=idx_p, is_current_season=True))
            t_plan["t"] += timedelta(hours=2)
        self.assertIsNone(a_pl._plan_breaker_until, "isolated 403s spaced 2h apart must NOT trip global plan breaker")
        # 3 non-current-season 403s within 1 minute -> MUST NOT trip global breaker!
        for idx_p in (10, 11, 12):
            a_pl.poll(Fixture(f"m_old0{idx_p}", t_plan["t"], "H", "A", match_id=idx_p, is_current_season=False))
        self.assertIsNone(a_pl._plan_breaker_until, "non-current-season 403s must NOT trip global plan breaker")
        # Healthy current-season 200 within 60s suppresses global breaker even if 3 other current-season matches 403!
        self.assertIsNotNone(a_pl.poll(Fixture("m_ok0001", t_plan["t"], "H", "A", match_id=99, is_current_season=True)))
        for idx_p in (20, 21, 22):
            a_pl.poll(Fixture(f"m_c000{idx_p}", t_plan["t"], "H", "A", match_id=idx_p, is_current_season=True))
        self.assertIsNone(a_pl._plan_breaker_until, "recent healthy 200 must prevent global plan breaker")
        a_pl.close()

        # P2-06: Pre-kickoff 503 LIVE_UNAVAILABLE sets effective next_poll_at to 15s (NOT 60s)!
        kick = datetime(2026, 12, 5, 19, 0, 0, tzinfo=timezone.utc)
        t_503 = kick - timedelta(minutes=5)
        a_503 = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (503, {}, b'{"error":{"code":"LIVE_UNAVAILABLE"}}')),
            store=MemoryStore(), clock=lambda: t_503, daily_budget=0,
        )
        a_503.poll(Fixture("m_503001", kick, "H", "A"))
        st_503 = {"match": "m_503001", "provider_match": "m_503001", "status": "scheduled", "kickoff_at": _iso(kick), "last_polled_at": _iso(t_503)}
        self.assertEqual(a_503.next_poll_at(st_503, t_503), t_503 + timedelta(seconds=15))
        a_503.close()

    def test_R2_P1_staging_tombstone_generation_throttle_guard_handoff_and_fallback_id(self):
        import boto3
        from botocore.exceptions import ClientError
        from vega.live import handoff, ingestor as ing_mod, link
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor, ScheduleGuard
        from vega.live.store import DynamoStore, INGESTOR, LeaseLostError, MemoryStore

        # P1-11: Interrupted 104-event staging write preserves old revision/status/freshness in intermediate parent,
        # and state-only write_round (e.g. hand_over) MUST NOT clear staging=True!
        mem = MemoryStore()
        mem.lease(INGESTOR, "owner-1", 5000, 100)
        old_state = {
            "match": "m_stg001", "match_id": 1, "provider": "pitchapi", "provider_match": "m_stg001",
            "status": "in_play", "home_score": 0, "away_score": 0, "revision": 1,
            "lease_owner": "owner-1", "expires_at": 5000, "generation": 1,
        }
        mem.put_state(old_state, owner="owner-1", now=100)
        big_events = [
            {"match": "m_stg001", "seq": i, "revision": 2, "generation": 1, "event_type": "yellow_card", "minute": 10, "expires_at": 5000}
            for i in range(1, 105)
        ]
        # Intercept client on 2nd transaction to simulate crash mid-staging!
        client = boto3.client("dynamodb", region_name="us-east-2", aws_access_key_id="x", aws_secret_access_key="y")
        dstore = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=client)
        tx_seen = []
        def capture_tx(**kwargs):
            tx_seen.append(kwargs["TransactItems"])
            return {}
        client.transact_write_items = capture_tx
        new_state = {**old_state, "status": "finished", "home_score": 2, "revision": 2, "live_finalized": True, "last_fresh_at": "2026-12-05T20:00:00Z"}
        dstore.write_round(new_state, big_events, [], owner="owner-1", prev_revision=1, now=100, prev_state=old_state)
        self.assertGreaterEqual(len(tx_seen), 2)
        inter_state = tx_seen[0][-1]["Put"]["Item"]
        self.assertEqual(inter_state["staging"], {"BOOL": True})
        self.assertEqual(inter_state["revision"], {"N": "1"})
        self.assertEqual(inter_state["status"], {"S": "in_play"}, "intermediate staging parent must preserve old status")
        self.assertNotIn("live_finalized", inter_state, "intermediate staging parent must NOT leak future terminal flag")
        self.assertNotIn("last_fresh_at", inter_state, "intermediate staging parent must NOT leak future freshness")

        # P2-04: Byte-bounded chunking splits a 91-event ~4.4MB write into chunks <= 3.5 MB each!
        tx_seen.clear()
        huge_name = "X" * 48_000
        heavy_events = [
            {"match": "m_stg001", "seq": i, "revision": 2, "generation": 1, "event_type": "yellow_card", "minute": 10, "player_name": huge_name, "expires_at": 5000}
            for i in range(1, 92)
        ]
        dstore.write_round(new_state, heavy_events, [], owner="owner-1", prev_revision=1, now=100, prev_state=old_state)
        self.assertGreaterEqual(len(tx_seen), 2, "91 x 48KB (~4.4MB) transaction must be split by byte size")
        for chunk_tx in tx_seen:
            chunk_bytes = sum(len(json.dumps(op).encode("utf-8")) for op in chunk_tx)
            self.assertLess(chunk_bytes, 4_000_000)

        # P2-05: ProvisionedThroughputExceeded in TransactionCanceledException MUST re-raise ClientError (NOT LeaseLostError or False)!
        def throttle_tx(**kwargs):
            raise ClientError(
                {
                    "Error": {"Code": "TransactionCanceledException", "Message": "throttled"},
                    "CancellationReasons": [{"Code": "None"}, {"Code": "ProvisionedThroughputExceeded"}],
                },
                "TransactWriteItems",
            )
        client.transact_write_items = throttle_tx
        with self.assertRaises(ClientError):
            dstore.put_state(old_state, owner="owner-1", now=100)
        with self.assertRaises(ClientError):
            dstore.write_round(new_state, [], [], owner="owner-1", prev_revision=1, now=100)

        # P1-12: set_expiry() preserves removed=True tombstones AND fences child updates on INGESTOR!
        mem2 = MemoryStore()
        mem2.lease(INGESTOR, "owner-1", 5000, 100)
        mem2.put_state({"match": "m_tmb001", "revision": 4, "expires_at": 5000, "children_expires_at": 5000, "lease_owner": "owner-1"}, owner="owner-1", now=100)
        mem2.tables["events"][("m_tmb001", 1)] = {"match": "m_tmb001", "seq": 1, "revision": 2, "event_type": "goal", "expires_at": 5000}
        mem2.tables["events"][("m_tmb001", 2)] = {"match": "m_tmb001", "seq": 2, "revision": 4, "event_type": "yellow_card", "removed": True, "expires_at": 40}
        mem2.set_expiry("m_tmb001", 3000, owner="owner-1", now=100)
        evs_after = {e["seq"]: e for e in mem2.events("m_tmb001")}
        self.assertEqual(evs_after[1]["expires_at"], 3000)
        self.assertEqual(evs_after[2]["expires_at"], 40, "removed tombstone must NEVER be resurrected by set_expiry")
        self.assertTrue(evs_after[2]["removed"])

        # P1-03 / Fable P2-9: ScheduleGuard reads own ECS task def from metadata V4 (catches rev1 vs rev2 on 1st check!) & stops after 3 consecutive errors!
        class AlwaysRev2:
            def get_schedule(self, Name):
                return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:2"}}}

        g_meta = ScheduleGuard(
            "vega-v2-live-ingestor",
            client=AlwaysRev2(),
            interval=30.0,
            metadata_fn=lambda: "vega-v2-live:1",
        )
        t0 = datetime(2026, 12, 5, 19, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(g_meta.check(t0), "task_def_changed", "task running rev 1 must stop on first check when schedule already points to rev 2")

        class AlwaysErr:
            def get_schedule(self, Name):
                raise RuntimeError("scheduler unreachable")

        g_err = ScheduleGuard("vega-v2-live-ingestor", client=AlwaysErr(), interval=30.0, metadata_fn=lambda: "vega-v2-live:1")
        self.assertIsNone(g_err.check(t0))
        self.assertIsNone(g_err.check(t0 + timedelta(seconds=31)))
        self.assertEqual(g_err.check(t0 + timedelta(seconds=62)), "schedule_check_failed", "persistent GetSchedule errors must fail-safe stop")

        # P2-02: handoff.core_view() and reconcile_discrepancies() refuse open transactions!
        class InTxConn:
            class Info:
                transaction_status = 2  # INTRANS
            info = Info()
        with self.assertRaises(RuntimeError):
            handoff.core_view(InTxConn(), 10)
        with self.assertRaises(RuntimeError):
            handoff.reconcile_discrepancies(InTxConn(), 10, "pitchapi", [], t0)

        # P2-10: Canonical fallback public_id formatting never truncates 8-digit IDs!
        self.assertEqual(link._format_fallback_id("t", 12345678), "t_v12345678")
        self.assertEqual(link._format_fallback_id("p", 7), "p_v0000007")

        # P2-13: Settled match handoff throttles core_view() to once per 30s!
        core_calls = [0]
        class DummyConn:
            def execute(self, sql, params=None):
                core_calls[0] += 1
                class C:
                    def fetchone(self):
                        return ("finished", 1, 0, "ok", "ok", 2026, 5, None, None)
                    def fetchall(self):
                        return [(1, 10, 7)]
                return C()
            def transaction(self):
                class T:
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                return T()

        th_store = MemoryStore()
        th_now = {"t": KICKOFF + timedelta(hours=2)}
        th_store.lease(INGESTOR, "o1", (KICKOFF + timedelta(hours=3)).timestamp(), th_now["t"].timestamp())
        th_store.put_state({
            "match": "m_thr001", "match_id": 1, "provider": "pitchapi", "provider_match": "m_thr001",
            "home_name": "H", "away_name": "A", "home_team": "t_1", "away_team": "t_2",
            "kickoff_at": _iso(KICKOFF), "status": "finished", "live_finalized": True, "forced_finish": True,
            "core_complete_at": _iso(KICKOFF + timedelta(hours=1, minutes=50)),
            "core_families": ["score", "events", "stats"], "revision": 5,
            "expires_at": int((KICKOFF + timedelta(hours=25)).timestamp()),
            "children_expires_at": int((KICKOFF + timedelta(hours=25)).timestamp()),
        })
        from vega.live.adapters import LiveAdapter as _LA
        class IdleAd(_LA):
            name = "pitchapi"
            provider = "pitchapi"
            def fixtures(self, start, end): return []
            def poll(self, fixture): return None
        th_ing = Ingestor(DummyConn(), IdleAd(), th_store, MemoryPublisher(), clock=lambda: th_now["t"], owner="o1")
        for s in range(0, 60, 5):
            th_now["t"] = KICKOFF + timedelta(hours=2, seconds=s)
            th_ing.hand_over(th_store.get_state("m_thr001"), th_now["t"])
        self.assertLessEqual(core_calls[0], 4, f"settled match handoff should throttle to <=1/30s, made {core_calls[0]} SQL calls")

    def test_R3_P1_P2_remediation_contracts(self):
        """Round 3 Fable + Astra P1/P2 reproducers (written BEFORE Round 3 production fixes per AGENTS.md)."""
        import boto3
        from botocore.exceptions import ClientError
        import psycopg
        from unittest.mock import patch
        from vega import store as core_store, worker as core_worker
        from vega.live import handoff, ingestor as ing_mod, ingestor as ing_mod
        from vega.live.adapters import LiveAdapter
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor, ScheduleGuard
        from vega.live.model import Fixture, LiveError, Snapshot
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter, normalize_live_snapshot
        from vega.live.store import DynamoStore, INGESTOR, LeaseLostError, MatchFenceError, MemoryStore
        from vega.pitchapi import PitchClient

        # --- Astra P1-01: Interrupted 104-card staged write + next 1-0 poll with events=[] MUST NOT publish 90/104 cards! ---
        mem_stg = MemoryStore()
        mem_stg.lease(INGESTOR, "o-stg", (KICKOFF + timedelta(hours=2)).timestamp(), KICKOFF.timestamp())
        init_st = {
            "match": "m_p10101", "match_id": 101, "provider": "pitchapi", "provider_match": "m_p10101",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "home_score": 0, "away_score": 0,
            "revision": 0, "generation": 10, "core_families": [], "lease_owner": "o-stg",
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        }
        mem_stg.put_state(init_st, owner="o-stg", now=KICKOFF.timestamp())

        # Simulate crash on tx 2 of a 104-card write on MemoryStore by wrapping write_round / inspecting staged write.
        client_stg = boto3.client("dynamodb", region_name="us-east-2", aws_access_key_id="x", aws_secret_access_key="y")
        dstore_stg = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=client_stg)
        tx_calls = []

        def fail_second_tx(**kwargs):
            tx_calls.append(kwargs["TransactItems"])
            if len(tx_calls) == 2:
                raise ClientError(
                    {"Error": {"Code": "TransactionCanceledException", "Message": "throttled"},
                     "CancellationReasons": [{"Code": "None"}, {"Code": "ProvisionedThroughputExceeded"}]},
                    "TransactWriteItems",
                )
            return {}

        client_stg.transact_write_items = fail_second_tx
        cards_104 = [
            {"match": "m_p10101", "seq": i, "revision": 1, "generation": 11, "event_type": "yellow_card",
             "minute": 1 + (i % 40), "team_id": "t_lyon01", "player_name": f"P{i}", "is_cancelled": False,
             "expires_at": init_st["expires_at"]}
            for i in range(1, 105)
        ]
        with self.assertRaises(ClientError):
            dstore_stg.write_round(
                {**init_st, "revision": 1, "generation": 11, "home_score": 0},
                cards_104, [], owner="o-stg", prev_revision=0, now=KICKOFF.timestamp(), prev_state=init_st,
            )
        # Reconstruct tx 1 into MemoryStore as the crashed state!
        tx1 = tx_calls[0]
        from boto3.dynamodb.types import TypeDeserializer
        deser = TypeDeserializer()
        def _unddb(raw_item):
            from vega.live.store import _plain
            return _plain({k: deser.deserialize(v) for k, v in raw_item.items()})
        for op in tx1:
            if "Put" in op:
                tbl = op["Put"]["TableName"]
                doc = _unddb(op["Put"]["Item"])
                if tbl == "s":
                    mem_stg.tables["state"][doc["match"]] = doc
                elif tbl == "e":
                    mem_stg.tables["events"][(doc["match"], doc["seq"])] = doc
        crashed_st = mem_stg.get_state("m_p10101")
        self.assertTrue(crashed_st.get("staging"), "interrupted multi-chunk write must stay staging=True")
        self.assertIsNotNone(crashed_st.get("staging_manifest"), "staging parent must record staging_manifest")
        self.assertIsInstance(crashed_st.get("staging_generation"), int)
        self.assertGreater(crashed_st["staging_generation"], crashed_st["generation"])
        if NODE:
            res503 = _run_live_mjs(
                crashed_st, mem_stg.events("m_p10101"), mem_stg.stats("m_p10101"),
                path="/live/matches/m_p10101", now_ms=int((KICKOFF + timedelta(minutes=5)).timestamp() * 1000),
                config={"provider": "pitchapi", "exposure": "public"},
            )
            self.assertEqual(res503["status"], 503, "interrupted staged snapshot must return 503")
        # Next newer 1-0 poll with events=[] recovers cleanly into a NEW generation > staging_generation with 0 events (NEVER 90/104!).
        class StubAd(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            explicit_cancellations = False
            def fixtures(self, start, end): return []
            def poll(self, fixture): return None
        ing_stg = Ingestor(None, StubAd(), mem_stg, MemoryPublisher(), clock=lambda: KICKOFF + timedelta(minutes=6), owner="o-stg")
        ing_stg._has_ingestor_lease = True
        ing_stg._apply_snapshot(
            mem_stg.get_state("m_p10101"),
            Snapshot(status="in_play", minute=10, minute_added=None, period="first_half", home_score=1, away_score=0,
                     events=(), stats=(), is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=6)),
            KICKOFF + timedelta(minutes=6),
        )
        recovered = mem_stg.get_state("m_p10101")
        self.assertFalse(recovered.get("staging"))
        self.assertGreater(recovered["generation"], crashed_st["staging_generation"], "recovery must advance generation past crashed staging_generation")
        if NODE:
            res200 = _run_live_mjs(
                recovered, mem_stg.events("m_p10101"), mem_stg.stats("m_p10101"),
                path="/live/matches/m_p10101", now_ms=int((KICKOFF + timedelta(minutes=6)).timestamp() * 1000),
                config={"provider": "pitchapi", "exposure": "public"},
            )
            self.assertEqual(res200["status"], 200)
            body200 = json.loads(res200["text"])
            self.assertEqual(len(body200["events"]), 0, f"MUST NOT leak 90 partial staged events, got {len(body200['events'])}")

        # --- Fable P1-1 / Astra P1-04 + Fable P2-2 + Fable P2-6: 2-owner stranded expiry repair & MatchFenceError isolation ---
        mem_exp = MemoryStore()
        t_start = KICKOFF + timedelta(hours=2)
        mem_exp.lease(INGESTOR, "proc-1", (t_start + timedelta(seconds=60)).timestamp(), t_start.timestamp())
        exp_72h = int((KICKOFF + timedelta(hours=72)).timestamp())
        exp_26h = int((KICKOFF + timedelta(hours=26)).timestamp())
        mem_exp.put_state({
            "match": "m_done01", "match_id": 1, "provider": "pitchapi", "provider_match": "m_done01",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "finished", "live_finalized": True, "forced_finish": True,
            "core_complete_at": _iso(t_start), "core_families": ["score", "events", "stats"],
            "revision": 3, "generation": 1, "lease_owner": "proc-1", "lease_until": int((t_start + timedelta(seconds=30)).timestamp()),
            "expires_at": exp_72h, "children_expires_at": exp_26h,
        }, owner="proc-1", now=t_start.timestamp())
        mem_exp.tables["events"][("m_done01", 1)] = {
            "match": "m_done01", "seq": 1, "revision": 2, "generation": 1, "event_type": "goal", "minute": 10, "expires_at": exp_26h,
        }
        mem_exp.put_state({
            "match": "m_live02", "match_id": 2, "provider": "pitchapi", "provider_match": "m_live02",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "revision": 1, "generation": 1, "core_families": [],
            "expires_at": exp_72h, "children_expires_at": exp_72h,
        }, owner="proc-1", now=t_start.timestamp())
        mem_exp.release_lease(INGESTOR, "proc-1")
        # Fable P2-2: proc-2 starts 10s later (while proc-1's match lease on m_done01 is STILL active for 20s more!)
        # -> proc-2 MUST defer m_done01 cleanly WITHOUT raising LeaseLostError AND still poll m_live02!
        polled_live = []
        class TwoMatchAd(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            explicit_cancellations = False
            def fixtures(self, start, end): return []
            def poll(self, fixture):
                polled_live.append(fixture.key)
                return None
        t_soon = t_start + timedelta(seconds=10)
        ing_p2 = Ingestor(None, TwoMatchAd(), mem_exp, MemoryPublisher(), clock=lambda: t_soon, owner="proc-2")
        ing_p2.step()  # Must NOT raise LeaseLostError!
        self.assertEqual(polled_live, ["m_live02"], "active sibling match MUST be polled even while another match lease is held")
        # Fable P1-1 / Astra P1-04: at +120s (after proc-1's match lease expired), proc-2 repairs m_done01's stranded expiry!
        t_later = t_start + timedelta(seconds=120)
        ing_p2.clock = lambda: t_later
        ing_p2.step()
        repaired = mem_exp.get_state("m_done01")
        self.assertEqual(repaired["expires_at"], repaired["children_expires_at"])
        self.assertLess(repaired["expires_at"], exp_72h, "replacement owner proc-2 must finish stranded expiry propagation")
        self.assertEqual(repaired["lease_owner"], "proc-2")
        # Fable P2-6: MemoryStore vs DynamoStore fence parity: touch_watermarks returns False on owner mismatch;
        # write_round & set_expiry raise MatchFenceError (NOT LeaseLostError) on match owner/revision mismatch!
        mem_exp.lease(INGESTOR, "proc-3", (t_later + timedelta(seconds=120)).timestamp(), (t_later + timedelta(seconds=70)).timestamp())
        self.assertFalse(mem_exp.touch_watermarks("m_done01", {"last_contact_at": _iso(t_later)}, owner="proc-3", now=(t_later + timedelta(seconds=70)).timestamp()))
        with self.assertRaises(MatchFenceError):
            mem_exp.set_expiry("m_done01", exp_26h, owner="proc-3", now=(t_later + timedelta(seconds=70)).timestamp(), state_revision=3)
        with self.assertRaises(MatchFenceError):
            mem_exp.write_round(repaired, [], [], owner="proc-3", prev_revision=3, now=(t_later + timedelta(seconds=70)).timestamp())
        # Global INGESTOR loss STILL raises LeaseLostError!
        with self.assertRaises(LeaseLostError):
            mem_exp.write_round(repaired, [], [], owner="proc-2", prev_revision=3, now=(t_later + timedelta(seconds=70)).timestamp())

        # --- Astra P1-05: Timed-out poll_batch tracks inflight across rounds, doesn't double-charge, drains control responses! ---
        gate = threading.Event()
        started_calls = []
        def blocked_quota_transport(req, timeout):
            started_calls.append(req.full_url)
            gate.wait(timeout=5.0)
            return 429, {"Retry-After": "1800"}, json.dumps({"error": {"code": "DAILY_QUOTA_EXCEEDED"}}).encode()
        st_p5 = MemoryStore()
        now_p5 = {"t": KICKOFF}
        ad_p5 = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=blocked_quota_transport),
            store=st_p5, clock=lambda: now_p5["t"], daily_budget=100, max_rpm=50, max_workers=4,
        )
        pairs_p5 = [
            ({"match": f"m_blk00{i}", "provider_match": f"m_blk00{i}"}, Fixture(f"m_blk00{i}", KICKOFF, "H", "A"))
            for i in range(1, 9)
        ]
        try:
            with patch("vega.live.pitchapi_adapter.ROUND_FETCH_BUDGET_SECONDS", 0.12):
                r1 = ad_p5.poll_batch(pairs_p5[:4], now_p5["t"])
                r2 = ad_p5.poll_batch(pairs_p5[4:], now_p5["t"])
            self.assertEqual((r1, r2), ([], []))
            self.assertEqual(len(started_calls), 4, "must only submit into 4 available worker slots")
            day_row = st_p5.get_daily_quota(now_p5["t"].strftime("%Y-%m-%d"))
            self.assertEqual(day_row["live_calls"], 4, "must NOT charge queued work when worker slots are full (4 not 8)")
            # Release blocked responses -> next drain processes DAILY_QUOTA_EXCEEDED and sets durable account embargo!
            gate.set()
            deadline = time.monotonic() + 3.0
            while ad_p5._inflight and time.monotonic() < deadline:
                ad_p5.drain_inflight()
                time.sleep(0.02)
            acct_p5 = st_p5.get_quota_account()
            self.assertIsNotNone(acct_p5, "control response from timed-out batch must persist quota#account embargo")
            self.assertGreater(acct_p5.get("provider_paused_until", 0), now_p5["t"].timestamp())
            self.assertFalse(ad_p5._admit_call("m_next01", now_p5["t"] + timedelta(seconds=5)))
        finally:
            gate.set()
            ad_p5.close()

        # --- Astra P1-06: Failed 503 LIVE_UNAVAILABLE persists last_polled_at BEFORE HTTP start -> restart 1s later enforces 10s floor! ---
        st_p6 = MemoryStore()
        st_p6.lease(INGESTOR, "o-p6-1", (KICKOFF + timedelta(hours=1)).timestamp(), KICKOFF.timestamp())
        st_p6.put_state({
            "match": "m_f50301", "match_id": 6, "provider": "pitchapi", "provider_match": "m_f50301",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "revision": 1, "generation": 1, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        }, owner="o-p6-1", now=KICKOFF.timestamp())
        p6_starts = []
        def fail_503(req, timeout):
            p6_starts.append(req.full_url)
            return 503, {}, json.dumps({"error": {"code": "LIVE_UNAVAILABLE"}}).encode()
        ad_p6_1 = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=fail_503), store=st_p6, clock=lambda: KICKOFF + timedelta(minutes=1), daily_budget=0)
        ing_p6_1 = Ingestor(None, ad_p6_1, st_p6, MemoryPublisher(), clock=lambda: KICKOFF + timedelta(minutes=1), owner="o-p6-1")
        ing_p6_1._has_ingestor_lease = True
        ing_p6_1.step()
        ad_p6_1.close()
        self.assertEqual(len(p6_starts), 1)
        self.assertIsNotNone(st_p6.get_state("m_f50301").get("last_polled_at"), "last_polled_at must persist even on 503 failure")
        st_p6.release_lease(INGESTOR, "o-p6-1")
        st_p6.release_lease("m_f50301", "o-p6-1")
        # Fresh owner 1s later against same store -> MUST respect 10s floor (0 HTTP starts)!
        ad_p6_2 = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=fail_503), store=st_p6, clock=lambda: KICKOFF + timedelta(minutes=1, seconds=1), daily_budget=0)
        ing_p6_2 = Ingestor(None, ad_p6_2, st_p6, MemoryPublisher(), clock=lambda: KICKOFF + timedelta(minutes=1, seconds=1), owner="o-p6-2")
        ing_p6_2.step()
        ad_p6_2.close()
        self.assertEqual(len(p6_starts), 1, "fresh owner 1s after failed 503 MUST enforce restart-safe 10s floor")

        # --- Astra P1-07: Interrupted write between quota#account and quota#utc#day preserves account embargo across midnight! ---
        client_q = boto3.client("dynamodb", region_name="us-east-2", aws_access_key_id="x", aws_secret_access_key="y")
        dstore_q = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=client_q)
        written_keys = []
        def fail_second_update(**kwargs):
            k = kwargs["Key"]["match"]["S"]
            written_keys.append(k)
            if len(written_keys) == 2:
                raise RuntimeError("transient network drop between writes")
            return {"Attributes": {"match": {"S": k}, "provider_paused_until": {"N": str(int(t_mid_pause))}}}
        t_2355 = datetime(2026, 12, 1, 23, 55, tzinfo=timezone.utc)
        t_mid_pause = (t_2355 + timedelta(seconds=600)).timestamp()
        client_q.update_item = fail_second_update
        with self.assertRaises(RuntimeError):
            dstore_q.record_provider_quota("2026-12-01", remaining=1, reset_at=t_mid_pause, limit=15000, now=t_2355.timestamp(), paused_until=t_mid_pause)
        self.assertEqual(written_keys[0], "quota#account", "account embargo MUST be durably written BEFORE UTC-day telemetry")

        # --- Astra P1-08: Same-wave 3x403 followed by 200 clears plan breaker (order-independent)! ---
        now_p8 = KICKOFF + timedelta(minutes=10)
        ad_p8 = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda r, t: (200, {}, b"{}")), clock=lambda: now_p8, daily_budget=0)
        try:
            # Wave returns 3 distinct current-season 403s BEFORE 1 healthy current-season 200!
            order = {"m_403001": 0.0, "m_403002": 0.0, "m_403003": 0.0, "m_ok0004": 0.05}
            def wave_transport(req, timeout):
                mid = req.full_url.split("/matches/")[1].split("/")[0]
                time.sleep(order[mid])
                if mid.startswith("m_403"):
                    return 403, {}, json.dumps({"error": {"code": "PLAN_UPGRADE_REQUIRED"}}).encode()
                return 200, {}, json.dumps({"data": _snap_payload(mid, fetched_at=now_p8)}).encode()
            ad_p8._client._transport = wave_transport
            p8_pairs = [
                ({"match": k, "provider_match": k}, Fixture(k, KICKOFF, "H", "A", match_id=idx, is_current_season=True))
                for idx, k in enumerate(("m_403001", "m_403002", "m_403003", "m_ok0004"), start=1)
            ]
            ad_p8.poll_batch(p8_pairs, now_p8)
            self.assertIsNone(ad_p8._plan_breaker_until, "healthy current-season 200 in same wave must prevent/clear 15m plan breaker")
            self.assertTrue(ad_p8._admit_call("m_next05", now_p8 + timedelta(seconds=2)))
        finally:
            ad_p8.close()

        # --- Astra P1-09: ScheduleGuard ECS metadata retry/fail-closed + latched _should_stop stops commits & publishes! ---
        meta_calls = [0]
        def failing_meta():
            meta_calls[0] += 1
            return None
        class SchedRev2:
            def get_schedule(self, Name):
                return {"State": "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:2"}}}
        with patch.dict(os.environ, {"ECS_CONTAINER_METADATA_URI_V4": "http://169.254.170.2/v4/test"}):
            g_ecs = ScheduleGuard("vega-v2-live-ingestor", client=SchedRev2(), interval=30.0, metadata_fn=failing_meta)
            self.assertIsNone(g_ecs._initial_td_id, "ECS ScheduleGuard must NOT adopt schedule target when metadata failed")
            r_a = g_ecs.check(KICKOFF)
            r_b = g_ecs.check(KICKOFF + timedelta(seconds=31))
            r_c = g_ecs.check(KICKOFF + timedelta(seconds=62))
            self.assertGreaterEqual(meta_calls[0], 3, "ECS metadata read must be retried on check()")
            self.assertIn("schedule_metadata_failed", (r_a, r_b, r_c), "persistent ECS metadata failure must fail closed")
        # Latched _should_stop after wave-2 disable -> 0 commits and 0 publishes!
        st_p9 = MemoryStore()
        pub_p9 = MemoryPublisher()
        for i in range(1, 3):
            st_p9.put_state({
                "match": f"m_lat00{i}", "match_id": 90 + i, "provider": "pitchapi", "provider_match": f"m_lat00{i}",
                "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
                "kickoff_at": _iso(KICKOFF), "status": "in_play", "revision": 0, "generation": 1, "core_families": [],
                "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
            })
        sched_calls = [0]
        class DisableOnSecondWave:
            def get_schedule(self, Name):
                sched_calls[0] += 1
                return {"State": "DISABLED" if sched_calls[0] >= 2 else "ENABLED",
                        "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-live:1"}}}
        g_lat = ScheduleGuard("vega-v2-live-ingestor", client=DisableOnSecondWave(), interval=0.0, initial_task_def_arn="vega-v2-live:1")
        ad_p9 = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0,
                               transport=lambda r, t: (200, {}, json.dumps({"data": _snap_payload(r.full_url.split("/matches/")[1].split("/")[0], score_home=1, fetched_at=KICKOFF)}).encode())),
            store=st_p9, clock=lambda: KICKOFF, daily_budget=0, max_workers=1,
        )
        try:
            ing_p9 = Ingestor(None, ad_p9, st_p9, pub_p9, clock=lambda: KICKOFF, owner="o-p9", schedule_guard=g_lat)
            ing_p9.step()
            self.assertEqual(ing_p9.stop_reason, "schedule_disabled")
            self.assertEqual(len(pub_p9.sent), 0, "latched schedule_disabled must prevent ALL subsequent publishes")
            self.assertEqual(st_p9.get_state("m_lat001")["revision"], 0, "latched schedule_disabled must prevent ALL subsequent commits")
            self.assertEqual(st_p9.get_state("m_lat002")["revision"], 0)
        finally:
            ad_p9.close()

        # --- Astra P1-11: Close brace (10'/13'), lagging ledger (10'/80'), anonymous 48' -> attributed 45+3'! ---
        def _mk_reconcile_ing(match_key):
            ms = MemoryStore()
            ms.put_state({
                "match": match_key, "match_id": 111, "provider": "pitchapi", "provider_match": match_key,
                "home_name": "OL", "away_name": "PSG", "home_team": "t_lyon01", "away_team": "t_psg001",
                "kickoff_at": _iso(KICKOFF), "status": "in_play", "home_score": 0, "away_score": 0,
                "revision": 0, "generation": 1, "core_families": [],
                "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
            })
            return ms, Ingestor(None, StubAd(), ms, MemoryPublisher(), clock=lambda: KICKOFF, owner="o-rec")

        from vega.live.model import Event as _Ev
        def _goal(minute, player_name, *, added=None, period="first_half"):
            return _Ev(provider_event_id=f"e:{minute}:{added}:{player_name}", event_type="goal", side="home", minute=minute, minute_added=added, period=period, player_name=player_name)

        # 11a. Close brace: 10' at 1-0 -> only 13' at 2-0 -> both [10', 13'] -> seq 1 = 10', seq 2 = 13'!
        ms_brace, ing_brace = _mk_reconcile_ing("m_brc001")
        for idx, (sh, evs) in enumerate([
            (1, (_goal(10, "A. Striker"),)),
            (2, (_goal(13, "A. Striker"),)),
            (2, (_goal(10, "A. Striker"), _goal(13, "A. Striker"))),
        ], start=1):
            t = KICKOFF + timedelta(minutes=10 + idx)
            ing_brace._apply_snapshot(ms_brace.get_state("m_brc001"), Snapshot("in_play", 13, None, "first_half", sh, 0, evs, (), is_live=True, is_stale=False, fetched_at=t), t)
        self.assertEqual([(e["seq"], e["minute"]) for e in ms_brace.events("m_brc001") if not e.get("removed")], [(1, 10), (2, 13)])

        # 11b. Lagging ledger: 10' at 1-0 -> [10'] at 2-0 -> [80'] at 2-0 -> [10', 80'] -> seq 1 = 10', seq 2 = 80'!
        ms_lag, ing_lag = _mk_reconcile_ing("m_lag001")
        for idx, (sh, evs) in enumerate([
            (1, (_goal(10, "A. Striker"),)),
            (2, (_goal(10, "A. Striker"),)),
            (2, (_goal(80, "A. Striker", period="second_half"),)),
            (2, (_goal(10, "A. Striker"), _goal(80, "A. Striker", period="second_half"))),
        ], start=1):
            t = KICKOFF + timedelta(minutes=10 + idx)
            ing_lag._apply_snapshot(ms_lag.get_state("m_lag001"), Snapshot("in_play", 80, None, "second_half", sh, 0, evs, (), is_live=True, is_stale=False, fetched_at=t), t)
        self.assertEqual([(e["seq"], e["minute"]) for e in ms_lag.events("m_lag001") if not e.get("removed")], [(1, 10), (2, 80)])

        # 11c. Anonymous 48' corrected to attributed 45+3' -> preserves seq 1!
        ms_anon, ing_anon = _mk_reconcile_ing("m_ano001")
        ing_anon._apply_snapshot(ms_anon.get_state("m_ano001"), Snapshot("in_play", 48, None, "first_half", 1, 0, (_goal(48, None, period=None),), (), is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=48)), KICKOFF + timedelta(minutes=48))
        ing_anon._apply_snapshot(ms_anon.get_state("m_ano001"), Snapshot("in_play", 45, 3, "first_half", 1, 0, (_goal(45, "A. Striker", added=3, period="first_half"),), (), is_live=True, is_stale=False, fetched_at=KICKOFF + timedelta(minutes=49)), KICKOFF + timedelta(minutes=49))
        anon_evs = [e for e in ms_anon.events("m_ano001") if not e.get("removed")]
        self.assertEqual([(e["seq"], e["minute"], e["minute_added"], e["player_name"]) for e in anon_evs], [(1, 45, 3, "A. Striker")])

        # --- Astra P1-12: Partial ledger alternating [A]/[B] at 1-0 MUST NOT reinstate cancelled B or tombstone A! ---
        ms_p12, ing_p12 = _mk_reconcile_ing("m_p12001")
        ev_a = _goal(10, "Player A", period="first_half")
        ev_b = _goal(75, "Player B", period="second_half")
        for idx, (sh, evs) in enumerate([
            (2, (ev_a, ev_b)),
            (1, (ev_a,)),       # VAR cancels B (seq 2)
            (1, (ev_b,)),       # Partial noisy frame at SAME score 1-0 with only B -> MUST NOT reinstate B or tombstone A!
            (1, (ev_a,)),
            (1, (ev_b,)),
        ], start=1):
            t = KICKOFF + timedelta(minutes=75 + idx)
            ing_p12._apply_snapshot(ms_p12.get_state("m_p12001"), Snapshot("in_play", 78, None, "second_half", sh, 0, evs, (), is_live=True, is_stale=False, fetched_at=t), t)
        p12_evs = ms_p12.events("m_p12001")
        self.assertEqual(len(p12_evs), 2, f"no seq 3/4 should be created: {p12_evs}")
        self.assertEqual([(e["seq"], e["player_name"], bool(e.get("is_cancelled")), bool(e.get("removed"))) for e in p12_evs],
                         [(1, "Player A", False, False), (2, "Player B", True, False)])
        # Genuine score increase 2-0 [A, B] reinstates B (seq 2)!
        t_rev = KICKOFF + timedelta(minutes=85)
        ing_p12._apply_snapshot(ms_p12.get_state("m_p12001"), Snapshot("in_play", 85, None, "second_half", 2, 0, (ev_a, ev_b), (), is_live=True, is_stale=False, fetched_at=t_rev), t_rev)
        self.assertEqual([(e["seq"], bool(e.get("is_cancelled"))) for e in ms_p12.events("m_p12001")], [(1, False), (2, False)])

        # --- Astra P1-13: Missing or null `live` flag MUST be rejected with INVALID_LIVE_FLAG! ---
        fix_p13 = Fixture("m_p13001", KICKOFF, "H", "A")
        raw_absent = _snap_payload("m_p13001", status="finished", fetched_at=KICKOFF)
        del raw_absent["live"]
        with self.assertRaisesRegex(LiveError, "INVALID_LIVE_FLAG"):
            normalize_live_snapshot(raw_absent, fix_p13)
        raw_null = _snap_payload("m_p13001", status="finished", live=None, fetched_at=KICKOFF)
        with self.assertRaisesRegex(LiveError, "INVALID_LIVE_FLAG"):
            normalize_live_snapshot(raw_null, fix_p13)

        # --- Astra P1-14 / Fable P2-1: Core `suspended` is NOT settled! ---
        self.assertNotIn("suspended", handoff.SETTLED_STATUSES)
        self.assertFalse(handoff.is_settled({"status": "suspended", "score": None, "events": False, "stats": False, "events_status": None, "stats_status": None}))

        # --- Astra P1-15 / Fable P2-4: Per-fixture QueryCanceled isolates healthy sibling; track() timeout advances _last_track_at! ---
        class CancelOneConn:
            autocommit = True
            def execute(self, sql, params=None):
                if params and "t_slow01" in params:
                    raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")
                class R:
                    def fetchone(self): return None
                    def fetchall(self): return []
                return R()
        ad_p15 = PitchApiLiveAdapter(
            client=PitchClient(
                "pk_test_123456", interval=0, retries=0,
                transport=lambda req, t: (
                    200, {},
                    json.dumps({"data": _snap_payload(
                        req.full_url.split("/matches/")[1].split("/")[0],
                        home_id="t_slow01" if "m_bad001" in req.full_url else "t_lyon01",
                        score_home=1, fetched_at=KICKOFF + timedelta(minutes=5),
                    )}).encode(),
                ),
            ),
            conn=CancelOneConn(), clock=lambda: KICKOFF + timedelta(minutes=5), daily_budget=0,
        )
        try:
            res_p15 = ad_p15.poll_batch([
                ({"match": "m_bad001", "provider_match": "m_bad001"}, Fixture("m_bad001", KICKOFF, "H", "A", home_canon_id=1, away_canon_id=2)),
                ({"match": "m_ok0002", "provider_match": "m_ok0002"}, Fixture("m_ok0002", KICKOFF, "H", "A", home_canon_id=1, away_canon_id=2)),
            ], KICKOFF + timedelta(minutes=5))
            by_m = {st["match"]: (snap, err) for st, snap, err in res_p15}
            self.assertIsInstance(by_m["m_bad001"][1], psycopg.errors.QueryCanceled)
            self.assertIsNotNone(by_m["m_ok0002"][0], "healthy sibling fixture MUST still normalize & commit on sibling QueryCanceled")
        finally:
            ad_p15.close()
        # Fable P2-4: QueryCanceled during track() logs db_query_timeout, advances _last_track_at, and STILL polls cached active match!
        tr_polls = []
        class SlowTrackAd(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            def fixtures(self, start, end):
                raise psycopg.errors.QueryCanceled("track query timeout")
            def poll(self, fixture):
                tr_polls.append(fixture.key)
                return None
        st_tr = MemoryStore()
        st_tr.put_state({
            "match": "m_tr0001", "match_id": 15, "provider": "pitchapi", "provider_match": "m_tr0001",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "revision": 1, "generation": 1, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        tr_logs = []
        ing_tr = Ingestor(None, SlowTrackAd(), st_tr, MemoryPublisher(), clock=lambda: KICKOFF + timedelta(minutes=5), log=tr_logs.append, owner="o-tr")
        ing_tr.step()
        self.assertEqual(tr_polls, ["m_tr0001"], "cached active match MUST still be polled when track() times out")
        self.assertIsNotNone(ing_tr._last_track_at, "_last_track_at must advance after track() QueryCanceled to bound retries")
        self.assertTrue(any("outcome=db_query_timeout" in l for l in tr_logs))

        # --- Astra P2-02 + P2-08: store.connect in full-deploy-routed store.py & preserves DSN options! ---
        self.assertIs(core_worker.connect, core_store.connect)
        sys.path.insert(0, str(REPO / "infra/aws"))
        import deploy_components
        self.assertEqual(deploy_components.classify_path("backend/vega/store.py", deploy_components.worker_patterns(REPO)), {"all"})
        captured_opts = []
        with patch.object(core_store.psycopg, "connect", side_effect=lambda dsn, **kw: captured_opts.append((dsn, kw)) or object()):
            ing_mod._connect_live_db("postgresql://u:p@db.example/vega_v2?sslmode=verify-full&options=-c%20lock_timeout%3D2500")
        self.assertEqual(len(captured_opts), 1)
        merged_opt = captured_opts[0][1]["options"]
        self.assertIn("lock_timeout=2500", merged_opt, "DSN-level PostgreSQL options must be preserved")
        self.assertIn("statement_timeout=5000", merged_opt, "live statement_timeout must be appended")

        # --- Astra P2-03: DynamoStore.set_expiry() packs child updates by BOTH byte size and item count! ---
        client_exp = boto3.client("dynamodb", region_name="us-east-2", aws_access_key_id="x", aws_secret_access_key="y")
        dstore_exp = DynamoStore({"state": "s", "events": "e", "stats": "t"}, client=client_exp)
        exp_txs = []
        client_exp.transact_write_items = lambda **kw: exp_txs.append(kw["TransactItems"]) or {}
        heavy_91 = [
            {"match": "m_exp001", "seq": i, "revision": 2, "generation": 1, "event_type": "yellow_card", "player_name": "Y" * 48_000, "expires_at": 9000}
            for i in range(1, 92)
        ]
        dstore_exp.set_expiry("m_exp001", 3000, owner="o1", now=100, events=heavy_91, stats=[], state_revision=2)
        # Child update transactions (all except final StateTable update) must be split into >= 2 byte-bounded transactions!
        self.assertGreaterEqual(len(exp_txs) - 1, 2, "91 x 48KB set_expiry must split child updates by stored item bytes")

        # --- Astra P2-06: Retired & out-of-scope in_play matches MUST NOT inflate MaxFreshnessAgeSeconds EMF! ---
        st_emf = MemoryStore()
        now_emf = KICKOFF + timedelta(minutes=30)
        st_emf.put_state({
            "match": "m_fresh1", "match_id": 201, "provider": "pitchapi", "provider_match": "m_fresh1",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "revision": 1, "generation": 1, "core_families": [],
            "last_fresh_at": _iso(now_emf - timedelta(seconds=5)), "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_emf.put_state({
            "match": "m_ret099", "match_id": 202, "provider": "pitchapi", "provider_match": "m_ret099",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "revision": 1, "generation": 1, "core_families": [],
            "key_retired": True, "last_fresh_at": _iso(now_emf - timedelta(seconds=600)),
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        emf_logs = []
        with patch.dict(os.environ, {"VEGA_EMF_METRICS": "1"}):
            ing_emf = Ingestor(None, StubAd(), st_emf, MemoryPublisher(), clock=lambda: now_emf, log=emf_logs.append, owner="o-emf")
            ing_emf.step()
        emf_docs = [json.loads(l) for l in emf_logs if l.startswith("{") and "MaxFreshnessAgeSeconds" in l]
        self.assertEqual(len(emf_docs), 1)
        self.assertLessEqual(emf_docs[0]["MaxFreshnessAgeSeconds"], 10, "retired/out-of-scope match must be excluded from MaxFreshnessAgeSeconds")

        # --- Astra P2-07: Concurrent PitchClient threads reserve distinct local interval slots! ---
        fake_mono = {"t": 0.0}
        mono_lock = threading.Lock()
        dispatched_at = []
        def fake_wait(s):
            with mono_lock:
                fake_mono["t"] += s
        def slot_transport(req, timeout):
            with mono_lock:
                dispatched_at.append(round(fake_mono["t"], 2))
            return 200, {}, json.dumps({"data": {}}).encode()
        pc = PitchClient("pk_test_123456", interval=1.0, retries=0, transport=slot_transport)
        pc._clock = lambda: fake_mono["t"]
        pc._wait = fake_wait
        barrier = threading.Barrier(3)
        def worker_call():
            barrier.wait()
            pc.fetch("/matches/m_slot01/live")
        threads = [threading.Thread(target=worker_call) for _ in range(3)]
        for th in threads: th.start()
        for th in threads: th.join(timeout=5)
        self.assertEqual(len(set(dispatched_at)), 3, f"concurrent local-interval callers must get distinct slots, got {dispatched_at}")

        # --- Astra P2-09: live.yaml enforces exact bounded whole-integer AllowedPattern for all 4 live numeric params! ---
        live_yaml = (REPO / "infra/aws/live.yaml").read_text()
        for param_name, lo, hi in (
            ("LivePollInterval", 10, 300),
            ("LiveMaxRpm", 1, 550),
            ("LiveDailyBudget", 0, 15000),
            ("LiveQuotaReserve", 500, 12000),
        ):
            m_pat = re.search(rf"  {param_name}:.*?AllowedPattern:\s*'([^']+)'", live_yaml)
            self.assertIsNotNone(m_pat, f"{param_name} must define whole-integer AllowedPattern in live.yaml")
            rx = re.compile(m_pat.group(1))
            for bad in ("", "-1", "12.5", "550.5", "015", "00", str(lo - 1), str(hi + 1)):
                self.assertIsNone(rx.fullmatch(bad), f"{param_name} pattern must reject {bad!r}")
            for good in (str(lo), str(hi), str((lo + hi) // 2)):
                self.assertIsNotNone(rx.fullmatch(good), f"{param_name} pattern must accept {good!r}")

        # --- Astra P2-11: Ambiguous plain stoppage minutes (48', 93') preserve period=None; explicit 45+3'/90+3' keep exact half! ---
        snap_p11 = normalize_live_snapshot(
            _snap_payload(
                "m_p11001", status="started", live=True, score_home=2, score_away=0,
                events=[
                    {"type": "goal", "minute": 48, "team_id": "t_lyon01", "player": {"name": "A"}},
                    {"type": "goal", "minute": 93, "team_id": "t_lyon01", "player": {"name": "B"}},
                    {"type": "goal", "minute": 45, "added_time": 3, "team_id": "t_lyon01", "player": {"name": "C"}},
                    {"type": "goal", "minute": 90, "added_time": 3, "team_id": "t_lyon01", "player": {"name": "D"}},
                ],
                fetched_at=KICKOFF,
            ),
            Fixture("m_p11001", KICKOFF, "H", "A"),
        )
        by_name = {e.player_name: e.period for e in snap_p11.events}
        self.assertIsNone(by_name["A"], "plain 48' without added/period is ambiguous and must be period=None")
        self.assertIsNone(by_name["B"], "plain 93' without added/period is ambiguous and must be period=None")
        self.assertEqual(by_name["C"], "first_half")
        self.assertEqual(by_name["D"], "second_half")

    def test_R4_P1_P2_remediation_contracts(self):
        """Round 4 Fable + Astra P1/P2 reproducers (written BEFORE Round 4 production fixes per AGENTS.md)."""
        import subprocess
        from botocore.exceptions import ClientError
        from unittest.mock import patch
        from vega.live import handoff, ingestor as ing_mod, ingestor as ing_mod
        from vega.live.adapters import LiveAdapter
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor, ScheduleGuard
        from vega.live.model import Event, Fixture, LiveError, Snapshot, TeamStats
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import INGESTOR, DynamoStore, LeaseLostError, MatchFenceError, MemoryStore
        from vega.pitchapi import PitchClient

        class StubAd(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            explicit_cancellations = False
            def fixtures(self, start, end): return []
            def poll(self, fixture): return None

        # --- 1. Astra P1-01: Interrupted staged write MUST NOT erase previously committed goal on events=[] recovery! ---
        st_p1 = MemoryStore()
        t_p1 = {"now": KICKOFF + timedelta(minutes=20)}
        st_p1.put_state({
            "match": "m_r4p101", "match_id": 101, "provider": "pitchapi", "provider_match": "m_r4p101",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "revision": 0, "generation": 71,
            "core_families": [], "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_p1.lease(INGESTOR, "o-p1", (t_p1["now"] + timedelta(seconds=60)).timestamp(), t_p1["now"].timestamp())
        ing_p1 = Ingestor(None, StubAd(), st_p1, MemoryPublisher(), clock=lambda: t_p1["now"], owner="o-p1")
        ing_p1._has_ingestor_lease = True
        # Commit 1 goal at 1-0 in generation 71.
        ing_p1._apply_snapshot(
            st_p1.get_state("m_r4p101"),
            Snapshot(
                status="in_play", minute=20, home_score=1, away_score=0, is_live=True, is_stale=False,
                fetched_at=t_p1["now"],
                events=(Event("raw:1", "goal", 20, "home", player_name="Lacazette"),),
            ),
            t_p1["now"],
        )
        self.assertEqual(st_p1.get_state("m_r4p101")["revision"], 1)
        self.assertEqual(st_p1.get_state("m_r4p101")["generation"], 71)
        self.assertEqual(len(st_p1.events("m_r4p101")), 1)
        # Now submit that goal + 104 cards (multi-chunk) and interrupt chunk 2!
        orig_wr = st_p1.write_round
        orig_table_events = st_p1.tables["events"]
        put_chunks = [0]
        class FailChunk2Store(MemoryStore):
            pass
        # Wrap MemoryStore.write_round via monkeypatching a chunk hook: fail on second staging tx by intercepting _staging_parent
        t_p1["now"] += timedelta(seconds=15)
        big_events = [Event("raw:1", "goal", 20, "home", player_name="Lacazette")] + [
            Event(f"raw:{i}", "yellow_card", 21, "home", player_name=f"Card{i}") for i in range(2, 106)
        ]
        # Intercept second transaction by failing lease check via before_chunk or table hook after chunk 0 commits.
        tx_seen = [0]
        orig_check = st_p1._check_ingestor_lease
        def fail_second_staging_tx(owner, now_val):
            orig_check(owner, now_val)
            if st_p1.get_state("m_r4p101").get("staging") is True:
                tx_seen[0] += 1
                if tx_seen[0] >= 1:
                    raise RuntimeError("simulated crash before chunk 2")
        st_p1._check_ingestor_lease = fail_second_staging_tx
        with self.assertRaisesRegex(RuntimeError, "simulated crash"):
            ing_p1._apply_snapshot(
                st_p1.get_state("m_r4p101"),
                Snapshot(status="in_play", minute=21, home_score=1, away_score=0, is_live=True, is_stale=False, fetched_at=t_p1["now"], events=tuple(big_events)),
                t_p1["now"],
            )
        st_p1._check_ingestor_lease = orig_check
        self.assertTrue(st_p1.get_state("m_r4p101").get("staging"), "match must be staged after chunk-2 crash")
        # Restart fresh ingestor after lease expiry (cold cache!) and recover with a newer partial events=[] frame at 1-0!
        t_p1["now"] += timedelta(seconds=70)
        self.assertTrue(st_p1.lease(INGESTOR, "o-p1-rec", (t_p1["now"] + timedelta(seconds=60)).timestamp(), t_p1["now"].timestamp()))
        self.assertTrue(st_p1.lease("m_r4p101", "o-p1-rec", (t_p1["now"] + timedelta(seconds=60)).timestamp(), t_p1["now"].timestamp()))
        ing_p1_rec = Ingestor(None, StubAd(), st_p1, MemoryPublisher(), clock=lambda: t_p1["now"], owner="o-p1-rec")
        ing_p1_rec._has_ingestor_lease = True
        ing_p1_rec._apply_snapshot(
            st_p1.get_state("m_r4p101"),
            Snapshot(status="in_play", minute=22, home_score=1, away_score=0, is_live=True, is_stale=False, fetched_at=t_p1["now"], events=()),
            t_p1["now"],
        )
        rec_state = st_p1.get_state("m_r4p101")
        self.assertFalse(rec_state.get("staging"))
        self.assertEqual(rec_state["revision"], 2)
        rec_evs = [e for e in st_p1.events("m_r4p101") if e.get("generation") == rec_state["generation"] and not e.get("removed")]
        self.assertEqual(len(rec_evs), 1, f"Astra P1-01: previously committed 1-0 goal MUST survive interrupted staging + events=[] recovery, got {rec_evs}")
        self.assertEqual(rec_evs[0]["event_type"], "goal")
        self.assertEqual(rec_evs[0]["player_name"], "Lacazette")

        # --- 1b. Claude P2-1: Interrupted staged write during provisional-finish window stays pollable! ---
        ad_c1 = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b'{}')), store=MemoryStore(), clock=lambda: t_p1["now"], daily_budget=0)
        staged_fin = {
            "match": "m_stgfin", "provider_match": "m_stgfin", "kickoff_at": _iso(KICKOFF),
            "status": "finished", "provisional_finished_since": _iso(KICKOFF + timedelta(hours=2)),
            "finished_at": _iso(KICKOFF + timedelta(hours=2)), "live_finalized": True, "staging": True,
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        }
        self.assertTrue(ad_c1.poll_due(staged_fin, KICKOFF + timedelta(hours=3)), "Claude P2-1: staging=True row must stay pollable even after provisional window / live_finalized")
        ad_c1.close()

        # --- 2. Astra P1-02: Rotated provider key recovers even when source row is staging=True! ---
        st_p2 = MemoryStore()
        t_p2 = {"now": KICKOFF + timedelta(minutes=25)}
        st_p2.put_state({
            "match": "m_r4old2", "match_id": 102, "provider": "pitchapi", "provider_match": "m_r4old2",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "home_score": 1, "away_score": 0,
            "revision": 1, "generation": 71, "staging": True, "staging_generation": 72,
            "staging_backup_key": "backup#m_r4old2#71", "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_p2.tables["events"][("backup#m_r4old2#71", 1)] = {
            "match": "backup#m_r4old2#71", "seq": 1, "revision": 1, "generation": 71, "event_type": "goal",
            "minute": 12, "team_id": "t_lyon01", "player_name": "Hero", "is_cancelled": False,
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        }
        # Staged orphan at gen 72 under m_r4old2 MUST NOT leak into rotated m_r4new2!
        st_p2.tables["events"][("m_r4old2", 1)] = {
            "match": "m_r4old2", "seq": 1, "revision": 2, "generation": 72, "event_type": "goal",
            "minute": 12, "team_id": "t_lyon01", "player_name": "Hero", "is_cancelled": False,
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        }
        st_p2.tables["events"][("m_r4old2", 2)] = {
            "match": "m_r4old2", "seq": 2, "revision": 2, "generation": 72, "event_type": "red_card",
            "minute": 24, "team_id": "t_psg001", "player_name": "Orphan", "is_cancelled": False,
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        }
        st_p2.lease(INGESTOR, "o-p2", (t_p2["now"] + timedelta(seconds=60)).timestamp(), t_p2["now"].timestamp())
        polled_p2 = []
        class RotStagedAd(PitchApiLiveAdapter):
            def fixtures(self, start, end, conn=None):
                return [Fixture("m_r4new2", KICKOFF, "H", "A", match_id=102, core_status="in_play")]
            def refresh_tracked(self, conn, match_ids):
                return {102: {"provider_key": "m_r4new2", "status": "in_play", "kickoff_at": KICKOFF, "home_canon_id": None, "away_canon_id": None, "core_source": "pitchapi", "is_neutral": False, "is_current_season": True, "eligible": True}}
        def rot_p2_transport(req, timeout):
            key = req.full_url.split("/matches/")[1].split("/")[0]
            polled_p2.append(key)
            if key == "m_r4old2":
                return 503, {}, json.dumps({"error": {"code": "LIVE_UNAVAILABLE"}}).encode()
            return 200, {}, json.dumps({"data": _snap_payload(key, status="started", live=True, clock={"minute": 26}, score_home=1, score_away=0, events=[{"type": "goal", "minute": 12, "team_id": "t_lyon01", "player": {"name": "Hero"}}], fetched_at=t_p2["now"])}).encode()
        ad_p2 = RotStagedAd(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=rot_p2_transport), store=st_p2, clock=lambda: t_p2["now"], daily_budget=0)
        ing_p2 = Ingestor(object(), ad_p2, st_p2, MemoryPublisher(), clock=lambda: t_p2["now"], owner="o-p2")
        ing_p2._has_ingestor_lease = True
        ing_p2.step()
        ad_p2.close()
        self.assertIsNotNone(st_p2.get_state("m_r4new2"), "Astra P1-02: staged source must rotate to m_r4new2 instead of staying stranded")
        self.assertFalse(st_p2.get_state("m_r4new2").get("staging"))
        self.assertIn("m_r4new2", polled_p2, "new key must be polled")
        self.assertNotIn("m_r4old2", polled_p2, "stranded old key must NOT be polled")
        new2_evs = [e for e in st_p2.events("m_r4new2") if e.get("generation") == st_p2.get_state("m_r4new2")["generation"]]
        self.assertEqual([e["event_type"] for e in new2_evs], ["goal"], "orphan red card from staged gen 72 must not migrate")

        # --- 3. Astra P1-03: close() drains late DAILY_QUOTA_EXCEEDED AND retries failed quota#account write before rollover! ---
        st_p3 = MemoryStore()
        t_p3 = {"now": datetime(2026, 4, 12, 23, 55, 0, tzinfo=timezone.utc)}
        gate_p3 = threading.Event()
        entered_p3 = threading.Event()
        def late_quota_transport(req, timeout):
            entered_p3.set()
            gate_p3.wait(timeout=3.0)
            return 429, {"Retry-After": "7200"}, json.dumps({"error": {"code": "DAILY_QUOTA_EXCEEDED"}}).encode()
        ad_p3 = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=late_quota_transport), store=st_p3, clock=lambda: t_p3["now"], daily_budget=4000, max_workers=1)
        fx_p3 = Fixture("m_r4q001", KICKOFF, "H", "A")
        st_row_p3 = {"match": "m_r4q001", "provider_match": "m_r4q001", "kickoff_at": _iso(KICKOFF), "status": "in_play"}
        with patch("vega.live.pitchapi_adapter.ROUND_FETCH_BUDGET_SECONDS", 0.05):
            ad_p3.poll_batch([(st_row_p3, fx_p3)], t_p3["now"])
        self.assertTrue(entered_p3.wait(timeout=2.0))
        gate_p3.set()
        # Call close() IMMEDIATELY (no subsequent step/drain_inflight) -> MUST drain late DAILY_QUOTA_EXCEEDED and persist quota#account!
        ad_p3.close()
        acct_p3 = st_p3.get_quota_account()
        self.assertIsNotNone(acct_p3, "Astra P1-03: close() must drain late DAILY_QUOTA_EXCEEDED onto quota#account")
        self.assertGreaterEqual(acct_p3.get("provider_paused_until", 0), int((t_p3["now"] + timedelta(seconds=7200)).timestamp()))
        # Part B: Throttle account embargo write at 23:55, restore store, then close() -> replacement at 00:01 MUST be refused!
        st_p3b = MemoryStore()
        t_p3b = {"now": datetime(2026, 4, 12, 23, 55, 0, tzinfo=timezone.utc)}
        fail_embargo = [True]
        orig_rec_emb = st_p3b.record_provider_embargo
        def flaky_emb(*args, **kwargs):
            if fail_embargo[0]:
                raise RuntimeError("transient DynamoDB throttle")
            return orig_rec_emb(*args, **kwargs)
        st_p3b.record_provider_embargo = flaky_emb
        ad_p3b = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {"X-Quota-Remaining": "500", "X-Quota-Limit": "15000", "X-Quota-Reset": "600"}, json.dumps({"data": _snap_payload("m_r4q002", status="started", live=True, fetched_at=t_p3b["now"])}).encode())),
            store=st_p3b, clock=lambda: t_p3b["now"], daily_budget=4000, quota_reserve=3000,
        )
        ad_p3b.poll(Fixture("m_r4q002", KICKOFF, "H", "A"))
        self.assertTrue(ad_p3b.has_unpersisted_embargo, "failed embargo write must be retained for retry")
        fail_embargo[0] = False  # DynamoDB recovers before task closes!
        ad_p3b.close()
        self.assertFalse(ad_p3b.has_unpersisted_embargo)
        # Replacement starts at 00:01 next UTC day (before 00:05 reset!) -> MUST be refused!
        t_p3b["now"] = datetime(2026, 4, 13, 0, 1, 0, tzinfo=timezone.utc)
        rep_hits = [0]
        ad_p3b_rep = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (rep_hits.__setitem__(0, rep_hits[0] + 1) or (200, {}, b'{}'))),
            store=st_p3b, clock=lambda: t_p3b["now"], daily_budget=4000, quota_reserve=3000,
        )
        self.assertIsNone(ad_p3b_rep.poll(Fixture("m_r4q002", KICKOFF, "H", "A")))
        self.assertEqual(rep_hits[0], 0, "Astra P1-03: replacement after midnight before 00:05 reset MUST be refused")
        ad_p3b_rep.close()

        # --- 4. Astra P1-04 / Claude P2-3: Rejected dispatch fence sends 0 HTTP and charges 0 durable quota / 0 RPM! ---
        st_p4 = MemoryStore()
        t_p4 = KICKOFF + timedelta(minutes=10)
        st_p4.put_state({
            "match": "m_r4p401", "match_id": 104, "provider": "pitchapi", "provider_match": "m_r4p401",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "revision": 1, "generation": 1,
            "lease_owner": "owner-B", "lease_until": (t_p4 + timedelta(seconds=60)).timestamp(),
            "core_families": [], "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_p4.lease(INGESTOR, "owner-A", (t_p4 + timedelta(seconds=60)).timestamp(), t_p4.timestamp())
        http_p4 = [0]
        ad_p4 = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (http_p4.__setitem__(0, http_p4[0] + 1) or (200, {}, b'{}'))),
            store=st_p4, clock=lambda: t_p4, daily_budget=4000,
        )
        ing_p4 = Ingestor(None, ad_p4, st_p4, MemoryPublisher(), clock=lambda: t_p4, owner="owner-A")
        ing_p4._has_ingestor_lease = True
        state_a = st_p4.get_state("m_r4p401")
        # Owner A tries _mark_dispatched while owner-B owns the match lease -> touch_watermarks returns False!
        self.assertFalse(ing_p4._mark_dispatched(state_a, t_p4), "Astra P1-04: rejected touch_watermarks MUST return False")
        self.assertIsNone(st_p4.get_state("m_r4p401").get("last_polled_at"))
        self.assertNotIn("m_r4p401", ing_p4._states_cache, "rejected state must be evicted from cache")
        # Now run poll_batch with on_dispatch returning False -> 0 HTTP starts, 0 RPM slots, 0 durable live_calls!
        items_p4 = [(state_a, Fixture("m_r4p401", KICKOFF, "H", "A"))] * 4
        res_p4 = ad_p4.poll_batch(items_p4, t_p4, on_dispatch=lambda st, ts: False)
        self.assertEqual(res_p4, [])
        self.assertEqual(http_p4[0], 0, "vetoed dispatch MUST make 0 HTTP requests")
        self.assertEqual(len(ad_p4._dispatch_times), 0, "vetoed dispatch MUST use 0 RPM slots")
        q_p4 = st_p4.get_daily_quota(t_p4.strftime("%Y-%m-%d"))
        self.assertEqual((q_p4 or {}).get("live_calls", 0), 0, "vetoed dispatch MUST charge 0 durable quota calls")
        ad_p4.close()

        # --- 5. Astra P1-05: Multi-transaction write checks 30s ScheduleGuard between chunks & aborts BEFORE final commit! ---
        st_p5 = MemoryStore()
        t_p5 = {"now": KICKOFF + timedelta(minutes=30)}
        st_p5.put_state({
            "match": "m_r4p501", "match_id": 105, "provider": "pitchapi", "provider_match": "m_r4p501",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "revision": 0, "generation": 1,
            "core_families": [], "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_p5.lease(INGESTOR, "o-p5", (t_p5["now"] + timedelta(seconds=60)).timestamp(), t_p5["now"].timestamp())
        sched_calls_p5 = []
        class SlowDisablingSched:
            def get_schedule(self, Name):
                sched_calls_p5.append(t_p5["now"])
                disabled = (t_p5["now"] - (KICKOFF + timedelta(minutes=30))).total_seconds() >= 1.0
                return {"State": "DISABLED" if disabled else "ENABLED", "Target": {"EcsParameters": {"TaskDefinitionArn": "arn:aws:ecs:us-east-2:1:task-definition/vega-v2-live:1"}}}
        guard_p5 = ScheduleGuard("vega-v2-live", client=SlowDisablingSched(), interval=30.0, initial_task_def_arn="arn:aws:ecs:us-east-2:1:task-definition/vega-v2-live:1", log=lambda _: None)
        pub_p5 = MemoryPublisher()
        ing_p5 = Ingestor(None, StubAd(), st_p5, pub_p5, clock=lambda: t_p5["now"], owner="o-p5", schedule_guard=guard_p5)
        ing_p5._has_ingestor_lease = True
        # Simulate 7s DynamoDB latency per chunk across 6 chunks (500 events -> 6 chunks * 7s = 42s > 30s guard!).
        orig_check_p5 = st_p5._check_ingestor_lease
        def slow_chunk_check(owner, now_val):
            orig_check_p5(owner, now_val)
            t_p5["now"] += timedelta(seconds=7)
        st_p5._check_ingestor_lease = slow_chunk_check
        events_500 = tuple(Event(f"raw:{i}", "yellow_card", 10, "home", player_name=f"P{i}") for i in range(1, 501))
        ing_p5._apply_snapshot(
            st_p5.get_state("m_r4p501"),
            Snapshot(status="in_play", minute=30, home_score=0, away_score=0, is_live=True, is_stale=False, fetched_at=t_p5["now"], events=events_500),
            t_p5["now"],
        )
        p5_after = st_p5.get_state("m_r4p501")
        self.assertEqual(ing_p5.stop_reason, "schedule_disabled")
        self.assertTrue(p5_after.get("staging"), "Astra P1-05: disabled mid-write MUST leave parent staging=True (never readable 200!)")
        self.assertEqual(p5_after.get("revision"), 0, "final parent commit must NOT run past 30s kill-switch boundary")
        self.assertEqual(pub_p5.sent, [])

        # --- 6. Astra P1-07: Reinstated goal recovers when scoreboard restores 1 frame BEFORE the ledger! ---
        st_p7 = MemoryStore()
        t_p7 = KICKOFF + timedelta(minutes=30)
        st_p7.put_state({
            "match": "m_r4p701", "match_id": 107, "provider": "pitchapi", "provider_match": "m_r4p701",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "revision": 0, "generation": 1,
            "core_families": [], "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        ing_p7 = Ingestor(None, StubAd(), st_p7, MemoryPublisher(), clock=lambda: t_p7, owner="o-p7")
        ev_a = Event("raw:1", "goal", 10, "home", player_name="Alpha")
        ev_b = Event("raw:2", "goal", 20, "home", player_name="Beta")
        frames_p7 = [
            (2, 0, (ev_a, ev_b)),  # 2-0 [A, B]
            (1, 0, (ev_a,)),       # 1-0 [A] -> B cancelled
            (2, 0, (ev_a,)),       # 2-0 [A] -> scoreboard recovers 1 frame before ledger!
            (2, 0, (ev_a, ev_b)),  # 2-0 [A, B] -> B MUST be reinstated!
            (2, 0, (ev_a, ev_b)),  # 2-0 [A, B] -> stable
        ]
        for idx_f, (hs, aw, evs_f) in enumerate(frames_p7):
            ft = t_p7 + timedelta(seconds=15 * idx_f)
            ing_p7._apply_snapshot(
                st_p7.get_state("m_r4p701"),
                Snapshot(status="in_play", minute=25 + idx_f, home_score=hs, away_score=aw, is_live=True, is_stale=False, fetched_at=ft, events=evs_f),
                ft,
            )
        evs_p7 = {e["seq"]: e for e in st_p7.events("m_r4p701")}
        self.assertEqual(len(evs_p7), 2, f"expected 2 seqs without duplicate seq 3, got {evs_p7}")
        self.assertFalse(evs_p7[1]["is_cancelled"])
        self.assertFalse(evs_p7[2]["is_cancelled"], "Astra P1-07: seq 2 (Beta) MUST reinstate once complete 2-0 ledger returns")

        # --- 7. Astra P1-08: Stale postponed/cancelled/abandoned frame keeps match pollable for resumed 2-0! ---
        for raw_term in ("postponed", "cancelled", "abandoned"):
            st_p8 = MemoryStore()
            t_p8 = {"now": KICKOFF + timedelta(minutes=25)}
            st_p8.put_state({
                "match": f"m_r4{raw_term[:4]}", "match_id": 108, "provider": "pitchapi", "provider_match": f"m_r4{raw_term[:4]}",
                "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
                "kickoff_at": _iso(KICKOFF), "status": "scheduled", "revision": 0, "generation": 1,
                "core_families": [], "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
            })
            seq_p8 = iter([
                _snap_payload(f"m_r4{raw_term[:4]}", status="started", live=True, stale=False, clock={"minute": 25}, score_home=1, score_away=0, fetched_at=t_p8["now"]),
                _snap_payload(f"m_r4{raw_term[:4]}", status=raw_term, live=False, stale=True, clock={"minute": 25}, score_home=1, score_away=0, fetched_at=t_p8["now"] + timedelta(seconds=30)),
                _snap_payload(f"m_r4{raw_term[:4]}", status="started", live=True, stale=False, clock={"minute": 35}, score_home=2, score_away=0, fetched_at=t_p8["now"] + timedelta(seconds=60)),
            ])
            calls_p8 = [0]
            def tr_p8(req, timeout):
                calls_p8[0] += 1
                return 200, {}, json.dumps({"data": next(seq_p8)}).encode()
            ad_p8 = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=tr_p8), store=st_p8, clock=lambda: t_p8["now"], daily_budget=0, poll_interval=10)
            ing_p8 = Ingestor(None, ad_p8, st_p8, MemoryPublisher(), clock=lambda: t_p8["now"], owner="o-p8")
            for step_i in range(3):
                t_p8["now"] = KICKOFF + timedelta(minutes=25, seconds=step_i * 30)
                ing_p8.step()
            ad_p8.close()
            fin_p8 = st_p8.get_state(f"m_r4{raw_term[:4]}")
            self.assertEqual(calls_p8[0], 3, f"Astra P1-08: stale {raw_term} must NOT stop polling before resumed 2-0")
            self.assertEqual((fin_p8["status"], fin_p8["home_score"], fin_p8["away_score"]), ("in_play", 2, 0))

        # --- 8. Astra P1-09: 50 unavailable 503 probes MUST NOT starve 5 newly discovered core in_play matches! ---
        st_p9 = MemoryStore()
        t_p9 = {"now": KICKOFF + timedelta(minutes=10)}
        for idx_u in range(50):
            mk = f"m_u{idx_u:05d}"
            st_p9.put_state({
                "match": mk, "match_id": 1000 + idx_u, "provider": "pitchapi", "provider_match": mk,
                "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
                "kickoff_at": _iso(KICKOFF), "status": "scheduled", "core_status": "not_started",
                "revision": 0, "generation": 1, "core_families": [],
                "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
            })
        healthy_keys = [f"m_h{idx_h:05d}" for idx_h in range(5)]
        for idx_h, hk in enumerate(healthy_keys):
            st_p9.put_state({
                "match": hk, "match_id": 2000 + idx_h, "provider": "pitchapi", "provider_match": hk,
                "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
                "kickoff_at": _iso(KICKOFF), "status": "scheduled", "core_status": "in_play",
                "revision": 0, "generation": 1, "core_families": [],
                "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
            })
        hits_p9 = {k: 0 for k in healthy_keys}
        def tr_p9(req, timeout):
            key = req.full_url.split("/matches/")[1].split("/")[0]
            if key in hits_p9:
                hits_p9[key] += 1
                return 200, {}, json.dumps({"data": _snap_payload(key, status="started", live=True, clock={"minute": 12}, score_home=1, score_away=0, fetched_at=t_p9["now"])}).encode()
            return 503, {}, json.dumps({"error": {"code": "LIVE_UNAVAILABLE"}}).encode()
        ad_p9 = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=tr_p9), store=st_p9, clock=lambda: t_p9["now"], max_rpm=50, daily_budget=0, poll_interval=15)
        # Prime the 50 unavailable probes so they are all overdue in 503 backoff BEFORE healthy matches compete!
        for idx_u in range(50):
            mk = f"m_u{idx_u:05d}"
            ad_p9._match_503_backoff[mk] = 15.0
            ad_p9._match_503_next_poll[mk] = t_p9["now"] - timedelta(seconds=5)
            ad_p9._match_last_poll[mk] = t_p9["now"] - timedelta(seconds=20)
        ing_p9 = Ingestor(None, ad_p9, st_p9, MemoryPublisher(), clock=lambda: t_p9["now"], owner="o-p9")
        for r_i in range(4):
            t_p9["now"] = KICKOFF + timedelta(minutes=10, seconds=r_i * 65)
            ing_p9.step()
        ad_p9.close()
        for hk in healthy_keys:
            self.assertGreater(hits_p9[hk], 0, f"Astra P1-09: healthy core in_play match {hk} was starved ({hits_p9})")
            self.assertEqual(st_p9.get_state(hk)["status"], "in_play")

        # --- 9. Astra P1-10: Superseded owner A CANNOT overwrite successor B's cleared SQL discrepancy! ---
        st_p10 = MemoryStore()
        t_p10 = KICKOFF + timedelta(hours=2)
        st_p10.put_state({
            "match": "m_r4p10", "match_id": 110, "provider": "pitchapi", "provider_match": "m_r4p10",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "finished", "live_finalized": True,
            "home_score": 1, "away_score": 0, "revision": 1, "generation": 1,
            "core_families": [], "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_p10.lease(INGESTOR, "owner-A", (t_p10 + timedelta(seconds=60)).timestamp(), t_p10.timestamp())
        sql_rows = {}  # (match_id, provider, field) -> (live, final)
        core_score = {"home": 2, "away": 0, "rev": 1}
        interleaved_b = [False]
        class InterleaveConn:
            def transaction(self):
                class T:
                    def __enter__(self_t): return self_t
                    def __exit__(self_t, *a): return False
                return T()
            def execute(self, sql, params=None):
                s = " ".join(sql.split())
                class R:
                    def __init__(self, row=None, rows=None):
                        self._row, self._rows = row, rows or []
                    def fetchone(self): return self._row
                    def fetchall(self): return self._rows
                if "FROM core.matches" in s:
                    res = R(row=("finished", core_score["home"], core_score["away"], "ok", "ok", 2026, core_score["rev"], None, None))
                    # Simulate Owner A pausing right after reading core 2-0 while Core fixes to 1-0 and Owner B takes over!
                    if not interleaved_b[0]:
                        interleaved_b[0] = True
                        core_score["home"] = 1
                        core_score["rev"] = 2
                        st_p10.lease(INGESTOR, "owner-B", (t_p10 + timedelta(seconds=120)).timestamp(), (t_p10 + timedelta(seconds=65)).timestamp())
                        st_p10.lease("m_r4p10", "owner-B", (t_p10 + timedelta(seconds=120)).timestamp(), (t_p10 + timedelta(seconds=65)).timestamp())
                        ing_b = Ingestor(self, StubAd(), st_p10, MemoryPublisher(), clock=lambda: t_p10 + timedelta(seconds=65), owner="owner-B")
                        ing_b._has_ingestor_lease = True
                        ing_b.hand_over(st_p10.get_state("m_r4p10"), t_p10 + timedelta(seconds=65))
                    return res
                if "FROM core.match_events" in s:
                    return R(rows=[])
                if s.startswith("INSERT INTO ops.live_discrepancies"):
                    mid, prov, field, lv, fv, _ = params
                    sql_rows[(mid, prov, field)] = (lv, fv)
                    return R()
                if s.startswith("DELETE FROM ops.live_discrepancies"):
                    mid, prov = params[0], params[1]
                    keep = set(params[2]) if len(params) > 2 else set()
                    for k in list(sql_rows):
                        if k[0] == mid and k[1] == prov and k[2] not in keep:
                            del sql_rows[k]
                    return R()
                return R()
        ing_a = Ingestor(InterleaveConn(), StubAd(), st_p10, MemoryPublisher(), clock=lambda: t_p10, owner="owner-A")
        ing_a._has_ingestor_lease = True
        with self.assertRaises((LeaseLostError, MatchFenceError)):
            ing_a.hand_over(st_p10.get_state("m_r4p10"), t_p10)
        self.assertEqual(sql_rows, {}, f"Astra P1-10: superseded owner A MUST NOT insert stale discrepancy ('1-0','2-0'), got {sql_rows}")

        # --- 10. Claude P2-2: DynamoStore.lease() treats TransactionConflictException as False (duplicate task exits 0)! ---
        class ConflictDdbClient:
            def update_item(self, **kwargs):
                raise ClientError({"Error": {"Code": "TransactionConflictException", "Message": "conflict"}}, "UpdateItem")
        conflict_store = DynamoStore({"state": "s", "events": "e", "stats": "st"}, client=ConflictDdbClient())
        self.assertFalse(conflict_store.lease(INGESTOR, "dup-owner", 1000, 900), "Claude P2-2: TransactionConflictException in lease() must return False")
        rc_dup = ing_mod.main(
            ["--once"],
            env={
                "V2_LIVE_PROVIDER": "pitchapi",
                "V2_LIVE_STATE_TABLE": "s",
                "V2_LIVE_EVENTS_TABLE": "e",
                "V2_LIVE_STATS_TABLE": "st",
            },
            store_factory=lambda names: conflict_store,
        )
        self.assertEqual(rc_dup, 0, "duplicate scheduled task hitting TransactionConflictException must exit 0")

        # --- 11. Astra P2-01: 40 current-season 403s stop after Wave 1 (4 calls), and malformed 200 does NOT clear open breaker! ---
        st_p201 = MemoryStore()
        t_p201 = KICKOFF + timedelta(minutes=15)
        calls_p201 = [0]
        def tr_40_403(req, timeout):
            calls_p201[0] += 1
            return 403, {}, json.dumps({"error": {"code": "PLAN_UPGRADE_REQUIRED"}}).encode()
        ad_p201 = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=tr_40_403), store=st_p201, clock=lambda: t_p201, max_rpm=550, daily_budget=0, max_workers=4)
        items_40 = [
            ({"match": f"m_f{i:05d}", "provider_match": f"m_f{i:05d}"}, Fixture(f"m_f{i:05d}", KICKOFF, "H", "A", match_id=3000 + i, is_current_season=True))
            for i in range(40)
        ]
        ad_p201.poll_batch(items_40, t_p201)
        self.assertEqual(calls_p201[0], 4, f"Astra P2-01: 40 refusals must stop after 1 bounded wave (4 calls), made {calls_p201[0]}")
        self.assertIsNotNone(ad_p201._plan_breaker_until)
        # Malformed late 200 (missing status) MUST NOT clear open plan breaker even on normalize=False stale drain!
        from types import SimpleNamespace
        with self.assertRaises(LiveError):
            ad_p201._process_fetch_result(Fixture("m_f00001", KICKOFF, "H", "A", match_id=3001, is_current_season=True), SimpleNamespace(data={"match_id": "m_f00001"}, quota=None), t_p201 + timedelta(seconds=5), normalize=False)
        self.assertIsNotNone(ad_p201._plan_breaker_until, "malformed 200 without valid status MUST NOT clear plan breaker")
        ad_p201.close()

        # --- 12. Astra P2-02: Delayed PitchClient waiter rechecks actual start under lock (no simultaneous starts)! ---
        real_starts = []
        starts_lock = threading.Lock()
        delay_once = [True]
        orig_sleep = time.sleep
        def delayed_wait(s):
            extra = 0.05 if delay_once[0] else 0.0
            if delay_once[0]:
                delay_once[0] = False
            orig_sleep(s + extra)
        def rec_transport(req, timeout):
            with starts_lock:
                real_starts.append(time.monotonic())
            return 200, {}, json.dumps({"data": {}}).encode()
        pc_p202 = PitchClient("pk_test_123456", interval=0.04, retries=0, transport=rec_transport, sleep=delayed_wait)
        def run_pc():
            pc_p202.fetch("/matches/m_p20201/live")
        t1 = threading.Thread(target=run_pc)
        t2 = threading.Thread(target=run_pc)
        t3 = threading.Thread(target=run_pc)
        t1.start(); orig_sleep(0.005); t2.start(); orig_sleep(0.045); t3.start()
        for th in (t1, t2, t3): th.join(timeout=5)
        real_starts.sort()
        self.assertEqual(len(real_starts), 3)
        self.assertGreaterEqual(real_starts[1] - real_starts[0], 0.035, f"Astra P2-02: starts collapsed: {real_starts}")
        self.assertGreaterEqual(real_starts[2] - real_starts[1], 0.035, f"Astra P2-02: delayed waiter collided: {real_starts}")

        # --- 13. Astra P2-04: Core in_play match stuck scheduled on repeated 503 emits MaxFreshnessAgeSeconds EMF! ---
        st_p204 = MemoryStore()
        now_p204 = KICKOFF + timedelta(minutes=15)
        st_p204.put_state({
            "match": "m_r4p204", "match_id": 204, "provider": "pitchapi", "provider_match": "m_r4p204",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "core_status": "in_play",
            "revision": 0, "generation": 1, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        emf_p204 = []
        with patch.dict(os.environ, {"VEGA_EMF_METRICS": "1"}):
            ing_p204 = Ingestor(None, StubAd(), st_p204, MemoryPublisher(), clock=lambda: now_p204, log=emf_p204.append, owner="o-p204")
            ing_p204.step()
        docs_p204 = [json.loads(l) for l in emf_p204 if l.startswith("{") and "MaxFreshnessAgeSeconds" in l]
        self.assertEqual(len(docs_p204), 1, f"Astra P2-04: core in_play match stuck scheduled on 503 must emit freshness EMF, got {emf_p204}")
        self.assertGreaterEqual(docs_p204[0]["MaxFreshnessAgeSeconds"], 890)

        # --- 14. Astra P2-05: Persisted next_seq high-water mark prevents seq recycling after TTL deletion + restart! ---
        st_p205 = MemoryStore()
        t_p205 = KICKOFF + timedelta(minutes=30)
        st_p205.put_state({
            "match": "m_r4p205", "match_id": 205, "provider": "pitchapi", "provider_match": "m_r4p205",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "revision": 0, "generation": 1,
            "core_families": [], "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        ing_p205 = Ingestor(None, StubAd(), st_p205, MemoryPublisher(), clock=lambda: t_p205, owner="o-p205")
        ev_g = Event("raw:1", "goal", 10, "home", player_name="G1")
        ev_y = Event("raw:2", "yellow_card", 15, "away", player_name="Y1")
        ing_p205._apply_snapshot(st_p205.get_state("m_r4p205"), Snapshot(status="in_play", minute=15, home_score=1, away_score=0, is_live=True, is_stale=False, fetched_at=t_p205, events=(ev_g, ev_y)), t_p205)
        # Disappear yellow card across 2 distinct frames -> soft-removed seq 2!
        for off in (15, 30):
            ft = t_p205 + timedelta(seconds=off)
            ing_p205._apply_snapshot(st_p205.get_state("m_r4p205"), Snapshot(status="in_play", minute=20, home_score=1, away_score=0, is_live=True, is_stale=False, fetched_at=ft, events=(ev_g,)), ft)
        # Simulate DynamoDB TTL physically deleting seq 2 + ingestor restart!
        st_p205.tables["events"].pop(("m_r4p205", 2), None)
        ft3 = t_p205 + timedelta(seconds=45)
        ing_p205_b = Ingestor(None, StubAd(), st_p205, MemoryPublisher(), clock=lambda: ft3, owner="o-p205-b")
        ev_r = Event("raw:3", "red_card", 25, "away", player_name="R1")
        ing_p205_b._apply_snapshot(st_p205.get_state("m_r4p205"), Snapshot(status="in_play", minute=25, home_score=1, away_score=0, is_live=True, is_stale=False, fetched_at=ft3, events=(ev_g, ev_r)), ft3)
        red_evs = [e for e in st_p205.events("m_r4p205") if e["event_type"] == "red_card"]
        self.assertEqual(len(red_evs), 1)
        self.assertEqual(red_evs[0]["seq"], 3, f"Astra P2-05: new red card MUST get seq 3 (not recycled seq 2), got {red_evs[0]}")

        # --- 15. Astra P2-06: AppSync broadcast and REST DynamoDB rows agree on EVERY child revision! ---
        st_p206 = MemoryStore()
        pub_p206 = MemoryPublisher()
        t_p206 = KICKOFF + timedelta(minutes=20)
        st_p206.put_state({
            "match": "m_r4p206", "match_id": 206, "provider": "pitchapi", "provider_match": "m_r4p206",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "revision": 0, "generation": 1,
            "core_families": [], "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        ing_p206 = Ingestor(None, StubAd(), st_p206, pub_p206, clock=lambda: t_p206, owner="o-p206")
        ing_p206._apply_snapshot(
            st_p206.get_state("m_r4p206"),
            Snapshot(status="in_play", minute=10, home_score=1, away_score=0, is_live=True, is_stale=False, fetched_at=t_p206,
                     events=(Event("raw:1", "goal", 10, "home", player_name="A"),),
                     stats=(TeamStats("home", {"possession_pct": 55}),)),
            t_p206,
        )
        t_p206_2 = t_p206 + timedelta(seconds=15)
        ing_p206._apply_snapshot(
            st_p206.get_state("m_r4p206"),
            Snapshot(status="in_play", minute=20, home_score=2, away_score=0, is_live=True, is_stale=False, fetched_at=t_p206_2,
                     events=(Event("raw:1", "goal", 10, "home", player_name="A"), Event("raw:2", "goal", 20, "home", player_name="B")),
                     stats=(TeamStats("home", {"possession_pct": 60}),)),
            t_p206_2,
        )
        # Verify published messages carry exact revision on every event & stat matching stored rows!
        msg1, msg2 = pub_p206.sent[0][1][0], pub_p206.sent[1][1][0]
        self.assertEqual(msg1["events"][0].get("revision"), 1, f"Astra P2-06: broadcast event 1 missing revision: {msg1}")
        self.assertEqual(msg1["stats"][0].get("revision"), 1, f"Astra P2-06: broadcast stat 1 missing revision: {msg1}")
        self.assertEqual(msg2["events"][0].get("revision"), 2, f"Astra P2-06: broadcast event 2 must be rev 2: {msg2}")
        self.assertEqual(msg2["stats"][0].get("revision"), 2, f"Astra P2-06: broadcast stat 2 must be rev 2: {msg2}")
        self.assertEqual([(e["seq"], e["revision"]) for e in st_p206.events("m_r4p206")], [(1, 1), (2, 2)])

        # --- 16. Astra P2-08: Already-subscribed live-client.js reader on m_old001 receives next score on m_new001! ---
        st_p208 = MemoryStore()
        pub_p208 = MemoryPublisher()
        t_p208 = {"now": KICKOFF + timedelta(minutes=20)}
        st_p208.put_state({
            "match": "m_rotold", "match_id": 208, "provider": "pitchapi", "provider_match": "m_rotold",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "revision": 0, "generation": 1,
            "core_families": [], "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_p208.lease(INGESTOR, "o-p208", (t_p208["now"] + timedelta(seconds=120)).timestamp(), t_p208["now"].timestamp())
        ing_p208 = Ingestor(None, StubAd(), st_p208, pub_p208, clock=lambda: t_p208["now"], owner="o-p208")
        ing_p208._has_ingestor_lease = True
        # Initial 1-0 on m_rotold (rev 1)
        ing_p208._apply_snapshot(
            st_p208.get_state("m_rotold"),
            Snapshot(status="in_play", minute=20, home_score=1, away_score=0, is_live=True, is_stale=False, fetched_at=t_p208["now"],
                     events=(Event("raw:1", "goal", 20, "home", player_name="One"),)),
            t_p208["now"],
        )
        # Rotate m_rotold -> m_rotnew (rev 2)
        t_p208["now"] += timedelta(seconds=15)
        self.assertTrue(ing_p208._migrate_rotated_partition(st_p208.get_state("m_rotold"), "m_rotnew", t_p208["now"], None))
        # Next goal 2-0 arrives on m_rotnew (rev 3)
        t_p208["now"] += timedelta(seconds=15)
        ing_p208._apply_snapshot(
            st_p208.get_state("m_rotnew"),
            Snapshot(status="in_play", minute=30, home_score=2, away_score=0, is_live=True, is_stale=False, fetched_at=t_p208["now"],
                     events=(Event("raw:1", "goal", 20, "home", player_name="One"), Event("raw:2", "goal", 30, "home", player_name="Two"))),
            t_p208["now"],
        )
        # Verify BOTH real Node live.mjs REST on m_rotold AND real live-client.js applyLive on m_rotold messages!
        old_channel_msgs = [msg for ch, msgs in pub_p208.sent if ch == "/live/match/m-rotold" for msg in msgs]
        node_payload = {
            "nowMs": int(t_p208["now"].timestamp() * 1000),
            "tables": {
                "state": st_p208.tables["state"],
                "events": {m: st_p208.events(m) for m in ("m_rotold", "m_rotnew")},
                "stats": {m: st_p208.stats(m) for m in ("m_rotold", "m_rotnew")},
            },
            "oldMsgs": old_channel_msgs,
        }
        node_script = """
import { createLiveHandler } from "./backend/api/src/live.mjs";
import { applyLive, missing } from "./dashboard/frontend/src/services/live-client.js";
const input = JSON.parse(process.argv[1]);
const read = {
  state: async (id) => input.tables.state[id] || null,
  events: async (id) => input.tables.events[id] || [],
  stats: async (id) => input.tables.stats[id] || [],
};
const handler = createLiveHandler(read, {
  clock: () => input.nowMs,
  config: { provider: "pitchapi", exposure: "public", http: "h", realtime: "r", key: "k" },
  retryDelayMs: 0,
});
const res = await handler(new Request("https://api.test/live/matches/m_rotold"));
const body = await res.json();
// Start a subscriber at rev 1 (before rotation) and replay all messages delivered on /live/match/m-rotold after rev 1!
let sub = { match: "m_rotold", revision: 1, status: "in_play", score: { home: 1, away: 0 }, events: [{ seq: 1, revision: 1, type: "goal" }], stats: [], families: { score: "live", events: "live", stats: "live" } };
for (const msg of input.oldMsgs) {
  if (msg.revision <= sub.revision) continue;
  if (missing(sub, msg)) {
    const r = await handler(new Request("https://api.test/live/matches/m_rotold"));
    sub = await r.json();
  } else {
    sub = applyLive(sub, msg);
  }
}
console.log(JSON.stringify({ restStatus: res.status, restMatch: body.match, restScore: body.score, subRev: sub.revision, subScore: sub.score, subEvents: sub.events.length }));
"""
        proc_n = subprocess.run(["node", "--input-type=module", "-e", node_script, json.dumps(node_payload)], cwd=REPO, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc_n.returncode, 0, proc_n.stderr)
        out_n = json.loads(proc_n.stdout)
        self.assertEqual(out_n["restStatus"], 200, f"Astra P2-08: GET /live/matches/m_rotold must return 200 alias, got {out_n}")
        self.assertEqual(out_n["restMatch"], "m_rotold")
        self.assertEqual(out_n["restScore"], {"home": 2, "away": 0})
        self.assertEqual(out_n["subScore"], {"home": 2, "away": 0}, f"existing subscriber on m_rotold must receive 2-0 score: {out_n}")
        self.assertEqual(out_n["subEvents"], 2)

    def test_R5_P1_P2_remediation_contracts(self):
        """Round 5 Claude Opus max P1/P2 reproducers (written BEFORE Round 5 production fixes per AGENTS.md)."""
        from botocore.exceptions import ClientError
        from unittest.mock import patch
        from vega.live import handoff, ingestor as ing_mod
        from vega.live.adapters import LiveAdapter
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor, MAX_LIVE_SPAN, HANDOFF_MAX_WAIT
        from vega.live.model import Event, Fixture, Snapshot
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import INGESTOR, DynamoStore, MemoryStore
        from vega.pitchapi import PitchClient

        class StubAd(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            explicit_cancellations = False
            def fixtures(self, start, end): return []
            def poll(self, fixture): return None

        # --- 1. Claude R4 P1-1: Healthy in-play median gap <= 2*poll_interval under 50x503 probes AND 50 upcoming fixtures! ---
        def run_matchday_sim(*, n_unavail=0, n_upcoming=0):
            t = {"now": KICKOFF + timedelta(minutes=10)}
            st = MemoryStore()
            def put_m(mk, mid, core, ko):
                st.put_state({
                    "match": mk, "match_id": mid, "provider": "pitchapi", "provider_match": mk,
                    "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
                    "kickoff_at": _iso(ko), "status": "scheduled", "core_status": core,
                    "revision": 0, "generation": 1, "next_seq": 1, "core_families": [],
                    "expires_at": int((ko + timedelta(hours=72)).timestamp()),
                })
            for i in range(n_unavail):
                put_m(f"m_u{i:05d}", 1000 + i, "not_started", KICKOFF)
            for i in range(n_upcoming):
                put_m(f"m_up{i:04d}", 3000 + i, "not_started", t["now"] + timedelta(minutes=30))
            healthy = [f"m_h{i:05d}" for i in range(5)]
            hits = {}
            def tr(req, timeout):
                k = req.full_url.split("/matches/")[1].split("/")[0]
                hits.setdefault(k, []).append(t["now"])
                if k not in healthy:
                    return 503, {}, b'{"error":{"code":"LIVE_UNAVAILABLE"}}'
                body = _snap_payload(k, status="started", live=True, stale=False, clock={"minute": 12}, score_home=1, score_away=0, fetched_at=t["now"])
                return 200, {}, json.dumps({"data": body}).encode()
            ad = PitchApiLiveAdapter(
                client=PitchClient("pk_test_123456", interval=0, retries=0, transport=tr),
                store=st, clock=lambda: t["now"], max_rpm=50, daily_budget=0, poll_interval=15, log=lambda _: None,
            )
            ing = Ingestor(None, ad, st, MemoryPublisher(), clock=lambda: t["now"], log=lambda _: None, owner="o-p11")
            def run_until(end):
                while t["now"] < end:
                    ing.step()
                    t["now"] += timedelta(seconds=ing.next_sleep_seconds(5.0))
            run_until(t["now"] + timedelta(minutes=2))
            disc = t["now"]
            for i, hk in enumerate(healthy):
                put_m(hk, 2000 + i, "in_play", KICKOFF)
            ing._last_state_refresh = None
            run_until(disc + timedelta(minutes=11))
            ad.close()
            gaps = sorted((b - a).total_seconds() for hk in healthy for a, b in zip(hits.get(hk, []), hits.get(hk, [])[1:]))
            up_calls = sum(len(v) for k, v in hits.items() if k.startswith("m_up"))
            return gaps, up_calls

        gaps_503, _ = run_matchday_sim(n_unavail=50)
        self.assertTrue(gaps_503, "healthy in-play matches must be polled repeatedly")
        self.assertLessEqual(gaps_503[len(gaps_503) // 2], 30.0, f"Claude R4 P1-1: median gap under 50x503 must be <= 30s, got {gaps_503[len(gaps_503)//2]}s")
        gaps_up, up_calls = run_matchday_sim(n_upcoming=50)
        self.assertEqual(up_calls, 0, "30m-ahead upcoming fixtures must make 0 HTTP calls")
        self.assertLessEqual(gaps_up[len(gaps_up) // 2], 20.0, f"Claude R4 P1-1: median gap under 50 upcoming must be <= 20s, got {gaps_up[len(gaps_up)//2]}s")

        # --- 2. Claude R4 P2-1: Interrupted rotation destination MUST NOT rebuild from empty ledger; clean shutdown releases match leases! ---
        st_rot = MemoryStore()
        t_rot = KICKOFF + timedelta(minutes=30)
        st_rot.put_state({
            "match": "m_r5old1", "match_id": 501, "provider": "pitchapi", "provider_match": "m_r5old1",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "home_score": 2, "away_score": 0,
            "revision": 2, "generation": 10, "next_seq": 3, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_rot.tables["events"][("m_r5old1", 1)] = {
            "match": "m_r5old1", "seq": 1, "revision": 1, "generation": 10, "event_type": "goal",
            "minute": 10, "team_id": "t_lyon01", "player_name": "G1", "is_cancelled": False,
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        }
        # Seed interrupted rotation destination m_r5new1 (staging=True, rotation_source=m_r5old1, NO backup key!)
        st_rot.put_state({
            "match": "m_r5new1", "match_id": 501, "provider": "pitchapi", "provider_match": "m_r5new1",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "home_score": 2, "away_score": 0,
            "revision": 0, "generation": 20, "staging": True, "rotation_source": "m_r5old1",
            "rotation_source_gen": 10, "rotation_source_rev": 2, "next_seq": 3, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        ing_rot = Ingestor(None, StubAd(), st_rot, MemoryPublisher(), clock=lambda: t_rot, owner="o-rot")
        self.assertFalse(ing_rot._needs_polling(st_rot.get_state("m_r5new1"), t_rot), "Claude R4 P2-1: incomplete rotation destination must not be polled as standalone match")
        ev_c, _ = ing_rot._committed_children(st_rot.get_state("m_r5new1"), t_rot)
        self.assertEqual(len(ev_c), 1, "incomplete rotation destination must recover committed children from rotation_source")
        self.assertEqual(ev_c[0]["player_name"], "G1")
        # Clean shutdown releases per-match leases!
        st_rot.lease("m_r5old1", "o-rot", (t_rot + timedelta(seconds=60)).timestamp(), t_rot.timestamp())
        ing_rot._leased_matches.add("m_r5old1")
        ing_rot.release_match_leases()
        self.assertEqual(st_rot.get_state("m_r5old1")["lease_until"], 0, "release_match_leases must clear per-match lease_until")

        # --- 3. Claude R4 P2-2: Staged row past span self-heals from backup without needing a 200 frame & polling is capped! ---
        st_sh = MemoryStore()
        t_sh = KICKOFF + timedelta(hours=5)
        st_sh.put_state({
            "match": "m_r5heal", "match_id": 502, "provider": "pitchapi", "provider_match": "m_r5heal",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "finished", "home_score": 1, "away_score": 0,
            "live_finalized": True, "finished_at": _iso(KICKOFF + timedelta(hours=2)),
            "revision": 3, "generation": 10, "staging": True, "staging_generation": 11,
            "staging_backup_key": "backup#m_r5heal#10#11", "next_seq": 2, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_sh.tables["events"][("backup#m_r5heal#10#11", 1)] = {
            "match": "backup#m_r5heal#10#11", "seq": 1, "revision": 2, "generation": 10, "event_type": "goal",
            "minute": 44, "team_id": "t_lyon01", "player_name": "Fin", "is_cancelled": False,
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        }
        http_sh = [0]
        ad_sh = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (http_sh.__setitem__(0, http_sh[0] + 1) or (503, {}, b'{"error":{"code":"LIVE_UNAVAILABLE"}}'))),
            store=st_sh, clock=lambda: t_sh, daily_budget=0,
        )
        # Staging polling MUST be capped past MAX_LIVE_SPAN + HANDOFF_MAX_WAIT!
        self.assertIsNone(ad_sh.next_poll_at(st_sh.get_state("m_r5heal"), KICKOFF + MAX_LIVE_SPAN + HANDOFF_MAX_WAIT + timedelta(minutes=1)))
        ing_sh = Ingestor(None, ad_sh, st_sh, MemoryPublisher(), clock=lambda: t_sh, owner="o-sh")
        ing_sh.step()
        ad_sh.close()
        healed = st_sh.get_state("m_r5heal")
        self.assertFalse(healed.get("staging"), "Claude R4 P2-2: finalized staged row must self-heal from backup without needing a 200 frame")
        self.assertEqual(http_sh[0], 0, "self-heal from backup must not waste HTTP calls")
        self.assertEqual([e["player_name"] for e in st_sh.events("m_r5heal") if e.get("generation") == healed["generation"]], ["Fin"])

        # --- 4. Claude R4 P2-3: Fresh in-memory core_status survives poll reload over persisted not_started! ---
        st_cs = MemoryStore()
        t_cs = KICKOFF + timedelta(minutes=12)
        st_cs.put_state({
            "match": "m_r5cs01", "match_id": 503, "provider": "pitchapi", "provider_match": "m_r5cs01",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "core_status": "not_started",
            "revision": 0, "generation": 1, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        merged_cs = ing_mod._merge_state_cache(st_cs.get_state("m_r5cs01"), {"core_status": "in_play", "home_canon_id": 99})
        self.assertEqual(merged_cs["core_status"], "in_play", "Claude R4 P2-3: fresher in-memory core_status must win over persisted not_started")
        self.assertEqual(merged_cs["home_canon_id"], 99)

        # --- 5. Claude R4 P2-4: reconcile_locked reads core score + goals in ONE single SQL statement on Postgres connections! ---
        pg_sqls = []
        class FakePgConn:
            pgconn = object()
            def transaction(self):
                class T:
                    def __enter__(self_t): return self_t
                    def __exit__(self_t, *a): return False
                return T()
            def execute(self, sql, params=None):
                pg_sqls.append(" ".join(sql.split()))
                class R:
                    def fetchone(self):
                        return ("finished", 1, 0, "ok", "ok", 2026, 4, None, None, [[1, 10, 7]])
                    def fetchall(self):
                        return []
                return R()
        view_pg, *_ = handoff.reconcile_locked(
            FakePgConn(), 504, "pitchapi",
            {"match": "m_pg01", "revision": 1, "status": "finished", "home_score": 1, "away_score": 0, "forced_finish": True, "core_families": ["score", "events", "stats"]},
            [], KICKOFF + timedelta(hours=2),
        )
        self.assertEqual(len(pg_sqls), 2, f"Claude R4 P2-4: Postgres reconcile_locked must run 1 advisory lock + 1 atomic SELECT (not 2 SELECTs), ran: {pg_sqls}")
        self.assertIn("pg_advisory_xact_lock", pg_sqls[0])
        self.assertIn("json_agg", pg_sqls[1])
        self.assertEqual(view_pg["goals"], [(1, 10, 7)])

        # --- 6. Claude R4 P2-5: 4 chained rotations flatten all prior aliases directly onto newest key (1 hop)! ---
        st_ch = MemoryStore()
        t_ch = KICKOFF + timedelta(minutes=20)
        st_ch.put_state({
            "match": "m_ch0001", "match_id": 505, "provider": "pitchapi", "provider_match": "m_ch0001",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "home_score": 1, "away_score": 0,
            "revision": 1, "generation": 1, "next_seq": 1, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_ch.lease(INGESTOR, "o-ch", (t_ch + timedelta(seconds=120)).timestamp(), t_ch.timestamp())
        ing_ch = Ingestor(None, StubAd(), st_ch, MemoryPublisher(), clock=lambda: t_ch, owner="o-ch")
        ing_ch._has_ingestor_lease = True
        keys_chain = ["m_ch0001", "m_ch0002", "m_ch0003", "m_ch0004", "m_ch0005"]
        for old_k, new_k in zip(keys_chain, keys_chain[1:]):
            self.assertTrue(ing_ch._migrate_rotated_partition(st_ch.get_state(old_k), new_k, t_ch, None))
        for old_k in keys_chain[:-1]:
            self.assertEqual(st_ch.get_state(old_k)["replaced_by"], "m_ch0005", f"Claude R4 P2-5: {old_k} must point directly in 1 hop to m_ch0005")

        # --- 7. Claude R4 P2-6: Durable quota refusal leaves last_polled_at untouched (0 watermark stamped)! ---
        st_qwm = MemoryStore()
        t_qwm = KICKOFF
        st_qwm.record_provider_embargo((t_qwm + timedelta(minutes=30)).timestamp(), remaining=0, reset_at=(t_qwm + timedelta(minutes=30)).timestamp(), now=t_qwm.timestamp())
        wm_called = [0]
        ad_qwm = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b'{}')), store=st_qwm, clock=lambda: t_qwm, daily_budget=4000)
        ad_qwm.poll_batch([({"match": "m_qwm001", "provider_match": "m_qwm001"}, Fixture("m_qwm001", KICKOFF, "H", "A"))], t_qwm, on_dispatch=lambda st, ts: (wm_called.__setitem__(0, wm_called[0] + 1) or True))
        ad_qwm.close()
        self.assertEqual(wm_called[0], 0, "Claude R4 P2-6: durable quota embargo must stop BEFORE stamping per-match watermark")

        # --- 8. Claude R4 P2-7: Unexpected drain exception in close() STILL flushes _pending_embargo! ---
        st_fl = MemoryStore()
        t_fl = KICKOFF + timedelta(minutes=20)
        ad_fl = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b'{}')), store=st_fl, clock=lambda: t_fl, daily_budget=4000)
        ad_fl._queue_pending_embargo((t_fl + timedelta(hours=1)).timestamp(), remaining=0, now=t_fl.timestamp())
        # Inject an in-flight sentinel + exploding _drain_completed -> close() MUST still flush _pending_embargo!
        ad_fl._inflight[ad_fl._pool.submit(lambda: None)] = ({}, Fixture("m_fl0001", KICKOFF, "H", "A"), 1)
        ad_fl._drain_completed = lambda **kw: (_ for _ in ()).throw(RuntimeError("boom during drain"))
        ad_fl.close(drain_timeout=0.5)
        self.assertFalse(ad_fl.has_unpersisted_embargo, "Claude R4 P2-7: drain exception in close() must NOT skip _pending_embargo flush")
        self.assertIsNotNone(st_fl.get_quota_account())

        # --- 9. Claude R4 P2-8: DynamoStore.lease retries TransactionConflictException when retry_conflict=True (renewal) ---
        attempts_l = [0]
        class FlakyRenewDdb:
            def update_item(self, **kwargs):
                attempts_l[0] += 1
                if attempts_l[0] == 1:
                    raise ClientError({"Error": {"Code": "TransactionConflictException", "Message": "conflict"}}, "UpdateItem")
                return {}
        ds_l = DynamoStore({"state": "s", "events": "e", "stats": "st"}, client=FlakyRenewDdb())
        self.assertTrue(ds_l.lease(INGESTOR, "o1", 2000, 1000, retry_conflict=True), "Claude R4 P2-8: renewal conflict must retry and succeed")
        self.assertEqual(attempts_l[0], 2)

        # --- 10. Claude R4 P2-9: backup_committed_children separates attempts by staging_gen! ---
        st_bk = MemoryStore()
        bk1 = st_bk.backup_committed_children("m_bk0001", 10, [{"match": "m_bk0001", "seq": 1, "generation": 10}], [], expires_at=9999999999, staging_gen=11)
        bk2 = st_bk.backup_committed_children("m_bk0001", 10, [{"match": "m_bk0001", "seq": 1, "generation": 10}], [], expires_at=9999999999, staging_gen=12)
        self.assertEqual(bk1, "backup#m_bk0001#10#11")
        self.assertEqual(bk2, "backup#m_bk0001#10#12")
        self.assertNotEqual(bk1, bk2)

    def test_R6_P1_P2_remediation_contracts(self):
        """Round 6 Gemini 4 Neon adversarial audit P1/P2 reproducers (written BEFORE Round 6 fixes per AGENTS.md)."""
        from botocore.exceptions import ClientError
        from unittest.mock import patch
        from vega.live import ingestor as ing_mod
        from vega.live.adapters import LiveAdapter
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor
        from vega.live.model import Fixture
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import INGESTOR, DynamoStore, MemoryStore
        from vega.pitchapi import PitchClient

        class StubAd(LiveAdapter):
            name = "pitchapi"
            provider = "pitchapi"
            explicit_cancellations = False
            def fixtures(self, start, end): return []
            def poll(self, fixture): return None

        # --- 1A. R5 P1-1A: 7 in_play (28/50 RPM) + 8th match hitting 1 post-kickoff 503 MUST recover (never permanently starved!) ---
        t_1a = {"now": KICKOFF + timedelta(minutes=5)}
        st_1a = MemoryStore()
        for i in range(7):
            mk = f"m_ip000{i}"
            st_1a.put_state({
                "match": mk, "match_id": 600 + i, "provider": "pitchapi", "provider_match": mk,
                "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
                "kickoff_at": _iso(KICKOFF), "status": "in_play", "core_status": "in_play",
                "revision": 1, "generation": 1, "next_seq": 1, "core_families": [],
                "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
            })
        m99_seen = [0]
        def tr_1a(req, timeout):
            k = req.full_url.split("/matches/")[1].split("/")[0]
            if k == "m_ip0099":
                m99_seen[0] += 1
                if m99_seen[0] == 1:
                    return 503, {}, b'{"error":{"code":"LIVE_UNAVAILABLE"}}'
            body = _snap_payload(k, status="started", live=True, stale=False, clock={"minute": 10}, score_home=1, score_away=0, fetched_at=t_1a["now"])
            return 200, {}, json.dumps({"data": body}).encode()
        ad_1a = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=tr_1a),
            store=st_1a, clock=lambda: t_1a["now"], max_rpm=50, daily_budget=0, poll_interval=15, log=lambda _: None,
        )
        ing_1a = Ingestor(None, ad_1a, st_1a, MemoryPublisher(), clock=lambda: t_1a["now"], log=lambda _: None, owner="o-1a")
        # Run 7 in_play matches for 60s so their 28/50 RPM window is already populated, then introduce 8th post-kickoff match!
        warmup_end = t_1a["now"] + timedelta(seconds=60)
        while t_1a["now"] < warmup_end:
            ing_1a.step()
            t_1a["now"] += timedelta(seconds=ing_1a.next_sleep_seconds(5.0))
        st_1a.put_state({
            "match": "m_ip0099", "match_id": 699, "provider": "pitchapi", "provider_match": "m_ip0099",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "core_status": "in_play",
            "revision": 0, "generation": 1, "next_seq": 1, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        ing_1a._last_state_refresh = None
        end_1a = t_1a["now"] + timedelta(minutes=5)
        while t_1a["now"] < end_1a:
            ing_1a.step()
            t_1a["now"] += timedelta(seconds=ing_1a.next_sleep_seconds(5.0))
        ad_1a.close()
        self.assertGreaterEqual(m99_seen[0], 2, f"R5 P1-1A: 8th match hitting 1 post-kickoff 503 must retry and recover, calls={m99_seen[0]}")
        self.assertEqual(st_1a.get_state("m_ip0099")["status"], "in_play", "R5 P1-1A: recovered match must flip to in_play")
        # Also verify saturated 20 in_play + 1 503 probe reserves at most max_rpm - 1 so recovery still gets >= 1 probe/min!
        ad_sat = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b"{}")), max_rpm=50, daily_budget=0, poll_interval=15, log=lambda _: None)
        ad_sat._match_503_backoff["m_sat503"] = 15.0
        sat_states = [
            {"match": f"m_sat{i:03d}", "provider_match": f"m_sat{i:03d}", "kickoff_at": _iso(KICKOFF), "status": "in_play", "detail_viewed_at": (KICKOFF + timedelta(minutes=10)).timestamp(), "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp())}
            for i in range(20)
        ] + [
            {"match": "m_sat503", "provider_match": "m_sat503", "kickoff_at": _iso(KICKOFF), "status": "scheduled", "core_status": "in_play", "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp())}
        ]
        prof_sat = ad_sat.workload_profile(sat_states, KICKOFF + timedelta(minutes=10))
        ad_sat.close()
        self.assertEqual(prof_sat["reserved_rpm"], 49, f"R5 P1-1A: saturated in_play with 503 probe must leave >=1 RPM for probe recovery, got {prof_sat}")

        # --- 1B. R5 P1-1B: 5 in_play + 50 T-4m scheduled burst at 50 RPM MUST keep in_play median <= 20s (no 60s blackout!) ---
        t_1b = {"now": KICKOFF + timedelta(minutes=10)}
        st_1b = MemoryStore()
        inplay_1b = [f"m_1bh{i:03d}" for i in range(5)]
        for i, mk in enumerate(inplay_1b):
            st_1b.put_state({
                "match": mk, "match_id": 700 + i, "provider": "pitchapi", "provider_match": mk,
                "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
                "kickoff_at": _iso(KICKOFF), "status": "in_play", "core_status": "in_play",
                "revision": 1, "generation": 1, "next_seq": 1, "core_families": [],
                "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
            })
        for i in range(50):
            mk = f"m_t4m{i:03d}"
            st_1b.put_state({
                "match": mk, "match_id": 800 + i, "provider": "pitchapi", "provider_match": mk,
                "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
                "kickoff_at": _iso(t_1b["now"] + timedelta(minutes=4)), "status": "scheduled", "core_status": "not_started",
                "revision": 0, "generation": 1, "next_seq": 1, "core_families": [],
                "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
            })
        hits_1b = {}
        def tr_1b(req, timeout):
            k = req.full_url.split("/matches/")[1].split("/")[0]
            hits_1b.setdefault(k, []).append(t_1b["now"])
            if k in inplay_1b:
                body = _snap_payload(k, status="started", live=True, stale=False, clock={"minute": 15}, score_home=1, score_away=0, fetched_at=t_1b["now"])
            else:
                body = _snap_payload(k, status="not_started", live=False, stale=False, clock={}, score_home=None, score_away=None, fetched_at=t_1b["now"])
            return 200, {}, json.dumps({"data": body}).encode()
        ad_1b = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=tr_1b),
            store=st_1b, clock=lambda: t_1b["now"], max_rpm=50, daily_budget=0, poll_interval=15, log=lambda _: None,
        )
        ing_1b = Ingestor(None, ad_1b, st_1b, MemoryPublisher(), clock=lambda: t_1b["now"], log=lambda _: None, owner="o-1b")
        end_1b = t_1b["now"] + timedelta(seconds=180)
        while t_1b["now"] < end_1b:
            ing_1b.step()
            t_1b["now"] += timedelta(seconds=ing_1b.next_sleep_seconds(5.0))
        ad_1b.close()
        gaps_1b = sorted((b - a).total_seconds() for mk in inplay_1b for a, b in zip(hits_1b.get(mk, []), hits_1b.get(mk, [])[1:]))
        self.assertTrue(gaps_1b)
        self.assertLessEqual(gaps_1b[len(gaps_1b) // 2], 20.0, f"R5 P1-1B: 50 T-4m Tier-2 burst must not degrade in_play median > 20s, got {gaps_1b[len(gaps_1b)//2]}s (max={gaps_1b[-1]}s)")

        # --- 2. R5 P1-2: 0-child rotated match crashing later in staging MUST remain pollable & self-healable! ---
        st_12 = MemoryStore()
        t_12 = KICKOFF + timedelta(hours=5)
        st_12.put_state({
            "match": "m_r6o010", "match_id": 610, "provider": "pitchapi", "provider_match": "m_r6o010",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "replaced_by": "m_r6n011",
            "key_retired": True, "live_finalized": True, "revision": 2, "generation": 1, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_12.put_state({
            "match": "m_r6n011", "match_id": 610, "provider": "pitchapi", "provider_match": "m_r6n011",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "rotation_source": "m_r6o010",
            "rotation_source_gen": 1, "revision": 2, "generation": 5, "staging": True, "staging_generation": 6,
            "core_families": [], "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_12.lease(INGESTOR, "o-12", (t_12 + timedelta(seconds=120)).timestamp(), t_12.timestamp())
        ing_12 = Ingestor(None, StubAd(), st_12, MemoryPublisher(), clock=lambda: t_12, owner="o-12")
        ing_12._has_ingestor_lease = True
        self.assertFalse(ing_mod._is_incomplete_rotation_dest(st_12.get_state("m_r6n011")), "R5 P1-2: committed rev>=1 rotated match without backup is NOT an incomplete rotation dest")
        self.assertTrue(ing_12._needs_polling(st_12.get_state("m_r6n011"), t_12))
        self.assertTrue(ing_12._self_heal_staging(st_12.get_state("m_r6n011"), t_12), "R5 P1-2: must self-heal instead of deadlocking 10.5h")
        self.assertFalse(st_12.get_state("m_r6n011").get("staging"))
        # Genuine incomplete rotation dest (rotation_pending=True, revision=0) MUST still be identified as incomplete AND excluded from EMF!
        pending_dest = {
            "match": "m_r6pnd1", "provider_match": "m_r6pnd1", "kickoff_at": _iso(KICKOFF),
            "status": "in_play", "rotation_source": "m_r6o010", "rotation_pending": True,
            "revision": 0, "generation": 5, "staging": True,
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        }
        self.assertTrue(ing_mod._is_incomplete_rotation_dest(pending_dest))
        st_emf_r6 = MemoryStore()
        st_emf_r6.put_state(pending_dest)
        emf_logs_r6 = []
        with patch.dict(os.environ, {"VEGA_EMF_METRICS": "1"}):
            ing_emf_r6 = Ingestor(None, StubAd(), st_emf_r6, MemoryPublisher(), clock=lambda: KICKOFF + timedelta(minutes=20), log=emf_logs_r6.append, owner="o-emf-r6")
            ing_emf_r6.step()
        self.assertFalse(any("MaxFreshnessAgeSeconds" in l for l in emf_logs_r6), "R5 P2-4: incomplete rotation dest must be excluded from EMF")

        # --- 3. R5 P2-1: _refresh_tracked() MUST persist core_status via touch_watermarks AND _merge_state_cache respects newer store rev! ---
        st_cs = MemoryStore()
        t_cs = KICKOFF + timedelta(minutes=10)
        st_cs.put_state({
            "match": "m_r6cs01", "match_id": 620, "provider": "pitchapi", "provider_match": "m_r6cs01",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "core_status": "not_started",
            "revision": 0, "generation": 1, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        class RefreshOnlyAd(StubAd):
            def refresh_tracked(self, conn, ids):
                return {620: {"provider_key": "m_r6cs01", "status": "in_play", "kickoff_at": KICKOFF, "home_canon_id": 1, "away_canon_id": 2, "core_source": "pitchapi", "is_neutral": False, "is_current_season": True, "eligible": True}}
        ing_cs = Ingestor(object(), RefreshOnlyAd(), st_cs, MemoryPublisher(), clock=lambda: t_cs, owner="o-cs")
        ing_cs._refresh_tracked(t_cs, [st_cs.get_state("m_r6cs01")])
        self.assertEqual(st_cs.get_state("m_r6cs01")["core_status"], "in_play", "R5 P2-1: _refresh_tracked must persist core_status into store")
        # Stale cache (rev 1) must NOT overwrite fresher store state (rev 2)!
        merged_rev = ing_mod._merge_state_cache({"match": "m_x", "revision": 2, "core_status": "finished"}, {"match": "m_x", "revision": 1, "core_status": "in_play"})
        self.assertEqual(merged_rev["core_status"], "finished", "R5 P2-1: stale cache rev 1 must not overwrite newer store rev 2")

        # --- 4. R5 P2-2: Ingestor.step() Round 2 renewal passes retry_conflict=True while Round 1 keeps False! ---
        lease_flags = []
        class TrackingStore(MemoryStore):
            def lease(self, match, owner, until, now, *, retry_conflict=False):
                if match == INGESTOR:
                    lease_flags.append(retry_conflict)
                return super().lease(match, owner, until, now, retry_conflict=retry_conflict)
        st_l2 = TrackingStore()
        t_l2 = {"now": KICKOFF}
        ing_l2 = Ingestor(None, StubAd(), st_l2, MemoryPublisher(), clock=lambda: t_l2["now"], owner="o-l2")
        ing_l2.step()  # Round 1 startup acquisition: retry_conflict=False
        t_l2["now"] += timedelta(seconds=25)
        ing_l2.step()  # Round 2 renewal: retry_conflict=True!
        self.assertEqual(lease_flags, [False, True], f"R5 P2-2: Round 1 must use retry_conflict=False and Round 2 renewal True, got {lease_flags}")

        # --- 5. R5 P2-4: A-B-A retired key non-cycle, revision-qualified backup key, single durable quota precheck ---
        st_aba = MemoryStore()
        st_aba.lease(INGESTOR, "o-aba", (KICKOFF + timedelta(hours=1)).timestamp(), KICKOFF.timestamp())
        st_aba.put_state({
            "match": "m_aba001", "match_id": 630, "provider": "pitchapi", "provider_match": "m_aba001",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "replaced_by": "m_aba002", "key_retired": True,
            "revision": 2, "generation": 1, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        st_aba.put_state({
            "match": "m_aba002", "match_id": 630, "provider": "pitchapi", "provider_match": "m_aba002",
            "home_name": "H", "away_name": "A", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "rotation_aliases": ["m_aba001"],
            "revision": 2, "generation": 2, "core_families": [],
            "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        ing_aba = Ingestor(None, StubAd(), st_aba, MemoryPublisher(), clock=lambda: KICKOFF + timedelta(minutes=5), owner="o-aba")
        ing_aba._has_ingestor_lease = True
        self.assertFalse(ing_aba._migrate_rotated_partition(st_aba.get_state("m_aba002"), "m_aba001", KICKOFF + timedelta(minutes=5), None), "R5 P2-4: A-B-A rotation back to retired alias must refuse instead of forming a cycle")
        # Backup key includes state_revision when supplied!
        bk_rev = st_aba.backup_committed_children("m_aba002", 10, [{"match": "m_aba002", "seq": 1, "generation": 10}], [], expires_at=9999999999, state_revision=4, staging_gen=11)
        self.assertEqual(bk_rev, "backup#m_aba002#10#11#4")
        # poll_batch checks can_consume_daily_quota ONCE (not twice!) before fixture 0!
        precheck_calls = [0]
        class CountQuotaStore(MemoryStore):
            def can_consume_daily_quota(self, *a, **kw):
                precheck_calls[0] += 1
                return super().can_consume_daily_quota(*a, **kw)
        ad_qc = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, json.dumps({"data": _snap_payload("m_qc0001", fetched_at=KICKOFF)}).encode())),
            store=CountQuotaStore(), clock=lambda: KICKOFF, daily_budget=100, log=lambda _: None,
        )
        ad_qc.poll_batch([({"match": "m_qc0001", "provider_match": "m_qc0001", "status": "in_play"}, Fixture("m_qc0001", KICKOFF, "H", "A"))], KICKOFF)
        ad_qc.close()
        self.assertEqual(precheck_calls[0], 1, f"R5 P2-4: poll_batch must run can_consume_daily_quota once before fixture 0, ran {precheck_calls[0]}")

    def test_TrackA_PL31_PL32_PL34_PL35_pitchapi_live_p1_and_p2_contracts(self):
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor
        from vega.live.model import Fixture, Snapshot
        from vega.live.pitchapi_adapter import AuthFailedError, PitchApiLiveAdapter, normalize_live_snapshot
        from vega.live.store import INGESTOR, MatchFenceError, MemoryStore
        from vega.pitchapi import PitchClient, PitchError

        # 1. PL-31 (P1-1): HTTP 401 AND HTTP 403 SUBSCRIPTION_SUSPENDED BOTH classify as SUBSCRIPTION_SUSPENDED!
        for status_code in (401, 403):
            with self.subTest(status=status_code):
                attempts = []
                client = PitchClient(
                    "pk_test_123456",
                    interval=0,
                    retries=0,
                    transport=lambda *_, sc=status_code: (
                        sc,
                        {},
                        json.dumps({"error": {"code": "SUBSCRIPTION_SUSPENDED", "message": "suspended"}}).encode(),
                    ),
                    on_attempt=attempts.append,
                )
                with self.assertRaises(PitchError) as err:
                    client.fetch("/matches/m_2fkSwK/live")
                self.assertEqual((err.exception.code, err.exception.status), ("SUBSCRIPTION_SUSPENDED", status_code))
                self.assertEqual(attempts[-1]["error_code"], "SUBSCRIPTION_SUSPENDED")

                adapter = PitchApiLiveAdapter(client=client, store=MemoryStore(), clock=lambda: KICKOFF, daily_budget=0, log=lambda _: None)
                with self.assertRaises(AuthFailedError) as auth_err:
                    adapter.poll(Fixture("m_2fkSwK", KICKOFF, "OL", "PSG"))
                self.assertEqual(auth_err.exception.code, "SUBSCRIPTION_SUSPENDED")
                self.assertTrue(adapter.auth_failed)
                adapter.close()

        # 2. PL-32 (P1-2): Missed penalty WITH running score (0-0 or 1-0) MUST classify as missed_penalty (NEVER penalty_goal)!
        fix = Fixture("m_pen002", KICKOFF, "OL", "PSG", home_key="t_lyon01", away_key="t_psg001", home_canon_id=1, away_canon_id=2)
        resolver = lambda key: {"t_lyon01": 1, "t_psg001": 2}.get(key)
        pen_raw = _snap_payload(
            "m_pen002",
            score_home=1,
            score_away=0,
            events=[
                {
                    "type": "penalty",
                    "minute": 18,
                    "team_id": "t_lyon01",
                    "player": {"player_id": "p_aaaaa1", "name": "A. Miss"},
                    "detail": "Penalty missed",
                    "score_home": 0,
                    "score_away": 0,
                },
                {
                    "type": "penalty",
                    "minute": 44,
                    "team_id": "t_psg001",
                    "player": {"player_id": "p_bbbbb1", "name": "B. Saved"},
                    "detail": "Penalty saved by keeper",
                    "score_home": 0,
                    "score_away": 0,
                },
                {
                    "type": "penalty",
                    "minute": 67,
                    "team_id": "t_lyon01",
                    "player": {"player_id": "p_aaaaa1", "name": "A. Scorer"},
                    "detail": "Penalty scored in off the post",
                    "score_home": 1,
                    "score_away": 0,
                },
            ],
            fetched_at=KICKOFF + timedelta(minutes=70),
        )
        pen_snap = normalize_live_snapshot(pen_raw, fix, team_resolver=resolver)
        self.assertEqual(
            [e.event_type for e in pen_snap.events],
            ["missed_penalty", "missed_penalty", "penalty_goal"],
            "P1-2: _MISS_PENALTY_RE must run BEFORE score-field presence!",
        )
        self.assertFalse(pen_snap.events[0].unclassified_penalty)
        self.assertFalse(pen_snap.events[1].unclassified_penalty)

        # 3. PL-34a (Live P2): LiveStat.format_type field-name alignment + defensive status="in_play".
        inplay_raw = _snap_payload(
            "m_pen002",
            status="in_play",
            clock={"period": "2H", "minute": 58},
            score_home=1,
            score_away=0,
            stats=[
                {"key": "BallPossession", "format_type": "integerWithPercentage", "home": "58%", "away": "42%"},
                {"key": "total_shots", "format_type": "integer", "home": 11, "away": 6},
            ],
            fetched_at=KICKOFF + timedelta(minutes=58),
        )
        inplay_snap = normalize_live_snapshot(inplay_raw, fix, team_resolver=resolver)
        self.assertEqual((inplay_snap.status, inplay_snap.period), ("in_play", "second_half"))
        by_side = {s.side: s.values for s in inplay_snap.stats}
        self.assertEqual(by_side["home"]["possession_pct"], 58)
        self.assertEqual(by_side["home"]["total_shots"], 11)
        # Verify format_type is actually passed through to _parse_stat_value (not silently dropped as None!).
        from vega.live import pitchapi_adapter as pa_mod
        seen_fmts = []
        orig_parse = pa_mod._parse_stat_value
        try:
            def spy_parse(target, raw, fmt):
                seen_fmts.append((target, fmt))
                return orig_parse(target, raw, fmt)
            pa_mod._parse_stat_value = spy_parse
            normalize_live_snapshot(inplay_raw, fix, team_resolver=resolver)
        finally:
            pa_mod._parse_stat_value = orig_parse
        self.assertIn(("possession_pct", "integerWithPercentage"), seen_fmts, f"format_type must be forwarded, saw {seen_fmts}")
        self.assertIn(("total_shots", "integer"), seen_fmts, f"format_type must be forwarded, saw {seen_fmts}")

        # 4. PL-34b (Live P2): Late VAR score-drop on fresh dated status="finished", live=False final frame cancels ghost goal!
        now_var = {"t": KICKOFF + timedelta(minutes=90)}
        st_var = MemoryStore()
        st_var.put_state({
            "match": "m_varfn1", "match_id": 601, "provider": "pitchapi", "provider_match": "m_varfn1",
            "home_name": "OL", "away_name": "PSG", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "scheduled", "revision": 0, "generation": 1, "next_seq": 1,
            "core_families": [], "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
        })
        var_frames = iter([
            _snap_payload("m_varfn1", status="started", live=True, stale=False, score_home=2, score_away=0,
                          clock={"period": "2H", "minute": 90},
                          events=[
                              {"type": "goal", "minute": 20, "team_id": "t_lyon01", "player": {"player_id": "p_aaaaa1", "name": "A. First"}},
                              {"type": "goal", "minute": 89, "team_id": "t_lyon01", "player": {"player_id": "p_bbbbb1", "name": "B. Late"}},
                          ],
                          fetched_at=KICKOFF + timedelta(minutes=90)),
            # Final whistle arrives with live=False and late VAR score drop 2-0 -> 1-0 (89' goal removed)!
            _snap_payload("m_varfn1", status="finished", live=False, stale=False, score_home=1, score_away=0,
                          clock={"period": "FT", "minute": 90, "added": 5},
                          events=[
                              {"type": "goal", "minute": 20, "team_id": "t_lyon01", "player": {"player_id": "p_aaaaa1", "name": "A. First"}},
                          ],
                          fetched_at=KICKOFF + timedelta(minutes=95)),
        ])
        ad_var = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, json.dumps({"data": next(var_frames)}).encode())),
            store=st_var, clock=lambda: now_var["t"], daily_budget=0, poll_interval=10, log=lambda _: None,
        )
        ing_var = Ingestor(None, ad_var, st_var, MemoryPublisher(), clock=lambda: now_var["t"], owner="o-var", log=lambda _: None)
        ing_var.step()
        now_var["t"] = KICKOFF + timedelta(minutes=95)
        ing_var.step()
        ad_var.close()
        evs_var = {e["seq"]: e for e in st_var.events("m_varfn1")}
        self.assertEqual((st_var.get_state("m_varfn1")["status"], st_var.get_state("m_varfn1")["home_score"]), ("finished", 1))
        self.assertFalse(evs_var[1]["is_cancelled"])
        self.assertTrue(evs_var[2]["is_cancelled"], f"late VAR score-drop on live=False final frame must cancel ghost goal: {evs_var}")

        # 5. PL-35a (Live P2): _force_finish & _finalize_provisional MUST NOT mutate caller's state dict if write_round fails!
        class FailingWriteStore(MemoryStore):
            def write_round(self, *args, **kwargs):
                raise MatchFenceError("simulated fence failure")

        for method_name in ("_force_finish", "_finalize_provisional"):
            with self.subTest(method=method_name):
                st_fail = FailingWriteStore()
                t_f = KICKOFF + timedelta(hours=5)
                st_fail.lease(INGESTOR, "o-mut", (t_f + timedelta(seconds=120)).timestamp(), t_f.timestamp())
                orig_item = {
                    "match": "m_mut001", "match_id": 602, "provider": "pitchapi", "provider_match": "m_mut001",
                    "home_name": "OL", "away_name": "PSG", "home_team": "t_lyon01", "away_team": "t_psg001",
                    "kickoff_at": _iso(KICKOFF), "status": "in_play", "live_finalized": False, "forced_finish": False,
                    "revision": 3, "generation": 1, "core_families": [],
                    "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
                }
                st_fail.put_state(orig_item)
                caller_state = dict(orig_item)
                ad_f = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b'{"data":{}}')), store=st_fail, clock=lambda: t_f, daily_budget=0)
                ing_f = Ingestor(None, ad_f, st_fail, MemoryPublisher(), clock=lambda: t_f, owner="o-mut", log=lambda _: None)
                ing_f._has_ingestor_lease = True
                with self.assertRaises(MatchFenceError):
                    getattr(ing_f, method_name)(caller_state, t_f)
                ad_f.close()
                self.assertEqual(caller_state["revision"], 3, f"{method_name} must NOT mutate revision before write_round commits")
                self.assertEqual(caller_state["status"], "in_play", f"{method_name} must NOT mutate status before write_round commits")
                self.assertFalse(caller_state.get("live_finalized"), f"{method_name} must NOT mutate live_finalized before write_round commits")
                self.assertFalse(caller_state.get("forced_finish"), f"{method_name} must NOT mutate forced_finish before write_round commits")


@unittest.skipUnless(DSN, "requires VEGA_V2_LIVE_TEST_DSN")
class PitchApiLivePostgresE2ETest(unittest.TestCase):
    """Full PostgreSQL-backed E2E tests covering PL-01..PL-08, PL-14, PL-24..PL-27, PL-30, PL-33, PL-35."""

    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or not (
            target.path == "/vega_v2_live_test"
            or target.path.startswith("/vega_v2_ta_")
            or target.path.startswith("/vega_v2_td_")
        ):
            raise RuntimeError("dedicated local live DB required")
        cls.db = fresh(DSN)

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("DROP SCHEMA IF EXISTS api,ops,agg,core CASCADE")
        cls.db.close()

    def setUp(self):
        from vega.store import Store

        x = self.db.execute
        x("TRUNCATE ops.live_discrepancies, ops.match_watch, ops.fetch_jobs RESTART IDENTITY CASCADE")
        x("TRUNCATE core.match_events, core.match_coverage, core.matches, core.provider_ids, core.players, core.teams, core.competition_seasons, core.competitions RESTART IDENTITY CASCADE")
        with self.db.transaction():
            Store(self.db).season("2026/2027")
        x("INSERT INTO core.competitions(id, name) VALUES (1, 'Ligue 1'), (2, 'Removed League')")
        x("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (1, 1, 2026, '2026/2027', true), (2, 2, 2026, '2026/2027', true)")
        x("INSERT INTO core.teams(id, name) VALUES (1, 'Olympique Lyonnais'), (2, 'Paris Saint-Germain'), (3, 'Olympique Lyonnais Alias'), (4, 'Third FC')")
        x("UPDATE core.teams SET merged_into = 1 WHERE id = 3")
        x("INSERT INTO core.players(id, name) VALUES (7, 'A. Striker'), (8, 'A. Striker Dup'), (9, 'B. Midfielder')")
        x("UPDATE core.players SET merged_into = 7 WHERE id = 8")
        x("""INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES
             ('competition','pitchapi','l_ligue1',1,true),
             ('competition','pitchapi','l_2ApGa4',2,true),
             ('team','pitchapi','t_lyon01',1,true),
             ('team','pitchapi','t_psg001',2,true),
             ('team','pitchapi','t_lyon99',3,false),
             ('team','pitchapi','t_third1',4,true),
             ('player','pitchapi','p_aaaaa1',7,true),
             ('player','pitchapi','p_alias1',8,false),
             ('player','pitchapi','p_bbbbb1',9,true)""")

    def _insert_match(self, match_id, provider_key, *, status="not_started", source="pitchapi", kickoff=KICKOFF, cs_id=1, home=1, away=2, is_neutral=False, is_current=True):
        x = self.db.execute
        x("""INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, match_date, kickoff_at, is_neutral)
             VALUES (%s, %s, 2026, %s, %s, %s, %s, %s, %s, %s)""",
          (match_id, cs_id, source, status, home, away, kickoff.date(), kickoff, is_neutral))
        if provider_key:
            x("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,%s)",
              (provider_key, match_id, is_current))
        x("INSERT INTO core.match_coverage(season_id, match_id) VALUES (2026, %s)", (match_id,))

    def test_PL01_PL02_PL14_PL27_PL30_full_lifecycle_opta_discovery_shadow_public_and_neutrality(self):
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchClient

        # Match 10: PitchAPI upcoming; Match 20: Unwatched Opta in_play (PL-02); Match 30: Removed league (must be excluded!).
        self._insert_match(10, "m_live01", status="not_started", source="pitchapi", kickoff=KICKOFF)
        self._insert_match(20, "m_opta01", status="in_play", source="opta", kickoff=KICKOFF - timedelta(minutes=25))
        self._insert_match(30, "m_remv01", status="not_started", source="pitchapi", kickoff=KICKOFF, cs_id=2)

        now = {"t": KICKOFF - timedelta(minutes=20)}
        http_calls = []
        frames = {
            "m_live01": [
                _snap_payload("m_live01", status="started", live=True, score_home=1, score_away=0,
                              clock={"period": "1H", "minute": 15, "added": 0},
                              events=[{"type": "goal", "minute": 15, "team_id": "t_lyon01", "player": {"player_id": "p_alias1", "name": "A. Striker"}}],
                              stats=[{"key": "BallPossesion", "home": "55%", "away": "45%"}, {"key": "total_shots", "home": 4, "away": 1}],
                              fetched_at=KICKOFF + timedelta(minutes=15)),
                _snap_payload("m_live01", status="started", live=True, score_home=1, score_away=0,
                              clock={"period": "HT", "minute": 45, "added": 0},
                              events=[{"type": "goal", "minute": 15, "team_id": "t_lyon01", "player": {"player_id": "p_alias1", "name": "A. Striker"}}],
                              stats=[{"key": "total_shots", "home": 6, "away": 2}],  # omits BallPossesion -> non-destructive merge keeps 55/45!
                              fetched_at=KICKOFF + timedelta(minutes=50)),
                _snap_payload("m_live01", status="finished", live=True, score_home=2, score_away=1,
                              clock={"period": "FT", "minute": 90, "added": 4},
                              events=[
                                  {"type": "goal", "minute": 15, "team_id": "t_lyon01", "player": {"player_id": "p_alias1", "name": "A. Striker"}},
                                  {"type": "goal", "minute": 80, "team_id": "t_lyon01", "player": {"player_id": "p_aaaaa1", "name": "A. Striker"}},
                                  {"type": "goal", "minute": 88, "team_id": "t_psg001", "player": {"player_id": "p_bbbbb1", "name": "B. Midfielder"}},
                              ],
                              fetched_at=KICKOFF + timedelta(minutes=110)),
                _snap_payload("m_live01", status="finished", live=False, score_home=2, score_away=1,
                              clock={"period": "FT", "minute": 90, "added": 4},
                              events=[
                                  {"type": "goal", "minute": 15, "team_id": "t_lyon01", "player": {"player_id": "p_alias1", "name": "A. Striker"}},
                                  {"type": "goal", "minute": 80, "team_id": "t_lyon01", "player": {"player_id": "p_aaaaa1", "name": "A. Striker"}},
                                  {"type": "goal", "minute": 88, "team_id": "t_psg001", "player": {"player_id": "p_bbbbb1", "name": "B. Midfielder"}},
                              ],
                              fetched_at=KICKOFF + timedelta(minutes=111)),
            ],
            "m_opta01": [
                _snap_payload("m_opta01", status="started", live=True, score_home=1, score_away=1,
                              clock={"period": "1H", "minute": 25, "added": 0},
                              fetched_at=KICKOFF - timedelta(minutes=19)),
            ],
        }
        idx = {"m_live01": 0, "m_opta01": 0}

        def transport(req, timeout):
            mid = req.full_url.split("/matches/")[1].split("/")[0]
            http_calls.append((mid, now["t"]))
            seq = frames[mid]
            payload = seq[min(idx[mid], len(seq) - 1)]
            idx[mid] += 1
            return 200, {}, json.dumps({"data": payload}).encode()

        store, pub, logs = MemoryStore(), MemoryPublisher(), []
        client = PitchClient("pk_test_secret_key_999", interval=0, retries=0, transport=transport)
        adapter = PitchApiLiveAdapter(client=client, conn=self.db, store=store, clock=lambda: now["t"], daily_budget=4000, log=logs.append)
        ing = Ingestor(self.db, adapter, store, pub, clock=lambda: now["t"], log=logs.append, owner="live-1")

        # T-20m: m_live01 tracked with 0 HTTP calls (< T-5m!), m_opta01 discovered via Branch 3 and polled! m_remv01 excluded!
        self.assertTrue(ing.step())
        self.assertIsNotNone(store.get_state("m_live01"))
        self.assertIsNotNone(store.get_state("m_opta01"))
        self.assertIsNone(store.get_state("m_remv01"))
        self.assertEqual([m for m, _ in http_calls], ["m_opta01"], "m_live01 must make 0 HTTP calls before T-5m")

        # T+15m: 1H goal (retired alias player p_alias1 resolves to canonical p_aaaaa1!).
        now["t"] = KICKOFF + timedelta(minutes=15)
        ing.step()
        self.assertEqual(store.events("m_live01")[0]["player_id"], "p_aaaaa1")
        self.assertEqual(store.events("m_live01")[0]["provider_event_id"], "ev:1")

        # T+50m: HT frame omits BallPossesion -> non-destructive merge retains possession_pct=55/45!
        now["t"] = KICKOFF + timedelta(minutes=50)
        ing.step()
        stats_by_team = {s["team_id"]: s for s in store.stats("m_live01")}
        self.assertEqual((stats_by_team["t_lyon01"]["possession_pct"], stats_by_team["t_lyon01"]["total_shots"]), (55, 6))

        # T+110m: status=finished with live=True -> provisional finished, STILL polled at +30s!
        now["t"] = KICKOFF + timedelta(minutes=110)
        ing.step()
        st110 = store.get_state("m_live01")
        self.assertEqual(st110["status"], "finished")
        self.assertFalse(st110.get("live_finalized", False))

        # T+111m: status=finished with live=False -> finalized, stops polling!
        now["t"] = KICKOFF + timedelta(minutes=111)
        ing.step()
        st111 = store.get_state("m_live01")
        self.assertTrue(st111.get("live_finalized", False))
        calls_before = len([m for m, _ in http_calls if m == "m_live01"])
        now["t"] = KICKOFF + timedelta(minutes=113)
        ing.step()
        self.assertEqual(len([m for m, _ in http_calls if m == "m_live01"]), calls_before, "finalized match must stop polling")

        # PL-14: Raw AppSync WebSocket bytes have ZERO provider, pa:, provider_event_id, rating, or API key!
        ws_bytes = json.dumps(pub.sent)
        for forbidden in ('"provider"', "provider_event_id", "pa:", "rating", "pk_test_", "pitchapi"):
            self.assertNotIn(forbidden, ws_bytes, f"WebSocket broadcast leaked {forbidden!r}")

        # PL-27 & PL-30: Real Node live.mjs in Shadow Mode vs Public Mode + raw REST byte neutrality!
        if NODE:
            shadow_cfg = _run_live_mjs(
                store.get_state("m_live01"), store.events("m_live01"), store.stats("m_live01"),
                path="/live/config",
                config={"exposure": "off", "provider": "pitchapi", "http": "h", "realtime": "r", "key": "k"},
            )
            self.assertEqual(json.loads(shadow_cfg["text"]), {"enabled": False})
            shadow_match = _run_live_mjs(
                store.get_state("m_live01"), store.events("m_live01"), store.stats("m_live01"),
                path="/live/matches/m_live01",
                config={"exposure": "off", "provider": "pitchapi", "http": "h", "realtime": "r", "key": "k"},
            )
            self.assertEqual(shadow_match["status"], 404)

            public_match = _run_live_mjs(
                store.get_state("m_live01"), store.events("m_live01"), store.stats("m_live01"),
                path="/live/matches/m_live01",
                config={"exposure": "public", "provider": "pitchapi", "http": "h", "realtime": "r", "key": "k"},
            )
            self.assertEqual(public_match["status"], 200)
            for forbidden in ('"provider"', "provider_event_id", "pa:", "rating", "pk_test_", "pitchapi"):
                self.assertNotIn(forbidden, public_match["text"], f"REST payload leaked {forbidden!r}")

        # Core isolation check: core.matches for m_live01 & m_opta01 untouched, ops.fetch_jobs empty!
        self.assertEqual(self.db.execute("SELECT status::text, home_score, away_score FROM core.matches WHERE id=10").fetchone(), ("not_started", None, None))
        self.assertEqual(self.db.execute("SELECT status::text, home_score, away_score FROM core.matches WHERE id=20").fetchone(), ("in_play", None, None))
        self.assertEqual(self.db.execute("SELECT count(*) FROM ops.fetch_jobs").fetchone()[0], 0)

        # Core settles m_live01 -> handoff records discrepancies & shortens TTL child-first!
        self.db.execute("UPDATE core.matches SET status='finished', home_score=2, away_score=0, revision=revision+1 WHERE id=10")
        self.db.execute("UPDATE core.match_coverage SET events='ok', team_stats='ok' WHERE match_id=10")
        self.db.execute("INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id) VALUES (2026,10,1,0,'goal',15,7),(2026,10,1,1,'goal',80,7)")
        now["t"] = KICKOFF + timedelta(minutes=140)
        ing.step()
        st_done = store.get_state("m_live01")
        self.assertEqual(st_done["core_families"], ["score", "events", "stats"])
        self.assertEqual(st_done["children_expires_at"], st_done["expires_at"])
        self.assertTrue(all(e["expires_at"] == st_done["expires_at"] for e in store.events("m_live01")))
        self.assertEqual(sorted(r[0] for r in self.db.execute("SELECT field FROM ops.live_discrepancies WHERE match_id=10").fetchall()), ["goals", "score"])

    def test_PL03_PL04_key_rotation_merged_teams_neutral_reversal_and_mismatch(self):
        from vega.live import link
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor
        from vega.live.model import Fixture, LiveError
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter, normalize_live_snapshot
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchClient

        # PL-03: Retired match key ignored; public_id stays identical to api.public_id (does NOT follow merged_into).
        self._insert_match(11, "m_ret001", status="not_started", kickoff=KICKOFF, home=3, away=2, is_current=False)
        self.assertIsNone(link.link(self.db, Fixture("m_ret001", KICKOFF, "Olympique Lyonnais", "Paris Saint-Germain"), "pitchapi"))
        self.assertEqual(link.public_id(self.db, "team", 3, "t"), "t_v0000003", "public_id must match api.public_id, not follow merged_into")
        self.assertEqual(link._by_key(self.db, "pitchapi", "t_lyon99", "team"), 1, "_by_key follows merged_into")

        # Mid-game match key rotation: m_old001 -> m_new001 migrates live partition & events to m_new001 (P1-14, Fable P2-10)!
        self._insert_match(12, "m_old001", status="in_play", kickoff=KICKOFF - timedelta(minutes=10))
        polled_keys = []

        def rot_transport(req, timeout):
            mid = req.full_url.split("/matches/")[1].split("/")[0]
            polled_keys.append(mid)
            return 200, {}, json.dumps({"data": _snap_payload(
                mid, score_home=1, score_away=0,
                events=[{"type": "goal", "minute": 8, "team_id": "t_lyon01", "player": {"player_id": "p_aaaaa1", "name": "A. Striker"}}],
                fetched_at=now["t"],
            )}).encode()

        now = {"t": KICKOFF}
        store = MemoryStore()
        adapter = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=rot_transport), conn=self.db, store=store, clock=lambda: now["t"], daily_budget=0)
        ing = Ingestor(self.db, adapter, store, MemoryPublisher(), clock=lambda: now["t"], owner="o1")
        ing.step()
        self.assertEqual(store.get_state("m_old001")["provider_match"], "m_old001")
        self.assertEqual(len(store.events("m_old001")), 1)
        # Rotate key in PostgreSQL!
        self.db.execute("UPDATE core.provider_ids SET is_current=false WHERE entity_type='match' AND entity_id=12")
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_new001',12,true)")
        now["t"] += timedelta(seconds=65)
        ing.step()
        self.assertIsNotNone(store.get_state("m_new001"), "rotated match must migrate to new public-ID partition m_new001")
        self.assertEqual(store.get_state("m_new001")["provider_match"], "m_new001")
        self.assertEqual(len(store.events("m_new001")), 1, "rotated match must carry prior live events")
        self.assertEqual(store.get_state("m_old001").get("replaced_by"), "m_new001", "old partition must become resolvable alias to m_new001")
        self.assertTrue(store.get_state("m_old001").get("key_retired"))
        self.assertTrue(store.get_state("m_old001").get("live_finalized"))
        self.assertIsNotNone(store.get_state("m_old001").get("core_complete_at"))
        self.assertEqual(store.get_state("m_old001")["expires_at"], store.get_state("m_new001")["expires_at"])
        self.assertIn("m_new001", polled_keys)
        # Temporary retirement -> restoration as m_new002 MUST resume polling (P1-14)!
        self.db.execute("UPDATE core.provider_ids SET is_current=false WHERE entity_type='match' AND entity_id=12")
        now["t"] += timedelta(seconds=65)
        ing.step()
        self.assertTrue(store.get_state("m_new001").get("key_retired"))
        self.assertFalse(store.get_state("m_new001").get("live_finalized"))
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_new002',12,true)")
        now["t"] += timedelta(seconds=65)
        ing.step()
        self.assertIsNotNone(store.get_state("m_new002"))
        self.assertFalse(store.get_state("m_new002").get("key_retired", False))
        self.assertIn("m_new002", polled_keys)

        # P1-15: Branch 2 watched match with NULL core kickoff_at tracks cleanly via coalesce(m.kickoff_at, w.kickoff_at)!
        self.db.execute(
            """INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, match_date, kickoff_at)
               VALUES (14, 1, 2026, 'pitchapi', 'in_play', 1, 2, %s, NULL)""",
            (KICKOFF.date(),),
        )
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_nulk01',14,true)")
        self.db.execute("INSERT INTO ops.match_watch(match_id, kickoff_at, state, next_check_at) VALUES (14, %s, 'waiting_final', %s)", (KICKOFF, KICKOFF))
        now["t"] += timedelta(seconds=65)
        ing.step()
        self.assertIsNotNone(store.get_state("m_nulk01"), "watched match with NULL m.kickoff_at must track via w.kickoff_at")

        # P2-07: Moving a tracked match into scope.REMOVED competition suspends polling on refresh!
        self.db.execute("UPDATE core.matches SET competition_season_id=2 WHERE id=14")
        now["t"] += timedelta(seconds=65)
        ing.step()
        self.assertTrue(store.get_state("m_nulk01").get("out_of_scope"), "match moved to removed competition must stop polling")

        # PL-04: Neutral-venue Opta reversal flips scores, events & stats coherently; non-neutral swap & 3rd team rejected!
        resolver = lambda k: link._by_key(self.db, "pitchapi", k, "team")
        swapped_raw = _snap_payload(
            "m_neut01",
            home_id="t_psg001",
            away_id="t_lyon01",
            score_home=1,
            score_away=2,
            events=[{"type": "goal", "minute": 10, "team_id": "t_psg001", "player": {"player_id": "p_bbbbb1", "name": "B"}}],
            stats=[{"key": "BallPossesion", "home": "60%", "away": "40%"}],
            fetched_at=KICKOFF,
        )
        neutral_fix = Fixture("m_neut01", KICKOFF, "OL", "PSG", "t_lyon01", "t_psg001", home_canon_id=1, away_canon_id=2, core_source="opta", is_neutral=True)
        flipped = normalize_live_snapshot(swapped_raw, neutral_fix, team_resolver=resolver)
        self.assertEqual((flipped.home_score, flipped.away_score), (2, 1))
        self.assertEqual(flipped.events[0].side, "away")
        self.assertEqual({s.side: s.values["possession_pct"] for s in flipped.stats}, {"home": 40, "away": 60})

        regular_fix = Fixture("m_neut01", KICKOFF, "OL", "PSG", "t_lyon01", "t_psg001", home_canon_id=1, away_canon_id=2, core_source="pitchapi", is_neutral=False)
        with self.assertRaises(LiveError):
            normalize_live_snapshot(swapped_raw, regular_fix, team_resolver=resolver)

        third_raw = _snap_payload("m_neut01", home_id="t_lyon01", away_id="t_third1", fetched_at=KICKOFF)
        with self.assertRaises(LiveError):
            normalize_live_snapshot(third_raw, regular_fix, team_resolver=resolver)

        same_raw = _snap_payload("m_neut01", home_id="t_lyon01", away_id="t_lyon01", fetched_at=KICKOFF)
        with self.assertRaises(LiveError):
            normalize_live_snapshot(same_raw, regular_fix, team_resolver=resolver)

    def test_PL06_PL07_PL08_monotonicity_reconciliation_var_vs_partial_and_card_removal(self):
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchClient

        self._insert_match(13, "m_rec001", status="in_play", kickoff=KICKOFF)
        t = {"now": KICKOFF + timedelta(minutes=49)}
        queue = [
            # Frame 1 (48'): 1 goal at 48', 1 yellow card at 20', score 1-0.
            _snap_payload("m_rec001", status="started", live=True, stale=False, score_home=1, score_away=0,
                          clock={"period": "1H", "minute": 48, "added": 0},
                          events=[
                              {"type": "goal", "minute": 48, "team_id": "t_lyon01", "player": {"player_id": "p_aaaaa1", "name": "A. Striker"}},
                              {"type": "yellow_card", "minute": 20, "team_id": "t_psg001", "player": {"player_id": "p_bbbbb1", "name": "B. Midfielder"}},
                          ],
                          fetched_at=KICKOFF + timedelta(minutes=48)),
            # Frame 2 (PL-06): REPEATED / OLDER fetched_at with 0-0 score -> MUST be completely ignored!
            _snap_payload("m_rec001", status="started", live=True, stale=False, score_home=0, score_away=0,
                          clock={"period": "1H", "minute": 10, "added": 0}, events=[],
                          fetched_at=KICKOFF + timedelta(minutes=48)),
            # Frame 3 (PL-06): STALE newer frame trying to regress score to 0-0 and finish -> score preserved, NOT finished!
            _snap_payload("m_rec001", status="finished", live=False, stale=True, score_home=0, score_away=0,
                          events=[], fetched_at=KICKOFF + timedelta(minutes=49)),
            # Frame 4 (PL-07): >+-2m minute shift (48' -> 45+3') + same striker scores 2nd goal at 60' -> seq 1 updated in place, seq 3 created!
            _snap_payload("m_rec001", status="started", live=True, stale=False, score_home=2, score_away=0,
                          clock={"period": "2H", "minute": 60, "added": 0},
                          events=[
                              {"type": "goal", "minute": 45, "added": 3, "team_id": "t_lyon01", "player": {"player_id": "p_aaaaa1", "name": "A. Striker"}},
                              {"type": "goal", "minute": 60, "team_id": "t_lyon01", "player": {"player_id": "p_aaaaa1", "name": "A. Striker"}},
                              {"type": "yellow_card", "minute": 20, "team_id": "t_psg001", "player": {"player_id": "p_bbbbb1", "name": "B. Midfielder"}},
                          ],
                          fetched_at=KICKOFF + timedelta(minutes=60)),
            # Frame 5 (PL-08 partial ledger): score STILL 2-0, only 1 goal listed, card missing (absence 1) -> ZERO VAR cancellation!
            _snap_payload("m_rec001", status="started", live=True, stale=False, score_home=2, score_away=0,
                          clock={"period": "2H", "minute": 62, "added": 0},
                          events=[
                              {"type": "goal", "minute": 45, "added": 3, "team_id": "t_lyon01", "player": {"player_id": "p_aaaaa1", "name": "A. Striker"}},
                          ],
                          fetched_at=KICKOFF + timedelta(minutes=62)),
            # Frame 6 (PL-08 true VAR + card absence 2): score DROPS 2->1, 60' goal gone, card gone 2nd distinct newer frame -> seq 3 cancelled, card soft-removed (expires_at=0) + revision +2 jump!
            _snap_payload("m_rec001", status="started", live=True, stale=False, score_home=1, score_away=0,
                          clock={"period": "2H", "minute": 64, "added": 0},
                          events=[
                              {"type": "goal", "minute": 45, "added": 3, "team_id": "t_lyon01", "player": {"player_id": "p_aaaaa1", "name": "A. Striker"}},
                          ],
                          fetched_at=KICKOFF + timedelta(minutes=64)),
        ]
        pos = [0]

        def transport(req, timeout):
            p = queue[min(pos[0], len(queue) - 1)]
            pos[0] += 1
            return 200, {}, json.dumps({"data": p}).encode()

        store, pub = MemoryStore(), MemoryPublisher()
        adapter = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=transport), conn=self.db, store=store, clock=lambda: t["now"], daily_budget=0, poll_interval=10)
        ing = Ingestor(self.db, adapter, store, pub, clock=lambda: t["now"], owner="o1")

        # Frame 1
        ing.step()
        rev1 = store.get_state("m_rec001")["revision"]
        self.assertEqual(rev1, 1)

        # Frame 2 (older/repeated fetched_at) -> zero revision bump, score 1-0 preserved.
        t["now"] += timedelta(seconds=20)
        ing.step()
        self.assertEqual(store.get_state("m_rec001")["revision"], rev1)
        self.assertEqual(store.get_state("m_rec001")["home_score"], 1)

        # Frame 3 (stale newer trying to finish & drop score) -> score stays 1-0, status stays in_play!
        t["now"] += timedelta(seconds=20)
        ing.step()
        self.assertEqual(store.get_state("m_rec001")["home_score"], 1)
        self.assertEqual(store.get_state("m_rec001")["status"], "in_play")

        # Frame 4 (48' -> 45+3' + 2nd goal by same striker) -> seq 1 updated, seq 3 added, 0 cancelled!
        t["now"] = KICKOFF + timedelta(minutes=60)
        ing.step()
        evs4 = {e["seq"]: e for e in store.events("m_rec001")}
        self.assertEqual((evs4[1]["minute"], evs4[1]["minute_added"], evs4[1]["is_cancelled"]), (45, 3, False))
        self.assertEqual(len([e for e in evs4.values() if e["event_type"] == "goal" and not e["is_cancelled"]]), 2)

        # Frame 5 (partial ledger with score 2-0 unchanged) -> ZERO goals cancelled!
        t["now"] = KICKOFF + timedelta(minutes=62)
        ing.step()
        evs5 = {e["seq"]: e for e in store.events("m_rec001")}
        self.assertEqual([e["seq"] for e in evs5.values() if e["is_cancelled"]], [], "unchanged score must never fabricate VAR cancellation")
        rev_before_card_rm = store.get_state("m_rec001")["revision"]

        # Frame 6 (true VAR 2->1 + 2nd frame card absence) -> goal seq 3 cancelled, yellow card seq 2 soft-removed (removed=True, recent past TTL, is_cancelled=False!), revision jumps by +2!
        t["now"] = KICKOFF + timedelta(minutes=64)
        ing.step()
        evs6 = {e["seq"]: e for e in store.events("m_rec001")}
        self.assertTrue(evs6[3]["is_cancelled"])
        self.assertFalse(evs6[2]["is_cancelled"], "vanished card must NEVER be marked is_cancelled (Annule VAR)")
        self.assertTrue(evs6[2].get("removed"), "vanished card must carry removed=True tombstone")
        self.assertGreater(evs6[2]["expires_at"], 0)
        self.assertLess(evs6[2]["expires_at"], t["now"].timestamp())
        self.assertEqual(store.get_state("m_rec001")["revision"], rev_before_card_rm + 2, "card soft-removal must jump revision by +2 for gap-refetch")

    def test_PL24_PL25_PL26_discrepancy_durability_shootout_reschedule_weather_delay_and_forced_finish(self):
        from vega.live import handoff, ingestor as ing_mod
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchClient

        # PL-24a: KeyError: 'away_score' fix + chronological goal sort + Opta shootout ambiguity guard.
        self.assertEqual(
            handoff.discrepancies(
                {"home_score": 1, "away_score": None},
                [],
                {"score": (1, 0), "events": False, "goals": []},
            ),
            [],
        )
        # Chronological sort: live goals stored out of chronological seq order match core chronological goals.
        live_evs = [
            {"seq": 1, "event_type": "goal", "minute": 80, "minute_added": None, "team_id": "t_lyon01", "player_id": "p_bbbbb1", "is_cancelled": False},
            {"seq": 2, "event_type": "goal", "minute": 15, "minute_added": None, "team_id": "t_lyon01", "player_id": "p_aaaaa1", "is_cancelled": False},
        ]
        core_v = {"score": (2, 0), "events": True, "goals": [(1, 15, 7), (1, 80, 9)], "penalty_score": None}
        pub_map = {("team", 1): "t_lyon01", ("player", 7): "p_aaaaa1", ("player", 9): "p_bbbbb1"}
        self.assertEqual(handoff.discrepancies({"home_score": 2, "away_score": 0}, live_evs, core_v, pub_map), [])

        # Opta shootout ambiguity: penalty_score present and len(core goals) > score sum -> skipped safely!
        shootout_logs = []
        opta_shootout_view = {
            "score": (1, 1),
            "events": True,
            "penalty_score": (4, 3),
            "goals": [(1, 10, 7), (2, 20, 9), (1, 120, 7), (2, 120, 9), (1, 120, 7)],
        }
        self.assertEqual(
            handoff.discrepancies({"match": "m_pen01", "home_score": 1, "away_score": 1}, live_evs[:2], opta_shootout_view, pub_map, log=shootout_logs.append),
            [],
        )
        self.assertTrue(any("outcome=goal_comparison_skipped_shootout_ambiguous" in l for l in shootout_logs))

        # PL-24b: Postgres-first discrepancy commit + late core edit deletes obsolete discrepancy row!
        self._insert_match(14, "m_hand01", status="finished", kickoff=KICKOFF)
        self.db.execute("UPDATE core.matches SET home_score=2, away_score=0, revision=2 WHERE id=14")
        self.db.execute("UPDATE core.match_coverage SET events='ok', team_stats='ok' WHERE match_id=14")
        self.db.execute("INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id) VALUES (2026,14,1,0,'goal',10,9),(2026,14,1,1,'goal',20,7)")
        store = MemoryStore()
        store.put_state(
            {
                "match": "m_hand01", "match_id": 14, "provider": "pitchapi", "provider_match": "m_hand01",
                "home_name": "OL", "away_name": "PSG", "home_team": "t_lyon01", "away_team": "t_psg001",
                "kickoff_at": _iso(KICKOFF), "status": "finished", "live_finalized": True,
                "home_score": 2, "away_score": 0, "revision": 2, "core_families": [],
                "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
            }
        )
        store.tables["events"][("m_hand01", 1)] = {"match": "m_hand01", "seq": 1, "revision": 1, "event_type": "goal", "minute": 10, "team_id": "t_lyon01", "player_id": "p_aaaaa1", "is_cancelled": False, "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp())}
        store.tables["events"][("m_hand01", 2)] = {"match": "m_hand01", "seq": 2, "revision": 2, "event_type": "goal", "minute": 20, "team_id": "t_lyon01", "player_id": "p_aaaaa1", "is_cancelled": False, "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp())}
        now_h = {"t": KICKOFF + timedelta(hours=2)}
        adapter = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b'{"data":{}}')), conn=self.db, store=store, clock=lambda: now_h["t"], daily_budget=0)
        ing = Ingestor(self.db, adapter, store, MemoryPublisher(), clock=lambda: now_h["t"], owner="o1")
        ing.step()
        self.assertEqual(self.db.execute("SELECT field FROM ops.live_discrepancies WHERE match_id=14").fetchall(), [("goal:1:scorer",)])
        # Late core scorer correction aligns goal 1 scorer to player 7 -> obsolete discrepancy deleted!
        self.db.execute("UPDATE core.match_events SET player_id=7 WHERE match_id=14 AND seq=0")
        self.db.execute("UPDATE core.matches SET revision=3 WHERE id=14")
        now_h["t"] = KICKOFF + timedelta(hours=2, minutes=5)
        ing.step()
        self.assertEqual(self.db.execute("SELECT field FROM ops.live_discrepancies WHERE match_id=14").fetchall(), [])

        # PL-25: Rescheduled scheduled match > 30m ahead is deleted so --until-idle exits; awarded in SETTLED_STATUSES!
        self.assertIn("awarded", handoff.SETTLED_STATUSES)
        self._insert_match(15, "m_resc01", status="not_started", kickoff=KICKOFF)
        now_r = {"t": KICKOFF - timedelta(minutes=20)}
        store_r = MemoryStore()
        adapter_r = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b'{"data":{}}')), conn=self.db, store=store_r, clock=lambda: now_r["t"], daily_budget=0)
        ing_r = Ingestor(self.db, adapter_r, store_r, MemoryPublisher(), clock=lambda: now_r["t"], owner="o2")
        self.assertTrue(ing_r.step())
        self.assertIsNotNone(store_r.get_state("m_resc01"))
        # Reschedule match 3 days into the future!
        self.db.execute("UPDATE core.matches SET kickoff_at=%s WHERE id=15", (KICKOFF + timedelta(days=3),))
        now_r["t"] += timedelta(seconds=65)
        self.assertFalse(ing_r.step(), "rescheduled match >30m ahead must be deleted so --until-idle exits")
        self.assertIsNone(store_r.get_state("m_resc01"))

        # PL-25b: Expired row in store is excluded from `known` so a replayed postponed match re-tracks cleanly!
        self.db.execute("UPDATE core.matches SET kickoff_at=%s WHERE id=15", (KICKOFF,))
        store_r.put_state(
            {
                "match": "m_resc01", "match_id": 15, "provider": "pitchapi", "provider_match": "m_resc01",
                "home_name": "OL", "away_name": "PSG", "home_team": "t_lyon01", "away_team": "t_psg001",
                "kickoff_at": _iso(KICKOFF - timedelta(days=5)), "status": "abandoned", "revision": 1,
                "core_families": [], "expires_at": int((now_r["t"] - timedelta(seconds=10)).timestamp()),
            }
        )
        now_r["t"] = KICKOFF - timedelta(minutes=10)
        ing_r._last_state_refresh = None
        ing_r._last_track_at = None
        self.assertTrue(ing_r.step())
        self.assertEqual(store_r.get_state("m_resc01")["status"], "scheduled")
        self.assertGreater(store_r.get_state("m_resc01")["expires_at"], now_r["t"].timestamp())

        # PL-26: Weather delay extends 3h -> 4.5h via last_live_contact_at; forced finish sets forced_finish=True & suppresses false discrepancies!
        self._insert_match(16, "m_wthr01", status="in_play", kickoff=KICKOFF)
        now_w = {"t": KICKOFF + timedelta(hours=3, minutes=20)}
        store_w = MemoryStore()
        store_w.put_state(
            {
                "match": "m_wthr01", "match_id": 16, "provider": "pitchapi", "provider_match": "m_wthr01",
                "home_name": "OL", "away_name": "PSG", "home_team": "t_lyon01", "away_team": "t_psg001",
                "kickoff_at": _iso(KICKOFF), "status": "in_play", "home_score": 0, "away_score": 0, "revision": 1,
                "core_families": [], "last_contact_at": _iso(now_w["t"] - timedelta(minutes=5)),
                "last_live_contact_at": _iso(now_w["t"] - timedelta(minutes=5)),
                "expires_at": int((KICKOFF + timedelta(hours=72)).timestamp()),
            }
        )
        w_calls = [0]

        def weather_transport(req, timeout):
            w_calls[0] += 1
            return 200, {}, json.dumps({"data": _snap_payload("m_wthr01", status="started", live=True, score_home=0, score_away=0, fetched_at=now_w["t"])}).encode()

        adapter_w = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=weather_transport), conn=self.db, store=store_w, clock=lambda: now_w["t"], daily_budget=0)
        ing_w = Ingestor(self.db, adapter_w, store_w, MemoryPublisher(), clock=lambda: now_w["t"], owner="o3")
        self.assertTrue(ing_w.step())
        self.assertEqual(w_calls[0], 1, "active weather delay at +3h20 must still be polled up to 4.5h")
        # Advance past 4.5h MAX_LIVE_SPAN -> forced finish suppresses false discrepancies when core settles with 2-1!
        self.db.execute("UPDATE core.matches SET status='finished', home_score=2, away_score=1 WHERE id=16")
        self.db.execute("UPDATE core.match_coverage SET events='ok', team_stats='ok' WHERE match_id=16")
        now_w["t"] = KICKOFF + timedelta(hours=4, minutes=35)
        ing_w.step()
        self.assertTrue(store_w.get_state("m_wthr01").get("forced_finish"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM ops.live_discrepancies WHERE match_id=16").fetchone()[0], 0)

    def test_R3_pg_interrupted_rotation_prior_gen_isolation_and_core_suspended_resumes(self):
        """Real-PG Round 3 E2E for Astra P1-03 (staged resumable rotation & prior-gen isolation) and P1-14/Fable P2-1 (core suspended resumes)."""
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import MemoryStore
        from vega.pitchapi import PitchClient

        # 1. Astra P1-03: Interrupted mid-game rotation stages m_new, resumes on retry, excludes prior-gen red card, publishes handoff on m_old!
        self._insert_match(31, "m_rot01a", status="in_play", kickoff=KICKOFF - timedelta(minutes=15))
        now = {"t": KICKOFF}
        store = MemoryStore()
        pub = MemoryPublisher()
        ad = PitchApiLiveAdapter(
            client=PitchClient(
                "pk_test_123456", interval=0, retries=0,
                transport=lambda req, t: (
                    200, {},
                    json.dumps({"data": _snap_payload(
                        req.full_url.split("/matches/")[1].split("/")[0],
                        score_home=1, score_away=0,
                        events=[{"type": "goal", "minute": 10, "team_id": "t_lyon01", "player": {"player_id": "p_aaaaa1", "name": "A. Striker"}}],
                        fetched_at=now["t"],
                    )}).encode(),
                ),
            ),
            conn=self.db, store=store, clock=lambda: now["t"], daily_budget=0,
        )
        ing = Ingestor(self.db, ad, store, pub, clock=lambda: now["t"], owner="o-rot")
        ing.step()
        old_st = store.get_state("m_rot01a")
        old_gen = old_st["generation"]
        # Inject a hidden prior-generation red card (gen = old_gen - 1) on m_rot01a: MUST NOT reappear on m_rot01b!
        store.tables["events"][("m_rot01a", 99)] = {
            "match": "m_rot01a", "seq": 99, "revision": 1, "generation": old_gen - 1,
            "event_type": "red_card", "minute": 5, "team_id": "t_psg001", "player_name": "Ghost Red",
            "is_cancelled": False, "expires_at": old_st["expires_at"],
        }
        ing._events_cache.pop("m_rot01a", None)

        # Rotate key in PG, and crash write_round on the first attempt right after put_state creates staged destination!
        self.db.execute("UPDATE core.provider_ids SET is_current=false WHERE entity_type='match' AND entity_id=31")
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES ('match','pitchapi','m_rot01b',31,true)")
        orig_write_round = store.write_round
        crash_once = [True]
        def crash_first_dest_write(state, events, stats, **kw):
            if crash_once[0] and state["match"] == "m_rot01b":
                crash_once[0] = False
                raise RuntimeError("injected crash mid-rotation")
            return orig_write_round(state, events, stats, **kw)
        store.write_round = crash_first_dest_write
        now["t"] += timedelta(seconds=65)
        with self.assertRaises(RuntimeError):
            ing.step()
        # Destination exists as staging=True -> Node MUST return 503 (never 200 with 0 events)!
        staged_dest = store.get_state("m_rot01b")
        self.assertIsNotNone(staged_dest)
        self.assertTrue(staged_dest.get("staging"), "interrupted rotation destination must remain staging=True")
        if NODE:
            res_rot503 = _run_live_mjs(
                staged_dest, store.events("m_rot01b"), store.stats("m_rot01b"),
                path="/live/matches/m_rot01b", now_ms=int(now["t"].timestamp() * 1000),
                config={"provider": "pitchapi", "exposure": "public"},
            )
            self.assertEqual(res_rot503["status"], 503)
        # Next round resumes cleanly, finishes copying ONLY committed gen children (no Ghost Red!), and retires m_rot01a!
        store.write_round = orig_write_round
        now["t"] += timedelta(seconds=65)
        ing.step()
        done_dest = store.get_state("m_rot01b")
        self.assertFalse(done_dest.get("staging"))
        dest_evs = [e for e in store.events("m_rot01b") if e.get("generation") == done_dest["generation"]]
        self.assertEqual(len(dest_evs), 1, f"only committed source-gen goal should migrate, not prior-gen red card: {dest_evs}")
        self.assertEqual(dest_evs[0]["event_type"], "goal")
        self.assertEqual(store.get_state("m_rot01a")["expires_at"], done_dest["expires_at"])
        self.assertTrue(store.get_state("m_rot01a").get("key_retired"))
        self.assertIsNotNone(store.get_state("m_rot01a").get("core_complete_at"))
        self.assertEqual(store.get_state("m_rot01a").get("replaced_by"), "m_rot01b")
        self.assertTrue(any(ch == "/live/match/m-rot01a" and any(msg.get("replaced_by") == "m_rot01b" for msg in msgs) for ch, msgs in pub.sent))

        # 2. Astra P1-14 / Fable P2-1: Core `in_play -> suspended -> in_play` keeps polling without finalizing!
        self.db.execute("UPDATE core.matches SET status='finished' WHERE id=31")
        self._insert_match(32, "m_susp01", status="in_play", kickoff=KICKOFF)
        susp_calls = [0]
        def susp_transport(req, t):
            susp_calls[0] += 1
            return 200, {}, json.dumps({"data": _snap_payload("m_susp01", status="started", live=True, score_home=1, score_away=1 if susp_calls[0] >= 3 else 0, fetched_at=now_s["t"])}).encode()
        now_s = {"t": KICKOFF + timedelta(minutes=25)}
        st_s = MemoryStore()
        ad_s = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=susp_transport), conn=self.db, store=st_s, clock=lambda: now_s["t"], daily_budget=0)
        ing_s = Ingestor(self.db, ad_s, st_s, MemoryPublisher(), clock=lambda: now_s["t"], owner="o-susp")
        ing_s.step()
        self.assertEqual(susp_calls[0], 1)
        # Core moves to suspended -> must stay resumable (NOT abandoned/live_finalized/core_complete_at)!
        self.db.execute("UPDATE core.matches SET status='suspended' WHERE id=32")
        now_s["t"] += timedelta(seconds=65)
        ing_s.step()
        st_during = st_s.get_state("m_susp01")
        self.assertNotEqual(st_during["status"], "abandoned")
        self.assertFalse(st_during.get("live_finalized"))
        self.assertIsNone(st_during.get("core_complete_at"))
        # Play resumes (core returns to in_play) -> ingestor polls 1-1 cleanly!
        self.db.execute("UPDATE core.matches SET status='in_play' WHERE id=32")
        now_s["t"] += timedelta(seconds=65)
        calls_before = susp_calls[0]
        self.assertTrue(ing_s.step())
        self.assertGreater(susp_calls[0], calls_before, "resumed match after core suspension MUST continue polling")
        self.assertEqual(st_s.get_state("m_susp01")["away_score"], 1)
        ad.close()
        ad_s.close()

    def test_TrackA_PL33_PL35_pg_handoff_funnel_mismatch_history_and_core_settled_broadcast(self):
        from vega.live import handoff
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import HANDOFF_AUDIT_PREFIX, MemoryStore
        from vega.pitchapi import PitchClient

        # 1. PL-33 (P1-4 / F10): Match with scorer mismatch -> later resolved by core edit ->
        #    ops.live_discrepancies stays clean (042_live.sql intact!), while handoff_audit preserves BOTH
        #    detected AND resolved history, AND daily funnel item records idempotent denominator & skip reasons!
        self._insert_match(41, "m_aud001", status="finished", kickoff=KICKOFF)
        self.db.execute("UPDATE core.matches SET home_score=2, away_score=0, revision=2 WHERE id=41")
        self.db.execute("UPDATE core.match_coverage SET events='ok', team_stats='ok' WHERE match_id=41")
        self.db.execute("INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id) VALUES (2026,41,1,0,'goal',10,9),(2026,41,1,1,'goal',20,7)")

        # Match 42: forced_finish -> eligible=1, compared=0, skipped_reasons=["forced_finish"], 0 rows in ops.live_discrepancies!
        self._insert_match(42, "m_aud002", status="finished", kickoff=KICKOFF)
        self.db.execute("UPDATE core.matches SET home_score=1, away_score=1, revision=2 WHERE id=42")
        self.db.execute("UPDATE core.match_coverage SET events='ok', team_stats='ok' WHERE match_id=42")

        # Match 43: PL-35b core settles as canceled -> live abandoned while live was in_play -> broadcast MUST include "state"!
        self._insert_match(43, "m_aud003", status="canceled", kickoff=KICKOFF)

        store = MemoryStore()
        pub = MemoryPublisher()
        logs = []
        t0 = KICKOFF + timedelta(hours=2)
        exp = int((KICKOFF + timedelta(hours=72)).timestamp())
        store.put_state({
            "match": "m_aud001", "match_id": 41, "provider": "pitchapi", "provider_match": "m_aud001",
            "home_name": "OL", "away_name": "PSG", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "finished", "live_finalized": True,
            "home_score": 2, "away_score": 0, "revision": 2, "generation": 1, "core_families": [], "expires_at": exp,
        })
        store.tables["events"][("m_aud001", 1)] = {"match": "m_aud001", "seq": 1, "revision": 1, "generation": 1, "event_type": "goal", "minute": 10, "team_id": "t_lyon01", "player_id": "p_aaaaa1", "is_cancelled": False, "expires_at": exp}
        store.tables["events"][("m_aud001", 2)] = {"match": "m_aud001", "seq": 2, "revision": 2, "generation": 1, "event_type": "goal", "minute": 20, "team_id": "t_lyon01", "player_id": "p_aaaaa1", "is_cancelled": False, "expires_at": exp}
        store.put_state({
            "match": "m_aud002", "match_id": 42, "provider": "pitchapi", "provider_match": "m_aud002",
            "home_name": "OL", "away_name": "PSG", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "finished", "live_finalized": True, "forced_finish": True,
            "home_score": 0, "away_score": 0, "revision": 2, "generation": 1, "core_families": [], "expires_at": exp,
        })
        store.put_state({
            "match": "m_aud003", "match_id": 43, "provider": "pitchapi", "provider_match": "m_aud003",
            "home_name": "OL", "away_name": "PSG", "home_team": "t_lyon01", "away_team": "t_psg001",
            "kickoff_at": _iso(KICKOFF), "status": "in_play", "live_finalized": False,
            "home_score": 0, "away_score": 0, "minute": 35, "revision": 2, "generation": 1, "core_families": [], "expires_at": exp,
        })

        now_box = {"t": t0}
        adapter = PitchApiLiveAdapter(client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b'{"data":{}}')), conn=self.db, store=store, clock=lambda: now_box["t"], daily_budget=0, log=logs.append)
        ing = Ingestor(self.db, adapter, store, pub, clock=lambda: now_box["t"], owner="o-aud", log=logs.append)
        ing.step()

        # Verify match 41 discrepancy detected in Postgres AND recorded in handoff_audit!
        self.assertEqual(self.db.execute("SELECT field FROM ops.live_discrepancies WHERE match_id=41").fetchall(), [("goal:1:scorer",)])
        aud1 = store.get_state("m_aud001").get("handoff_audit") or {}
        self.assertTrue(aud1.get("eligible"))
        self.assertTrue(aud1.get("compared"))
        self.assertEqual(aud1.get("compared_families"), ["score", "events"])
        self.assertEqual([(h["status"], h["field"]) for h in aud1.get("mismatch_history", [])], [("detected", "goal:1:scorer")])

        # Verify match 42 forced_finish recorded as skipped_reasons=["forced_finish"] with 0 Postgres discrepancies!
        self.assertEqual(self.db.execute("SELECT count(*) FROM ops.live_discrepancies WHERE match_id=42").fetchone()[0], 0)
        aud2 = store.get_state("m_aud002").get("handoff_audit") or {}
        self.assertTrue(aud2.get("eligible"))
        self.assertFalse(aud2.get("compared"))
        self.assertIn("forced_finish", aud2.get("skipped_reasons", []))

        # Verify match 43 core_settled_status ("abandoned") broadcast includes "state" with status="abandoned"!
        m43_msgs = [msg for ch, msgs in pub.sent if ch == "/live/match/m-aud003" for msg in msgs]
        self.assertTrue(m43_msgs, f"expected hand_over broadcast for core_settled_status abandoned, got {pub.sent}")
        self.assertIn("state", m43_msgs[-1], f"PL-35: core_settled_status broadcast MUST include 'state': {m43_msgs[-1]}")
        self.assertEqual(m43_msgs[-1]["state"]["status"], "abandoned")

        # Now late core edit resolves match 41's scorer mismatch -> ops.live_discrepancies becomes empty,
        # while handoff_audit["mismatch_history"] PRESERVES BOTH detected AND resolved entries!
        self.db.execute("UPDATE core.match_events SET player_id=7 WHERE match_id=41 AND seq=0")
        self.db.execute("UPDATE core.matches SET revision=3 WHERE id=41")
        now_box["t"] = t0 + timedelta(minutes=5)
        ing.step()
        self.assertEqual(self.db.execute("SELECT field FROM ops.live_discrepancies WHERE match_id=41").fetchall(), [])
        aud1_after = store.get_state("m_aud001").get("handoff_audit") or {}
        self.assertEqual(
            [(h["status"], h["field"]) for h in aud1_after.get("mismatch_history", [])],
            [("detected", "goal:1:scorer"), ("resolved", "goal:1:scorer")],
            f"F10: mismatch_history must preserve detected + resolved transitions: {aud1_after}",
        )

        # Verify daily aggregate funnel item in StateTable is idempotent (no double counting!) and excluded from store.states().
        utc_day = t0.astimezone(timezone.utc).strftime("%Y-%m-%d")
        funnel_key = f"{HANDOFF_AUDIT_PREFIX}pitchapi#{utc_day}"
        funnel = store.get_state(funnel_key)
        self.assertIsNotNone(funnel, f"F10: missing durable daily funnel item {funnel_key}")
        self.assertFalse(any(s.get("match") == funnel_key for s in store.states()), "audit meta key must never leak into store.states()")
        self.assertEqual(funnel["eligible"], 3, f"expected 3 distinct eligible matches (no double count): {funnel}")
        self.assertEqual(funnel["compared"], 1, f"expected 1 compared match (m_aud001): {funnel}")
        self.assertEqual(funnel["matched"], 1, f"after resolution m_aud001 is now matched: {funnel}")
        self.assertEqual(funnel["mismatched"], 0, funnel)
        self.assertGreaterEqual(funnel["skipped_reasons"].get("forced_finish", 0), 1, funnel)
        self.assertTrue(any("outcome=handoff_comparison" in ln and "eligible=1" in ln for ln in logs), logs)
        adapter.close()

    def test_pl53_pl54_pr362_codex_missing_core_audit_and_funnel_retry(self):
        """PR #362 Codex P2s (4769795782, 4769983357): audit missing/unsettled core & retry failed funnel writes."""
        from vega.live.broadcast import MemoryPublisher
        from vega.live.ingestor import Ingestor
        from vega.live.pitchapi_adapter import PitchApiLiveAdapter
        from vega.live.store import HANDOFF_AUDIT_PREFIX, MemoryStore
        from vega.pitchapi import PitchClient

        # Match 51: exists in core but UNSETTLED (not_started, score NULL, events/stats pending) while live is finished!
        self._insert_match(51, "m_aud051", status="not_started", kickoff=KICKOFF)
        # Match 52: DOES NOT EXIST in core.matches at all (view is None) while live is finished!
        # Match 53: finished in core with scorer mismatch -> later resolved while record_handoff_funnel fails once!
        self._insert_match(53, "m_aud053", status="finished", kickoff=KICKOFF)
        self.db.execute("UPDATE core.matches SET home_score=1, away_score=0, revision=2 WHERE id=53")
        self.db.execute("UPDATE core.match_coverage SET events='ok', team_stats='ok' WHERE match_id=53")
        self.db.execute(
            "INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, player_id) VALUES (2026,53,1,0,'goal',15,9)"
        )

        class FlakyFunnelStore(MemoryStore):
            def __init__(self):
                super().__init__()
                self.fail_matches = set()
                self.funnel_calls = []

            def record_handoff_funnel(self, provider, utc_day, match, **kwargs):
                self.funnel_calls.append((match, dict(kwargs)))
                if match in self.fail_matches:
                    raise RuntimeError("ddb_funnel_unavailable")
                return super().record_handoff_funnel(provider, utc_day, match, **kwargs)

        store = FlakyFunnelStore()
        pub = MemoryPublisher()
        logs = []
        t0 = KICKOFF + timedelta(hours=2)
        exp = int((KICKOFF + timedelta(hours=72)).timestamp())
        for mid_i, mk, hs, aws in ((51, "m_aud051", 1, 0), (52, "m_aud052", 2, 1), (53, "m_aud053", 1, 0)):
            store.put_state({
                "match": mk, "match_id": mid_i, "provider": "pitchapi", "provider_match": mk,
                "home_name": "OL", "away_name": "PSG", "home_team": "t_lyon01", "away_team": "t_psg001",
                "kickoff_at": _iso(KICKOFF), "status": "finished", "live_finalized": True,
                "home_score": hs, "away_score": aws, "revision": 2, "generation": 1, "core_families": [], "expires_at": exp,
            })
        store.tables["events"][("m_aud053", 1)] = {
            "match": "m_aud053", "seq": 1, "revision": 1, "generation": 1, "event_type": "goal",
            "minute": 15, "team_id": "t_lyon01", "player_id": "p_aaaaa1", "is_cancelled": False, "expires_at": exp,
        }

        now_box = {"t": t0}
        adapter = PitchApiLiveAdapter(
            client=PitchClient("pk_test_123456", interval=0, retries=0, transport=lambda *_: (200, {}, b'{"data":{}}')),
            conn=self.db, store=store, clock=lambda: now_box["t"], daily_budget=0, log=logs.append,
        )
        ing = Ingestor(self.db, adapter, store, pub, clock=lambda: now_box["t"], owner="o-pr362", log=logs.append)
        ing.step()

        # --- PL-53 assertions: BOTH missing-core (m_aud052) and unsettled-core (m_aud051) MUST be audited & in funnel! ---
        aud52 = store.get_state("m_aud052").get("handoff_audit") or {}
        self.assertEqual(aud52.get("skipped_reasons"), ["no_core_view"], f"PL-53: missing core match must record no_core_view: {aud52}")
        self.assertFalse(aud52.get("eligible"))
        self.assertIsNone(store.get_state("m_aud052").get("discrepancy_checked_key"))

        aud51 = store.get_state("m_aud051").get("handoff_audit") or {}
        self.assertIn("score_unavailable", aud51.get("skipped_reasons", []), f"PL-53: unsettled core match must record score_unavailable: {aud51}")
        self.assertIn("events_unavailable", aud51.get("skipped_reasons", []), f"PL-53: unsettled core match must record events_unavailable: {aud51}")

        utc_day = t0.astimezone(timezone.utc).strftime("%Y-%m-%d")
        funnel_key = f"{HANDOFF_AUDIT_PREFIX}pitchapi#{utc_day}"
        funnel = store.get_state(funnel_key) or {}
        self.assertGreaterEqual((funnel.get("skipped_reasons") or {}).get("no_core_view", 0), 1, funnel)
        self.assertGreaterEqual((funnel.get("skipped_reasons") or {}).get("score_unavailable", 0), 1, funnel)
        self.assertEqual(funnel.get("mismatched"), 1, funnel)

        # Second tick while core is unchanged: no redundant re-evaluation of m_aud052!
        calls_before = len([m for m, _ in store.funnel_calls if m == "m_aud052"])
        now_box["t"] = t0 + timedelta(minutes=1)
        ing.step()
        self.assertEqual(len([m for m, _ in store.funnel_calls if m == "m_aud052"]), calls_before)

        # When core finally arrives for m_aud052, it MUST re-evaluate and upgrade from no_core_view to matched!
        self._insert_match(52, "m_aud052", status="finished", kickoff=KICKOFF)
        self.db.execute("UPDATE core.matches SET home_score=2, away_score=1, revision=2 WHERE id=52")
        self.db.execute("UPDATE core.match_coverage SET events='ok', team_stats='ok' WHERE match_id=52")
        now_box["t"] = t0 + timedelta(minutes=2)
        ing.step()
        aud52_after = store.get_state("m_aud052").get("handoff_audit") or {}
        self.assertTrue(aud52_after.get("compared"), aud52_after)
        self.assertTrue(aud52_after.get("matched"), aud52_after)
        self.assertNotIn("no_core_view", aud52_after.get("skipped_reasons", []))

        # --- PL-54 assertions: late core edit resolves m_aud053 mismatch while funnel write fails -> MUST retry & persist! ---
        self.db.execute("UPDATE core.match_events SET player_id=7 WHERE match_id=53 AND seq=0")
        self.db.execute("UPDATE core.matches SET revision=3 WHERE id=53")
        store.fail_matches.add("m_aud053")
        now_box["t"] = t0 + timedelta(minutes=5)
        ing.step()

        # Postgres discrepancy is already deleted and handoff_audit updated, while pending_handoff_funnel MUST be retained!
        self.assertEqual(self.db.execute("SELECT field FROM ops.live_discrepancies WHERE match_id=53").fetchall(), [])
        st53 = store.get_state("m_aud053")
        self.assertIsInstance(st53.get("pending_handoff_funnel"), dict, f"PL-54: failed funnel update must persist pending_handoff_funnel: {st53}")
        pf_day1 = st53["pending_handoff_funnel"].get("2026-12-05") if "2026-12-05" in st53["pending_handoff_funnel"] else st53["pending_handoff_funnel"]
        self.assertEqual(pf_day1["resolved_count"], 1, st53["pending_handoff_funnel"])
        self.assertTrue(pf_day1["matched"], st53["pending_handoff_funnel"])
        # PR #375 Codex P1 (4801513049): pending_handoff_funnel["now"] must be int AND DynamoStore._item() must serialize nested floats without TypeError!
        self.assertIsInstance(pf_day1["now"], int, f"PL-54 P1: pending_handoff_funnel.now must be int, got {type(pf_day1['now'])}")
        from vega.live.store import DynamoStore
        ddb_probe = DynamoStore({"state": "s", "events": "e", "stats": "st"}, client=object())
        ser = ddb_probe._item(st53)
        ser_pf = ddb_probe._plain(ser)["pending_handoff_funnel"]
        ser_day1 = ser_pf.get("2026-12-05") if isinstance(ser_pf, dict) and "2026-12-05" in ser_pf else ser_pf
        self.assertEqual(ser_day1["resolved_count"], 1)
        nested_ser = ddb_probe._item({"match": "m_nested", "meta": {"ts": 1796504700.5, "vals": [1.25, {"sub": 2.5}]}})
        self.assertEqual(ddb_probe._plain(nested_ser)["meta"], {"ts": 1796504700.5, "vals": [1.25, {"sub": 2.5}]})

        # Now DynamoDB recovers: first test same-ingestor retry INSIDE the 30s settled throttle (audit_info.evaluated=False!),
        # AND simulate an extra crash-after-funnel-write replay + fresh-owner restart after lease expiry to prove zero double-count!
        saved_pf = dict(st53["pending_handoff_funnel"])
        store.fail_matches.clear()
        now_box["t"] = t0 + timedelta(minutes=5, seconds=5)  # inside 30s throttle!
        ing.step()

        st53_after = store.get_state("m_aud053")
        self.assertNotIn("pending_handoff_funnel", st53_after, f"PL-54: pending_handoff_funnel must clear after successful retry: {st53_after}")
        funnel_after = store.get_state(funnel_key) or {}
        self.assertEqual(funnel_after["by_match"]["m_aud053"]["matched"], True, funnel_after)
        self.assertEqual(funnel_after["by_match"]["m_aud053"]["mismatched"], False, funnel_after)
        self.assertEqual(funnel_after["by_match"]["m_aud053"]["resolved_count"], 1, funnel_after)
        self.assertEqual(funnel_after["total_resolved"], 1, funnel_after)

        # Simulate crash between record_handoff_funnel() and clearing pending_handoff_funnel + fresh Ingestor takeover after lease expiry:
        store.tables["state"]["m_aud053"]["pending_handoff_funnel"] = saved_pf
        now_box["t"] = t0 + timedelta(minutes=7)  # past 60s LEASE so new owner acquires ingestor & match leases
        ing2 = Ingestor(self.db, adapter, store, pub, clock=lambda: now_box["t"], owner="o-pr362-2", log=logs.append)
        ing2.step()

        st53_restarted = store.get_state("m_aud053")
        self.assertNotIn("pending_handoff_funnel", st53_restarted, f"PL-54: restarted ingestor must clear pending_handoff_funnel: {st53_restarted}")
        funnel_restarted = store.get_state(funnel_key) or {}
        self.assertEqual(funnel_restarted["by_match"]["m_aud053"]["resolved_count"], 1, "PL-54: retry after crash-before-clear must be idempotent (no double count)")
        self.assertEqual(funnel_restarted["total_resolved"], 1, funnel_restarted)

        # PR #375 Codex P2 (4801731170): cross-UTC-midnight pending funnel preservation!
        # 1) Create a mismatch & resolve it BEFORE UTC midnight (2026-12-05T23:59:30Z) while funnel write fails:
        self.db.execute("UPDATE core.match_events SET player_id=8 WHERE match_id=53 AND seq=0")
        self.db.execute("UPDATE core.matches SET revision=4 WHERE id=53")
        now_box["t"] = datetime(2026, 12, 5, 23, 58, 0, tzinfo=timezone.utc)
        ing2.step()
        self.db.execute("UPDATE core.match_events SET player_id=7 WHERE match_id=53 AND seq=0")
        self.db.execute("UPDATE core.matches SET revision=5 WHERE id=53")
        store.fail_matches.add("m_aud053")
        now_box["t"] = datetime(2026, 12, 5, 23, 59, 30, tzinfo=timezone.utc)
        ing2.step()
        # 2) Cross UTC midnight to 2026-12-06T00:00:30Z with another core edit (no resolution) while funnel STILL fails:
        self.db.execute("UPDATE core.matches SET revision=6 WHERE id=53")
        now_box["t"] = datetime(2026, 12, 6, 0, 0, 30, tzinfo=timezone.utc)
        ing2.step()
        st53_mid = store.get_state("m_aud053")
        pf_mid = st53_mid.get("pending_handoff_funnel") or {}
        self.assertIn("2026-12-05", pf_mid, f"PL-54 P2: pre-midnight UTC day must be preserved separately: {pf_mid}")
        self.assertIn("2026-12-06", pf_mid, f"PL-54 P2: post-midnight UTC day must be stored separately: {pf_mid}")
        self.assertEqual(pf_mid["2026-12-05"]["resolved_count"], 1, pf_mid)
        self.assertEqual(pf_mid["2026-12-06"]["resolved_count"], 0, f"PL-54 P2: Day 2 must NOT absorb Day 1 resolutions: {pf_mid}")
        # 3) Recover DynamoDB -> Day 1 receives its resolution (1 -> 2), Day 2 gets 0 resolutions (never double-counted across days):
        store.fail_matches.clear()
        now_box["t"] = datetime(2026, 12, 6, 0, 0, 35, tzinfo=timezone.utc)
        ing2.step()
        self.assertNotIn("pending_handoff_funnel", store.get_state("m_aud053"))
        funnel_day1 = store.get_state(f"{HANDOFF_AUDIT_PREFIX}pitchapi#2026-12-05") or {}
        funnel_day2 = store.get_state(f"{HANDOFF_AUDIT_PREFIX}pitchapi#2026-12-06") or {}
        self.assertEqual(funnel_day1["by_match"]["m_aud053"]["resolved_count"], 2, funnel_day1)
        self.assertEqual(funnel_day2["by_match"]["m_aud053"]["resolved_count"], 0, funnel_day2)
        self.assertEqual(funnel_day2["total_resolved"], 0, funnel_day2)
        adapter.close()


class Lot1LiveHardeningContractTest(unittest.TestCase):
    def test_pl56_leased_matches_pruned_and_bounded_release_before_ingestor_lease(self):
        """PL-56 (Audit P1-3): _leased_matches prunes expired entries and release_match_leases() enforces a wall-clock cap so release_lease(INGESTOR) runs promptly."""
        from vega.live.ingestor import Ingestor, LEASE
        from vega.live.store import MemoryStore

        now_box = {"t": datetime(2026, 12, 5, 19, 0, 0, tzinfo=timezone.utc)}
        released = []

        class SlowReleaseStore(MemoryStore):
            def release_lease(self, match, owner, **kwargs):
                released.append(match)
                time.sleep(0.02)
                return super().release_lease(match, owner, **kwargs)

        store = SlowReleaseStore()
        ing = Ingestor(
            conn=None,
            store=store,
            adapter=None,
            publisher=None,
            owner="ing-pl56",
            clock=lambda: now_box["t"],
        )
        # Seed state rows in MemoryStore so store.lease(match, ...) succeeds, lease 3 at T0, advance past LEASE, lease 10 fresh
        from vega.live.store import STATE
        for i in range(3):
            m_old = f"m_old{i:02d}"
            store.tables[STATE][m_old] = {"match": m_old, "expires_at": (now_box["t"] + timedelta(hours=3)).timestamp()}
            self.assertTrue(ing._lease_match(m_old, now=now_box["t"]))
        now_box["t"] = now_box["t"] + LEASE + timedelta(seconds=5)
        for i in range(10):
            m_new = f"m_new{i:02d}"
            store.tables[STATE][m_new] = {"match": m_new, "expires_at": (now_box["t"] + timedelta(hours=3)).timestamp()}
            self.assertTrue(ing._lease_match(m_new, now=now_box["t"]))

        # Expired matches MUST already be pruned out of _leased_matches!
        for i in range(3):
            self.assertNotIn(f"m_old{i:02d}", ing._leased_matches, "PL-56: expired match lease must be pruned")
        self.assertEqual(len(ing._leased_matches), 10)

        # Bounded release_match_leases(max_wall_seconds=0.05) must stop early instead of taking 10*0.02=0.20s!
        t0 = time.monotonic()
        ing.release_match_leases(max_wall_seconds=0.05)
        dt = time.monotonic() - t0
        self.assertLess(dt, 0.14, f"PL-56: release_match_leases exceeded wall budget ({dt:.3f}s)")
        self.assertGreaterEqual(len(released), 1)
        self.assertLess(len(released), 10, f"PL-56: expected wall budget to stop before releasing all 10 slow leases, released {len(released)}")
        for i in range(3):
            self.assertNotIn(f"m_old{i:02d}", released, "PL-56: already-expired match must not trigger release RPC")

    def test_pl59_wait_rollover_post_lease_deadline_not_clipped_by_expired_lease_deadline(self):
        """PL-59 (Audit P2): wait_rollover post_lease_deadline must be fresh from granted lease lifetime, never inheriting an already-expired pre-lease lease_deadline."""
        import contextlib
        import io
        import tempfile
        from vega.live import ingestor as ing_mod
        from vega.live.store import INGESTOR, MemoryStore

        st = MemoryStore()
        # Hold lease briefly so rollover waits until right after lease_deadline expires, then releases for final confirmation!
        owner_old = "incumbent-pl59"
        t_start = time.monotonic()
        st.lease(INGESTOR, owner_old, time.time() + 60.0, time.time())
        release_calls = [0]
        orig_lease = st.lease

        def _flaky_lease(match, owner, until, now_ts, **kw):
            if match == INGESTOR and owner != owner_old:
                release_calls[0] += 1
                if kw.get("retry_conflict"):
                    # Post-loop confirm succeeds RIGHT AFTER lease_deadline expired!
                    st.release_lease(INGESTOR, owner_old)
                    return orig_lease(match, owner, until, now_ts, **kw)
                raise RuntimeError("transient lost ack before deadline")
            return orig_lease(match, owner, until, now_ts, **kw)

        st.lease = _flaky_lease

        class OneTransientThenConfirmGuard:
            schedule_name = "vega-v2-live-ingestor"
            _initial_td_id = "vega-v2-live:20"
            last_observed_td_id = None
            _last_check_fresh = True
            _last_check = None

            def __init__(self):
                self.post_calls = 0

            def check(self, now):
                # During post-lease confirm (after lease is acquired), fail transiently once, then confirm!
                cur = st.get_state(INGESTOR) or {}
                if cur.get("lease_owner") not in (None, owner_old):
                    self.post_calls += 1
                    if self.post_calls == 1:
                        self._last_check_fresh = False
                        self.last_observed_td_id = None
                        return None
                    self._last_check_fresh = True
                    self.last_observed_td_id = "vega-v2-live:20"
                    return None
                self._last_check_fresh = True
                self.last_observed_td_id = "vega-v2-live:20"
                return None

        guard = OneTransientThenConfirmGuard()
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        try:
            env = {
                "V2_LIVE_WAIT_ROLLOVER": "1",
                "V2_LIVE_ROLLOVER_WAIT_SECONDS": "0.05",
                "V2_LIVE_ROLLOVER_POLL_SECONDS": "0.02",
                "V2_LIVE_STATE_TABLE": "t_state",
                "V2_LIVE_EVENTS_TABLE": "t_events",
                "V2_LIVE_STATS_TABLE": "t_stats",
                "V2_DATABASE_URL": "postgresql://unused",
            }
            out = io.StringIO()
            conn_opened = [0]
            with contextlib.redirect_stdout(out):
                rc = ing_mod.main(
                    ["--replay", feed_path, "--once"],
                    env=env,
                    store_factory=lambda _: st,
                    connect_fn=lambda url: (conn_opened.__setitem__(0, conn_opened[0] + 1), None)[1],
                    schedule_guard_factory=lambda _: guard,
                )
            self.assertEqual(rc, 0, out.getvalue())
            self.assertNotIn("outcome=rollover_aborted_post_lease", out.getvalue(), f"PL-59: fresh lease must survive 1 transient guard hiccup:\n{out.getvalue()}")
            self.assertEqual(conn_opened[0], 1, f"PL-59: must proceed to DB init after post-lease confirm:\n{out.getvalue()}")
        finally:
            os.unlink(feed_path)

    def test_pl60_atomic_safe_log_and_emf_no_line_interleaving(self):
        """PL-60 (Audit P2): concurrent EMF & log emissions across threads must never interleave mid-line."""
        import io
        from vega.live import ingestor as ing_mod

        self.assertTrue(hasattr(ing_mod, "safe_log"), "PL-60: ingestor must expose thread-safe safe_log()")
        buf = io.StringIO()
        orig_stdout = sys.stdout
        barrier = threading.Barrier(4)
        errors = []

        def _worker(tid):
            try:
                barrier.wait(timeout=3.0)
                for i in range(40):
                    ing_mod._emit_live_emf(
                        {"CommitToBroadcastMs": (tid * 100 + i, "Milliseconds")},
                        datetime(2026, 12, 5, 19, 0, 0, tzinfo=timezone.utc),
                        env={"VEGA_EMF_METRICS": "1"},
                    )
                    ing_mod.safe_log(f"live worker={tid} seq={i} payload={'x' * 64}")
            except Exception as exc:
                errors.append(exc)

        sys.stdout = buf
        try:
            threads = [threading.Thread(target=_worker, args=(t,)) for t in range(4)]
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=5.0)
        finally:
            sys.stdout = orig_stdout

        self.assertEqual(errors, [], f"PL-60: worker errors: {errors}")
        lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 4 * 40 * 2, f"PL-60: expected 320 complete lines, got {len(lines)}")
        for ln in lines:
            if ln.startswith("{"):
                parsed = json.loads(ln)
                self.assertIn("_aws", parsed)
            else:
                self.assertTrue(ln.startswith("live worker="), f"PL-60: corrupted interleaved line: {ln!r}")

    def test_pl62a_ddb_10m_exhaustion_emits_critical_outcome(self):
        """PL-62a (Audit P2): exiting 1 after DB_RECONNECT_MAX_SECONDS of DynamoDB failures must emit outcome=ddb_unavailable_exhausted."""
        import contextlib
        import io
        import tempfile
        from botocore.exceptions import ClientError
        from vega.live import ingestor as ing_mod
        from vega.live.store import INGESTOR, MemoryStore

        st = MemoryStore()
        orig_get = st.get_state

        class BrokenStepStore(MemoryStore):
            def __init__(self):
                super().__init__()
                self.fail_reads = False

            def states(self):
                if self.fail_reads:
                    raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "throttled"}}, "Scan")
                return super().states()

        bst = BrokenStepStore()
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"fixtures": [], "snapshots": {}}, tf)
            feed_path = tf.name
        orig_max = ing_mod.DB_RECONNECT_MAX_SECONDS
        ing_mod.DB_RECONNECT_MAX_SECONDS = 0.0
        try:
            bst.fail_reads = True
            env = {
                "V2_LIVE_STATE_TABLE": "t_state",
                "V2_LIVE_EVENTS_TABLE": "t_events",
                "V2_LIVE_STATS_TABLE": "t_stats",
                "V2_DATABASE_URL": "postgresql://unused",
            }
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = ing_mod.main(
                    ["--replay", feed_path],
                    env=env,
                    store_factory=lambda _: bst,
                    connect_fn=lambda url: None,
                )
            self.assertEqual(rc, 1, out.getvalue())
            self.assertIn("outcome=ddb_unavailable_exhausted", out.getvalue(), f"PL-62a: missing outcome=ddb_unavailable_exhausted:\n{out.getvalue()}")
        finally:
            ing_mod.DB_RECONNECT_MAX_SECONDS = orig_max
            os.unlink(feed_path)


if __name__ == "__main__":
    unittest.main()
