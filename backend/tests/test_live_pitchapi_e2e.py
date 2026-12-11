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
